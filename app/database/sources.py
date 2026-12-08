from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow


def activate_source(
    db: Connection[DictRow], github_id: int, full_name: str
) -> dict | None:
    return db.execute(
        """
        INSERT INTO pipeline.sources AS source (github_id, full_name)
        VALUES (%s, %s)
        ON CONFLICT (github_id) DO UPDATE SET
            full_name = EXCLUDED.full_name, active = true
        WHERE lower(source.full_name) = lower(EXCLUDED.full_name)
        RETURNING github_id, full_name, active
        """,
        (github_id, full_name),
    ).fetchone()


def source_by_name(db: Connection[DictRow], repository: str) -> dict | None:
    return db.execute(
        """
        SELECT github_id, full_name, active
        FROM pipeline.sources
        WHERE lower(full_name) = lower(%s)
        FOR UPDATE
        """,
        (repository,),
    ).fetchone()


def deactivate_source(db: Connection[DictRow], github_id: int) -> dict:
    return db.execute(
        """
        UPDATE pipeline.sources SET active = false WHERE github_id = %s
        RETURNING github_id, full_name, active
        """,
        (github_id,),
    ).fetchone()


def list_sources(db: Connection[DictRow]) -> list[dict]:
    return db.execute(
        "SELECT github_id, full_name, active FROM pipeline.sources ORDER BY lower(full_name)"
    ).fetchall()


def active_names_for_batch(db: Connection[DictRow]) -> list[str]:
    rows = db.execute(
        "SELECT full_name FROM pipeline.sources WHERE active ORDER BY lower(full_name) FOR SHARE"
    ).fetchall()
    return [row["full_name"] for row in rows]


def list_runs(db: Connection[DictRow], repository: str) -> list[dict]:
    return db.execute(
        """
        SELECT id, mode, status, started_at
        FROM pipeline.runs
        WHERE lower(configuration->>'repository') = lower(%s)
        ORDER BY started_at DESC, id DESC
        """,
        (repository,),
    ).fetchall()


def blocking_run(db: Connection[DictRow], repository: str) -> dict | None:
    return db.execute(
        """
        SELECT id, status
        FROM pipeline.runs
        WHERE lower(configuration->>'repository') = lower(%s) AND status <> 'completed'
        ORDER BY started_at DESC, id DESC
        LIMIT 1
        """,
        (repository,),
    ).fetchone()


def latest_issue_run(
    db: Connection[DictRow], study_id: UUID, repository: str
) -> dict | None:
    return db.execute(
        """
        SELECT run.id, run.status, EXISTS (
            SELECT 1 FROM analytics.dataset_versions AS version
            WHERE version.study_id = run.study_id
              AND version.input_manifest #>> '{pin,issue_run_id}' = run.id::text
        ) AS frozen
        FROM pipeline.runs AS run
        WHERE run.study_id = %s AND lower(run.configuration->>'repository') = lower(%s)
          AND run.mode IN ('initial', 'incremental')
        ORDER BY run.started_at DESC, run.id DESC
        LIMIT 1
        """,
        (study_id, repository),
    ).fetchone()


def find_batch_activity_run(
    db: Connection[DictRow], repository: str, issue_run_id: str, mode: str
) -> UUID | None:
    row = db.execute(
        """
        SELECT id FROM pipeline.runs
        WHERE configuration->>'repository' = %s
          AND configuration->>'batch_issue_run_id' = %s AND mode = %s
        ORDER BY started_at DESC, id DESC
        LIMIT 1
        """,
        (repository, issue_run_id, mode),
    ).fetchone()
    return row["id"] if row else None


def fail_interrupted_run(
    db: Connection[DictRow], run_id: UUID, repository: str, reason: str
) -> None:
    db.execute(
        """
        WITH interrupted AS (
            UPDATE pipeline.runs SET status = 'failed'
            WHERE id = %s AND lower(configuration->>'repository') = lower(%s)
              AND status = 'running'
            RETURNING id
        )
        UPDATE pipeline.tasks SET status = 'failed', error = %s
        WHERE run_id IN (SELECT id FROM interrupted) AND status = 'running'
        """,
        (run_id, repository, reason),
    )


def conflicting_repository(
    db: Connection[DictRow], github_id: int, full_name: str
) -> bool:
    return db.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM operational.repositories
            WHERE (id = %s AND lower(full_name) <> lower(%s))
               OR (id <> %s AND lower(full_name) = lower(%s))
        ) AS conflict
        """,
        (github_id, full_name, github_id, full_name),
    ).fetchone()["conflict"]
