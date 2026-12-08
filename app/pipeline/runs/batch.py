import os
from uuid import uuid4

from psycopg.errors import UndefinedTable, UniqueViolation

from app.database import batches
from app.database import sources as sources_repo
from app.database.connection import connect
from app.pipeline.sources import SourceError, require_active_source


def submit_batch(
    repository: str | None, ref: str | None, workers: int, retry_seconds: int
) -> dict:
    port = os.environ.get("DASHBOARD_PORT", "8000")
    if (
        not port.isascii()
        or not port.isdecimal()
        or len(port) > 5
        or not 1 <= int(port) <= 65535
    ):
        raise SourceError("DASHBOARD_PORT harus berupa nomor port 1–65535")
    try:
        with connect() as db:
            names = (
                [require_active_source(db, repository)["full_name"]]
                if repository is not None
                else sources_repo.active_names_for_batch(db)
            )
            if not names:
                raise SourceError("Tidak ada repo aktif; daftarkan lewat pipeline add")
            batch = batches.insert_batch(
                db, uuid4(), names, ref, min(workers, len(names)), retry_seconds
            )
    except UniqueViolation:
        raise SourceError(
            "Ada repo yang masih dalam antrean atau sedang berjalan. Cek dashboard Runs."
        ) from None
    except UndefinedTable:
        raise SourceError(
            "Antrean belum tersedia. Jalankan make up untuk menerapkan migrasi."
        ) from None
    return {
        "message": "Batch diterima",
        "batch_id": batch["id"],
        "status": "queued",
        "repositories": len(names),
        "workers": batch["workers"],
        "retry_budget_seconds": batch["retry_seconds"],
        "submitted_at": batch["submitted_at"].isoformat(),
        "dashboard_url": f"http://127.0.0.1:{int(port)}/dashboard/runs/{batch['id']}",
    }
