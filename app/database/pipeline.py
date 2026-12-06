from datetime import datetime
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from app.helpers import constants


# Share the old global lock so a worker running the serial version cannot overlap.
def try_worker_slot(db: Connection[DictRow]) -> bool:
    lock_key = constants.WORKER_LOCK_KEY
    compatible = db.execute(
        "SELECT pg_try_advisory_lock_shared(%s) AS acquired", (lock_key,)
    ).fetchone()["acquired"]
    if not compatible:
        return False
    for slot in range(constants.WORKER_SLOTS):
        if db.execute(
            "SELECT pg_try_advisory_lock(%s, %s) AS acquired", (lock_key, slot)
        ).fetchone()["acquired"]:
            return True
    db.execute("SELECT pg_advisory_unlock_shared(%s)", (lock_key,))
    return False


def try_repository_lock(db: Connection[DictRow], repository: str) -> bool:
    return db.execute(
        "SELECT pg_try_advisory_lock(%s, hashtext(lower(%s))) AS acquired",
        (constants.REPOSITORY_LOCK_KEY, repository),
    ).fetchone()["acquired"]


def github_cooldown(db: Connection[DictRow]) -> float:
    return db.execute(
        """
        SELECT GREATEST(0, EXTRACT(EPOCH FROM (retry_at - clock_timestamp())))::double precision
               AS seconds
        FROM pipeline.github_rate_limit
        WHERE singleton
        """
    ).fetchone()["seconds"]


def extend_github_cooldown(db: Connection[DictRow], seconds: float) -> None:
    db.execute(
        """
        UPDATE pipeline.github_rate_limit
        SET retry_at = greatest(
            retry_at, clock_timestamp() + make_interval(secs => %s)
        )
        WHERE singleton
        """,
        (seconds,),
    )


def store_study(db: Connection[DictRow], fingerprint: str, definition: dict) -> UUID:
    db.execute(
        """
        INSERT INTO analytics.studies (id, config_hash, definition)
        VALUES (%s, %s, %s)
        ON CONFLICT (config_hash) DO NOTHING
        """,
        (str(uuid4()), fingerprint, Jsonb(definition)),
    )
    study_id = find_study_id(db, fingerprint)
    assert study_id is not None
    return study_id


def find_study_id(db: Connection[DictRow], fingerprint: str) -> UUID | None:
    row = db.execute(
        "SELECT id FROM analytics.studies WHERE config_hash = %s",
        (fingerprint,),
    ).fetchone()
    return row["id"] if row else None


def latest_completed_issue_run_start(
    db: Connection[DictRow], study_id: UUID, repository: str
) -> datetime | None:
    previous = db.execute(
        """
        SELECT run.started_at
        FROM pipeline.runs AS run
        JOIN pipeline.tasks AS task ON task.run_id = run.id
        WHERE run.study_id = %s
          AND run.status = 'completed'
          AND task.repository = %s
          AND task.resource = 'issues'
          AND task.status = 'completed'
        ORDER BY run.started_at DESC
        LIMIT 1
        """,
        (study_id, repository),
    ).fetchone()
    return None if previous is None else previous["started_at"]


def insert_run(
    db: Connection[DictRow], run_id: str, study_id: UUID, mode: str, configuration: dict
) -> None:
    db.execute(
        """
        INSERT INTO pipeline.runs (id, study_id, mode, status, configuration)
        VALUES (%s, %s, %s, 'pending', %s)
        """,
        (run_id, study_id, mode, Jsonb(configuration)),
    )


