import json
import os
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from tempfile import TemporaryFile
from uuid import UUID

from app.config import validate_repository_name
from app.database import pipeline as pipeline_repo
from app.database import sources as sources_repo
from app.database.connection import connect
from app.pipeline.sources import SourceError, list_sources


def run_queue(
    repository: str | None, ref: str | None, workers: int, timeout: int
) -> dict:
    repositories = (
        [repository]
        if repository is not None
        else [row["full_name"] for row in list_sources() if row["active"]]
    )
    if not repositories:
        raise SourceError("Tidak ada repo aktif; daftarkan lewat pipeline add")
    try:
        for name in repositories:
            validate_repository_name(name)
    except ValueError as error:
        raise SourceError(str(error)) from None
    results = _dispatch(repositories, ref, workers, timeout)
    return {
        "timeout_seconds": timeout,
        "workers": min(workers, len(repositories)),
        "results": [results[name] for name in repositories],
    }


def _dispatch(
    repositories: list[str], ref: str | None, workers: int, timeout: int
) -> dict:
    results = {}
    with ThreadPoolExecutor(max_workers=min(workers, len(repositories))) as pool:
        pending = {
            pool.submit(_run_one, name, ref, timeout): name for name in repositories
        }
        for future in as_completed(pending):
            name = pending[future]
            result = future.result()
            results[name] = {"repository": name, **result}
            detail = f": {result['error']}" if "error" in result else ""
            print(
                f"[{name}] {result['status']} ({result['stage']}){detail}",
                file=sys.stderr,
                flush=True,
            )
    return results


def _run_one(repository: str, ref: str | None, timeout: int) -> dict:
    command = [sys.executable, "-m", "app.pipeline.runs.job", repository]
    if ref is not None:
        command.append(ref)
    try:
        with (
            TemporaryFile() as progress,
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=progress,
                start_new_session=True,
            ) as process,
        ):
            try:
                output, _ = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                _kill_group(process)
                process.communicate()
                state = _progress_state(progress)
                result = {"status": "timeout", "error": f"Exceeded {timeout} seconds"}
                note = _record_timeout(repository, state.get("issue_run_id"))
                if note is not None:
                    result["recovery_note"] = note
                return state | result
            state = _progress_state(progress)
            if process.returncode != 0:
                _kill_group(process)
                return state | {
                    "status": "failed",
                    "error": f"Worker exited {process.returncode}",
                }
            try:
                result = json.loads(output)
            except ValueError:
                result = None
            if not isinstance(result, dict) or result.get("status") not in {
                "completed",
                "failed",
            }:
                return state | {"status": "failed", "error": "Invalid worker result"}
            return state | result
    except OSError as error:
        return {
            "status": "failed",
            "stage": "start_worker",
            "error": type(error).__name__,
        }


def _kill_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _progress_state(progress) -> dict:
    state = {"stage": "start_worker"}
    progress.seek(0)
    for line in progress:
        try:
            update = json.loads(line)
        except ValueError:
            continue
        if isinstance(update, dict) and "stage" in update:
            if "month" not in update:
                state.pop("month", None)
            state.update(update)
    return state


def _record_timeout(repository: str, run_id: str | None) -> str | None:
    if run_id is None:
        return None
    try:
        with connect() as db:
            if not pipeline_repo.try_repository_lock(db, repository):
                return "Could not mark interrupted ingestion; rerun can resume its checkpoint"
            sources_repo.fail_interrupted_issue_run(
                db, UUID(run_id), repository, "Timeout"
            )
    except Exception as error:  # noqa: BLE001
        return f"Could not mark interrupted ingestion: {type(error).__name__}"
    return None
