from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

_BATCH_LOCK_KEY = 289112027


def insert_batch(
    db: Connection[DictRow],
    batch_id: UUID,
    jobs: list[tuple[str, str | None]],
    workers: int,
    retry_seconds: int,
) -> dict:
    batch = db.execute(
        """
        INSERT INTO pipeline.batches (id, workers, retry_seconds) VALUES (%s, %s, %s)
        RETURNING id, submitted_at, workers, retry_seconds
        """,
        (batch_id, workers, retry_seconds),
    ).fetchone()
    with db.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO pipeline.batch_jobs (batch_id, position, repository, ref) VALUES (%s, %s, %s, %s)",
            [
                (batch_id, pos, repository, ref)
                for pos, (repository, ref) in enumerate(jobs, 1)
            ],
        )
    return batch


def read_batch(db: Connection[DictRow], batch_id: UUID) -> dict | None:
    return db.execute(
        "SELECT workers, retry_seconds, finished_at FROM pipeline.batches WHERE id = %s",
        (batch_id,),
    ).fetchone()


def retryable_jobs(db: Connection[DictRow], batch_id: UUID) -> list[dict]:
    return db.execute(
        """
        SELECT job.repository, job.ref
        FROM pipeline.batch_jobs AS job
        JOIN pipeline.batches AS original ON original.id = job.batch_id
        WHERE job.batch_id = %s AND job.status = 'failed'
          AND NOT EXISTS (
              SELECT 1 FROM pipeline.batch_jobs AS newer
              JOIN pipeline.batches AS batch ON batch.id = newer.batch_id
              WHERE lower(newer.repository) = lower(job.repository)
                AND newer.status = 'completed'
                AND (batch.submitted_at, batch.id) > (original.submitted_at, original.id)
          )
        ORDER BY job.position
        """,
        (batch_id,),
    ).fetchall()


def open_job(db: Connection[DictRow], repository: str) -> dict | None:
    return db.execute(
        """
        SELECT batch_id, status FROM pipeline.batch_jobs
        WHERE lower(repository) = lower(%s) AND status IN ('queued', 'running')
        """,
        (repository,),
    ).fetchone()


def try_dispatcher_lock(db: Connection[DictRow]) -> bool:
    return db.execute(
        "SELECT pg_try_advisory_lock(%s) AS acquired", (_BATCH_LOCK_KEY,)
    ).fetchone()["acquired"]


def requeue_interrupted(db: Connection[DictRow]) -> None:
    db.execute(
        "UPDATE pipeline.batch_jobs SET status = 'queued', started_at = NULL WHERE status = 'running'"
    )


def next_batch(db: Connection[DictRow]) -> dict | None:
    return db.execute(
        """
        WITH pending AS (
            SELECT id FROM pipeline.batches WHERE finished_at IS NULL
            ORDER BY submitted_at, id LIMIT 1
        )
        UPDATE pipeline.batches b SET started_at = COALESCE(b.started_at, clock_timestamp())
        FROM pending WHERE b.id = pending.id RETURNING b.id, b.workers, b.retry_seconds
        """
    ).fetchone()


def queued_jobs(db: Connection[DictRow], batch_id: UUID) -> list[dict]:
    return db.execute(
        """
        SELECT position, repository, ref FROM pipeline.batch_jobs
        WHERE batch_id = %s AND status = 'queued' ORDER BY position
        """,
        (batch_id,),
    ).fetchall()


def start_job(db: Connection[DictRow], batch_id: UUID, position: int) -> None:
    db.execute(
        """
        UPDATE pipeline.batch_jobs SET status = 'running', started_at = clock_timestamp()
        WHERE batch_id = %s AND position = %s AND status = 'queued'
        """,
        (batch_id, position),
    )


def append_log(
    db: Connection[DictRow], batch_id: UUID, position: int, message: str
) -> None:
    db.execute("SELECT id FROM pipeline.batches WHERE id = %s FOR UPDATE", (batch_id,))
    db.execute(
        "INSERT INTO pipeline.batch_logs (batch_id, position, message) VALUES (%s, %s, %s)",
        (batch_id, position, message),
    )


def finish_job(
    db: Connection[DictRow],
    batch_id: UUID,
    position: int,
    result: dict,
    error: str | None,
) -> None:
    db.execute(
        """
        UPDATE pipeline.batch_jobs
        SET status = %s, finished_at = clock_timestamp(), result = %s, error = %s
        WHERE batch_id = %s AND position = %s AND status = 'running'
        """,
        (result["status"], Jsonb(result), error, batch_id, position),
    )


def finish_batch(db: Connection[DictRow], batch_id: UUID) -> None:
    db.execute(
        """
        UPDATE pipeline.batches SET finished_at = clock_timestamp() WHERE id = %s
        AND NOT EXISTS (
            SELECT 1 FROM pipeline.batch_jobs WHERE batch_id = %s AND status IN ('queued', 'running')
        )
        """,
        (batch_id, batch_id),
    )
