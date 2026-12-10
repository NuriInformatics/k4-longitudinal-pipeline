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


def latest_log_id(db, batch_id: UUID) -> str | None:
    row = db.execute(
        "SELECT id::text AS cursor FROM pipeline.batch_logs "
        "WHERE batch_id = %s ORDER BY pipeline.batch_logs.id DESC LIMIT 1",
        (batch_id,),
    ).fetchone()
    return row["cursor"] if row else None


def batch_logs(
    db, batch_id: UUID, *, after: int, limit: int, kinds: list[str] | None = None
) -> list[dict]:
    rows = db.execute(
        """
        SELECT log.id::text AS id, log.position, job.repository, log.logged_at,
               log.message
        FROM pipeline.batch_logs AS log
        JOIN pipeline.batch_jobs AS job USING (batch_id, position)
        CROSS JOIN LATERAL (
            SELECT CASE
                WHEN starts_with(log.message, 'completed (') THEN 'completed'
                WHEN log.message ~ '^failed [(][^)]*[)]: Retry budget of [0-9]+s exhausted:'
                    THEN 'retry_exhausted'
                WHEN starts_with(log.message, 'failed (') THEN 'failed'
                WHEN starts_with(log.message, %s) OR log.message ~ (
                    '^[^ ]+ (month=[^ ]+ )?state=(git_retry|github_network_retry|github_http_retry'
                    || '|github_rate_limit|github_cooldown|retry_recovered)( |$)'
                ) THEN 'retry'
                ELSE 'progress'
            END AS kind
        ) AS category
        WHERE log.batch_id = %s AND log.id > %s AND (%s OR category.kind = ANY(%s))
        ORDER BY log.id DESC LIMIT %s
        """,
        (f"{constants.WORKER_WAIT_STAGE} ", batch_id, after, not kinds, kinds, limit),
    ).fetchall()
    return rows[::-1]
