from uuid import UUID

from app.helpers import constants

_SUMMARY = """
    SELECT batch.id, batch.submitted_at, batch.started_at, batch.finished_at,
           batch.workers, batch.retry_seconds, counts.*
    FROM pipeline.batches AS batch
    CROSS JOIN LATERAL (
        SELECT count(*) AS total,
               count(*) FILTER (WHERE status = 'queued') AS queued,
               count(*) FILTER (WHERE status = 'running') AS running,
               count(*) FILTER (WHERE status = 'completed') AS completed,
               count(*) FILTER (WHERE status = 'failed') AS failed
        FROM pipeline.batch_jobs
        WHERE batch_id = batch.id
    ) AS counts
"""


def recent_batches(db, *, limit: int, offset: int) -> list[dict]:
    return db.execute(
        _SUMMARY + "ORDER BY batch.submitted_at DESC, batch.id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def batch_summary(db, batch_id: UUID) -> dict | None:
    return db.execute(_SUMMARY + "WHERE batch.id = %s", (batch_id,)).fetchone()


def batch_jobs(db, batch_id: UUID, *, limit: int, offset: int) -> list[dict]:
    return db.execute(
        """
        SELECT job.position, job.repository, job.status, job.started_at, job.finished_at,
               job.error, split_part(latest.message, 'resource=', 2) AS waiting_for
        FROM pipeline.batch_jobs AS job
        LEFT JOIN LATERAL (
            SELECT message FROM pipeline.batch_logs AS log
            WHERE log.batch_id = job.batch_id AND log.position = job.position
              AND log.logged_at >= job.started_at
              AND log.message NOT LIKE 'still running (%%'
            ORDER BY log.id DESC LIMIT 1
        ) AS latest ON job.status = 'running' AND latest.message LIKE %s
        WHERE job.batch_id = %s
        ORDER BY job.position LIMIT %s OFFSET %s
        """,
        (f"{constants.WORKER_WAIT_STAGE} resource=%", batch_id, limit, offset),
    ).fetchall()


def batch_logs(db, batch_id: UUID, *, after: int, limit: int) -> list[dict]:
    return db.execute(
        """
        SELECT log.id::text AS id, log.position, job.repository, log.logged_at,
               left(log.message, 1000) AS message
        FROM pipeline.batch_logs AS log
        JOIN pipeline.batch_jobs AS job USING (batch_id, position)
        WHERE log.batch_id = %s AND log.id > %s
        ORDER BY log.id LIMIT %s
        """,
        (batch_id, after, limit),
    ).fetchall()
