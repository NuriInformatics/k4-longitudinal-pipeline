import sys
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from time import sleep
from uuid import UUID

from psycopg import Error

from app.database import batches
from app.database.connection import connect
from app.pipeline.runs.scheduler import run_job


def serve_queue() -> None:
    with connect(autocommit=True) as lock:
        while not batches.try_dispatcher_lock(lock):
            sleep(2)
        batches.requeue_interrupted(lock)
        while True:
            batch = batches.next_batch(lock)
            if batch is None:
                sleep(2)
            else:
                _dispatch(batch)


def _dispatch(batch: dict) -> None:
    batch_id = batch["id"]
    with connect() as db:
        jobs = batches.queued_jobs(db, batch_id)
    with ThreadPoolExecutor(max_workers=batch["workers"]) as pool:
        for _ in pool.map(partial(_execute, batch_id, batch["retry_seconds"]), jobs):
            pass
    with connect() as db:
        batches.finish_batch(db, batch_id)


def _execute(batch_id: UUID, retry_seconds: int, job: dict) -> None:
    position = job["position"]
    with connect() as db:
        batches.start_job(db, batch_id, position)
    try:
        result = run_job(
            job["repository"],
            job["ref"],
            retry_seconds,
            progress=partial(_progress, batch_id, position),
        )
    except Exception as error:  # noqa: BLE001
        result = {"status": "failed", "stage": "worker", "error": type(error).__name__}
    error = _log_text(result["error"]) if result.get("error") else None
    detail = f": {error}" if error else ""
    message = f"{result['status']} ({result['stage']}){detail}"
    with connect() as db:
        batches.append_log(db, batch_id, position, _log_text(message))
        batches.finish_job(db, batch_id, position, result, error)


def _progress(batch_id: UUID, position: int, message: str) -> None:
    try:
        with connect() as db:
            batches.append_log(db, batch_id, position, _log_text(message))
    except Error as error:
        print(
            f"Log batch {batch_id} gagal disimpan: {type(error).__name__}",
            file=sys.stderr,
            flush=True,
        )


def _log_text(message: str) -> str:
    return " ".join(message.replace("\x00", "").split())[:1000] or "Worker update"
