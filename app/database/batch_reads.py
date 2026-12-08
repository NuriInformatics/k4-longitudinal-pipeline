from uuid import UUID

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
        SELECT position, repository, status, started_at, finished_at, error
        FROM pipeline.batch_jobs
        WHERE batch_id = %s
        ORDER BY position LIMIT %s OFFSET %s
        """,
        (batch_id, limit, offset),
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
