from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb


def insert_issues(
    db: Connection[DictRow], records: list[dict], repository_id: int, raw: dict
) -> None:
    if not records:
        return
    with db.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO operational.issue_observations (
                source_response_id, issue_id, repository_id, created_at, updated_at, labels
            ) VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (
                (
                    raw["id"],
                    item["id"],
                    repository_id,
                    item["created_at"],
                    item["updated_at"],
                    Jsonb([{"name": label["name"]} for label in item["labels"]]),
                )
                for item in records
            ),
        )


def insert_issue_events(
    db: Connection[DictRow], records: list[dict], raw: dict
) -> None:
    if not records:
        return
    with db.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO operational.issue_event_observations (
                source_response_id, event_id, issue_id, event_type, occurred_at
            ) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (
                (
                    raw["id"],
                    item["id"],
                    item["issue_id"],
                    item["event_type"],
                    item["occurred_at"],
                )
                for item in records
            ),
        )


def insert_pulls(
    db: Connection[DictRow], records: list[dict], repository_id: int, raw: dict
) -> None:
    if not records:
        return
    with db.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO operational.pull_observations (
                source_response_id, pull_request_id, repository_id, created_at, updated_at,
                merged_at
            ) VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (
                (
                    raw["id"],
                    item["id"],
                    repository_id,
                    item["created_at"],
                    item["updated_at"],
                    item["merged_at"],
                )
                for item in records
            ),
        )


def insert_reviews(
    db: Connection[DictRow], records: list[dict], pull_request_id: int, raw: dict
) -> None:
    if not records:
        return
    with db.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO operational.review_observations (
                source_response_id, review_id, pull_request_id, state, submitted_at
            ) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (
                (
                    raw["id"],
                    item["id"],
                    pull_request_id,
                    item["state"],
                    item["submitted_at"],
                )
                for item in records
            ),
        )


def all_pages_recorded(
    db: Connection[DictRow], study_id: UUID, repository: str
) -> bool:
    return db.execute(
        """
        SELECT NOT EXISTS (
            SELECT 1
            FROM pipeline.runs AS run
            JOIN pipeline.tasks AS task ON task.run_id = run.id
            JOIN raw.api_responses AS raw ON raw.task_id = task.id AND raw.repository = task.repository
            WHERE run.study_id = %s AND task.repository = %s
                AND task.resource IN ('issues', 'issue_events', 'pull_requests', 'reviews')
                AND raw.processing_status = 'processed' AND NOT raw.observations_recorded
        ) AS recorded
        """,
        (study_id, repository),
    ).fetchone()["recorded"]


def mark_recorded(db: Connection[DictRow], raw_id: UUID) -> None:
    db.execute(
        "UPDATE raw.api_responses SET observations_recorded = true WHERE id = %s",
        (raw_id,),
    )