def insert_task(
    db: Connection[DictRow],
    task_id: str,
    run_id: str,
    repository: str,
    resource: str,
    *,
    issue_id: int | None = None,
    pull_request_id: int | None = None,
) -> None:
    db.execute(
        """
        INSERT INTO pipeline.tasks (id, run_id, repository, resource, issue_id, pull_request_id)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (task_id, run_id, repository, resource, issue_id, pull_request_id),
    )


def insert_checkpoint(
    db: Connection[DictRow], task_id: str, url: str, params: dict
) -> None:
    db.execute(
        """
        INSERT INTO pipeline.checkpoints (task_id, next_url, next_params, status)
        VALUES (%s, %s, %s, 'pending')
        """,
        (task_id, url, Jsonb(params)),
    )


def get_run(db: Connection[DictRow], run_id: str | UUID) -> dict | None:
    return db.execute(
        "SELECT * FROM pipeline.runs WHERE id = %s",
        (run_id,),
    ).fetchone()


def list_tasks(db: Connection[DictRow], run_id: str | UUID) -> list[dict]:
    return db.execute(
        """
        SELECT task.id, task.repository, task.resource, task.status, task.attempts,
               task.error, task.unmatched_events, task.issue_id, task.observed_events,
               issue.number AS issue_number, task.pull_request_id, task.observed_reviews,
               pr.number AS pull_request_number, task.matched_link_events, task.unmatched_link_events
        FROM pipeline.tasks AS task
        LEFT JOIN operational.issues AS issue ON issue.id = task.issue_id
        LEFT JOIN operational.pull_requests AS pr ON pr.id = task.pull_request_id
        WHERE task.run_id = %s
        ORDER BY task.resource, COALESCE(issue.number, pr.number)
        """,
        (run_id,),
    ).fetchall()


def has_unfinished_tasks(db: Connection[DictRow], run_id: str | UUID) -> bool:
    return db.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM pipeline.tasks
            WHERE run_id = %s AND status NOT IN ('completed', 'unavailable')
        ) AS unfinished
        """,
        (run_id,),
    ).fetchone()["unfinished"]


def set_run_status(db: Connection[DictRow], run_id: str | UUID, status: str) -> None:
    db.execute(
        """
        UPDATE pipeline.runs
        SET status = %s,
            finished_at = CASE WHEN %s THEN now() ELSE NULL END
        WHERE id = %s
        """,
        (status, status == "completed", run_id),
    )


def start_task_attempt(db: Connection[DictRow], task_id: UUID) -> None:
    db.execute(
        """
        UPDATE pipeline.tasks
        SET status = 'running', attempts = attempts + 1, error = NULL
        WHERE id = %s
        """,
        (task_id,),
    )


def set_task_status(
    db: Connection[DictRow], task_id: UUID, status: str, *, error: str | None = None
) -> None:
    db.execute(
        """
        UPDATE pipeline.tasks
        SET status = %s, error = %s
        WHERE id = %s
        """,
        (status, error, task_id),
    )


def get_checkpoint(db: Connection[DictRow], task_id: UUID) -> dict:
    return db.execute(
        "SELECT * FROM pipeline.checkpoints WHERE task_id = %s",
        (task_id,),
    ).fetchone()


def add_unmatched_events(db: Connection[DictRow], task_id: UUID, count: int) -> None:
    db.execute(
        """
        UPDATE pipeline.tasks
        SET unmatched_events = unmatched_events + %s
        WHERE id = %s
        """,
        (count, task_id),
    )


def add_observed_events(db: Connection[DictRow], task_id: UUID, count: int) -> None:
    db.execute(
        """
        UPDATE pipeline.tasks
        SET observed_events = observed_events + %s
        WHERE id = %s
        """,
        (count, task_id),
    )


def add_observed_reviews(db: Connection[DictRow], task_id: UUID, count: int) -> None:
    db.execute(
        """
        UPDATE pipeline.tasks
        SET observed_reviews = observed_reviews + %s
        WHERE id = %s
        """,
        (count, task_id),
    )


def add_link_event_counts(
    db: Connection[DictRow], task_id: UUID, matched: int, unmatched: int
) -> None:
    db.execute(
        """
        UPDATE pipeline.tasks
        SET matched_link_events = matched_link_events + %s,
            unmatched_link_events = unmatched_link_events + %s
        WHERE id = %s
        """,
        (matched, unmatched, task_id),
    )


def advance_checkpoint(
    db: Connection[DictRow], task_id: UUID, response_id: UUID, next_url: str | None
) -> None:
    db.execute(
        """
        UPDATE pipeline.checkpoints
        SET next_url = %s,
            next_params = '{}',
            status = %s,
            last_response_id = %s
        WHERE task_id = %s
        """,
        (next_url, "running" if next_url else "completed", response_id, task_id),
    )
