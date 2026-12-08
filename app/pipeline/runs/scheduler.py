import json
import os
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from tempfile import TemporaryFile
from threading import Thread
from time import monotonic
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
    _log(
        "queue",
        f"{len(repositories)} repos, {min(workers, len(repositories))} workers, {timeout}s per repo",
    )
    with ThreadPoolExecutor(max_workers=min(workers, len(repositories))) as pool:
        pending = {
            pool.submit(_run_one, name, ref, timeout): name for name in repositories
        }
        for future in as_completed(pending):
            name = pending[future]
            result = future.result()
            results[name] = {"repository": name, **result}
            detail = f": {result['error']}" if "error" in result else ""
            _log(name, f"{result['status']} ({result['stage']}){detail}")
            if note := result.get("recovery_note"):
                _log(name, note)
    return results


def _run_one(repository: str, ref: str | None, timeout: int) -> dict:
    command = [sys.executable, "-m", "app.pipeline.runs.job", repository]
    if ref is not None:
        command.append(ref)
    try:
        _log(repository, "starting")
        with (
            TemporaryFile() as output,
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.PIPE,
                start_new_session=True,
            ) as process,
        ):
            state = {"stage": "start_worker"}
            reader = Thread(
                target=_stream_progress, args=(repository, process.stderr, state)
            )
            reader.start()
            try:
                timed_out = not _wait(process, repository, timeout, state)
            finally:
                _kill_group(process)
                process.wait()
                reader.join()
            if timed_out:
                result = {"status": "timeout", "error": f"Exceeded {timeout} seconds"}
                note = _record_timeout(
                    repository, state.get("active_run_id") or state.get("issue_run_id")
                )
                if note is not None:
                    result["recovery_note"] = note
                return state | result
            if process.returncode != 0:
                return state | {
                    "status": "failed",
                    "error": f"Worker exited {process.returncode}",
                }
            output.seek(0)
            try:
                result = json.load(output)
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


def _wait(process, repository: str, timeout: int, state: dict) -> bool:
    start = monotonic()
    while remaining := max(0, timeout - (monotonic() - start)):
        try:
            process.wait(timeout=min(remaining, 30))
            return True
        except subprocess.TimeoutExpired:
            elapsed = int(monotonic() - start)
            if elapsed < timeout:
                _log(
                    repository,
                    f"still running ({state['stage']}, {elapsed}s/{timeout}s)",
                )
    return process.poll() is not None


def _stream_progress(repository: str, progress, state: dict) -> None:
    with progress:
        for line in progress:
            try:
                update = json.loads(line)
            except ValueError:
                continue
            if not isinstance(update, dict) or not isinstance(update.get("stage"), str):
                continue
            if update["stage"] != state["stage"]:
                for field in tuple(state):
                    if field not in {"stage", "issue_run_id"}:
                        del state[field]
            state.update(
                (key, value)
                for key, value in update.items()
                if key
                in {
                    "stage",
                    "month",
                    "issue_run_id",
                    "active_run_id",
                    "resource",
                    "page",
                    "parent",
                    "snapshot",
                    "state",
                }
            )
            detail = " ".join(
                f"{key}={value}"
                for key, value in update.items()
                if key != "stage" and value is not None
            )
            _log(repository, f"{update['stage']} {detail}".rstrip())


def _log(repository: str, message: str) -> None:
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    print(f"{timestamp} [{repository}] {message}", file=sys.stderr, flush=True)


def _record_timeout(repository: str, run_id: str | None) -> str | None:
    if run_id is None:
        return None
    try:
        with connect() as db:
            if not pipeline_repo.try_repository_lock(db, repository):
                return "Could not mark interrupted ingestion; rerun can resume its checkpoint"
            sources_repo.fail_interrupted_run(db, UUID(run_id), repository, "Timeout")
    except Exception as error:  # noqa: BLE001
        return f"Could not mark interrupted ingestion: {type(error).__name__}"
    return None
