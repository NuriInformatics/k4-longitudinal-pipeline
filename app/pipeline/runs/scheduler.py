import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from tempfile import TemporaryFile
from threading import Thread
from time import monotonic
from uuid import UUID

from app.database import pipeline as pipeline_repo
from app.database import sources as sources_repo
from app.database.connection import connect


def run_job(
    repository: str,
    ref: str | None,
    timeout: int,
    *,
    progress: Callable[[str], None] | None = None,
) -> dict:
    def report(message: str) -> None:
        _log(repository, message)
        if progress is not None:
            progress(message)

    command = [sys.executable, "-m", "app.pipeline.runs.job", repository, str(timeout)]
    if ref is not None:
        command.append(ref)
    try:
        report("starting")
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
                target=_stream_progress, args=(process.stderr, state, report)
            )
            reader.start()
            try:
                expired = _wait(process, state, report)
            finally:
                _kill_group(process)
                process.wait()
                reader.join()
            if expired is not None:
                return _retry_failure(repository, state, timeout, expired)
            state.pop("retry_window", None)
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


def _wait(process, state: dict, report: Callable[[str], None]) -> str | None:
    heartbeat = monotonic() + 30
    while True:
        try:
            process.wait(timeout=0.2)
            return None
        except subprocess.TimeoutExpired:
            now = monotonic()
            window = state.get("retry_window")
            if window is not None and now >= window[0]:
                return window[1]
            if now >= heartbeat:
                report(f"still running ({state['stage']})")
                heartbeat = now + 30


def _retry_failure(repository: str, state: dict, seconds: int, error: str) -> dict:
    result = {key: value for key, value in state.items() if key != "retry_window"}
    result.update(
        status="failed",
        reason="retry_budget_exhausted",
        error=f"Retry budget of {seconds}s exhausted: {error}",
    )
    if run_id := state.get("active_run_id") or state.get("issue_run_id"):
        try:
            with connect() as db:
                if pipeline_repo.try_repository_lock(db, repository):
                    sources_repo.fail_interrupted_run(
                        db, UUID(run_id), repository, "RetryBudgetExhausted"
                    )
        except Exception as recovery_error:  # noqa: BLE001
            _log(
                repository,
                f"Could not mark interrupted ingestion: {type(recovery_error).__name__}",
            )
    return result


def _stream_progress(progress, state: dict, report: Callable[[str], None]) -> None:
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
            if "retry_deadline" in update:
                deadline = update["retry_deadline"]
                if deadline is None:
                    state.pop("retry_window", None)
                else:
                    state["retry_window"] = (deadline, update["retry_error"])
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
                if key not in {"stage", "retry_deadline"} and value is not None
            )
            report(f"{update['stage']} {detail}".rstrip())


def _log(repository: str, message: str) -> None:
    timestamp = datetime.now(UTC).isoformat(timespec="seconds")
    print(f"{timestamp} [{repository}] {message}", file=sys.stderr, flush=True)
