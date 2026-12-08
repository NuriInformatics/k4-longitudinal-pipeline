import os
from contextlib import contextmanager
from uuid import UUID, uuid4

from psycopg.errors import UndefinedTable, UniqueViolation

from app.database import batches
from app.database import sources as sources_repo
from app.database.connection import connect
from app.pipeline.sources import SourceError, require_active_source


def submit_batch(
    repository: str | None, ref: str | None, workers: int, retry_seconds: int
) -> dict:
    port = _dashboard_port()
    with _submission() as db:
        names = (
            [require_active_source(db, repository)["full_name"]]
            if repository is not None
            else sources_repo.active_names_for_batch(db)
        )
        if not names:
            raise SourceError("Tidak ada repo aktif; daftarkan lewat pipeline add")
        jobs = [(name, ref) for name in names]
        batch = _enqueue(db, jobs, workers, retry_seconds)
    return _receipt(batch, len(jobs), port)


def retry_batch(batch_id: UUID, repository: str | None = None) -> dict:
    port = _dashboard_port()
    with _submission() as db:
        original = batches.read_batch(db, batch_id)
        if original is None:
            raise SourceError("Batch tidak ditemukan")
        if original["finished_at"] is None:
            raise SourceError("Batch masih berjalan. Tunggu sampai selesai.")
        failed = batches.retryable_jobs(db, batch_id)
        if repository is not None:
            failed = [
                job for job in failed if job["repository"].lower() == repository.lower()
            ]
        if not failed:
            raise SourceError("Tidak ada job gagal yang cocok di batch ini")
        names = {
            name: require_active_source(db, name)["full_name"]
            for name in sorted((job["repository"] for job in failed), key=str.lower)
        }
        jobs = [(names[job["repository"]], job["ref"]) for job in failed]
        batch = _enqueue(db, jobs, original["workers"], original["retry_seconds"])
    return {**_receipt(batch, len(jobs), port), "retry_of": batch_id}


def _dashboard_port() -> int:
    port = os.environ.get("DASHBOARD_PORT", "8000")
    if (
        not port.isascii()
        or not port.isdecimal()
        or len(port) > 5
        or not 1 <= int(port) <= 65535
    ):
        raise SourceError("DASHBOARD_PORT harus berupa nomor port 1–65535")
    return int(port)


@contextmanager
def _submission():
    try:
        with connect() as db:
            yield db
    except UniqueViolation:
        raise SourceError(
            "Ada repo yang masih dalam antrean atau sedang berjalan. Cek dashboard Runs."
        ) from None
    except UndefinedTable:
        raise SourceError(
            "Antrean belum tersedia. Jalankan make up untuk menerapkan migrasi."
        ) from None


def _enqueue(db, jobs, workers, retry_seconds):
    return batches.insert_batch(
        db, uuid4(), jobs, min(workers, len(jobs)), retry_seconds
    )


def _receipt(batch, count: int, port: int) -> dict:
    return {
        "message": "Batch diterima",
        "batch_id": batch["id"],
        "status": "queued",
        "repositories": count,
        "workers": batch["workers"],
        "retry_budget_seconds": batch["retry_seconds"],
        "submitted_at": batch["submitted_at"].isoformat(),
        "dashboard_url": f"http://127.0.0.1:{port}/dashboard/runs/{batch['id']}",
    }
