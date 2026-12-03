from psycopg import Connection
from psycopg.rows import DictRow

from app.database.github import operational, study_observations


def list_issues(
    db: Connection[DictRow], repository: str, numbers: list[int]
) -> list[dict]:
    return db.execute(
        """
        SELECT issue.id, issue.number
        FROM operational.issues AS issue
        JOIN operational.repositories AS repo ON repo.id = issue.repository_id
        WHERE lower(repo.full_name) = lower(%s) AND issue.number = ANY(%s)
        ORDER BY issue.number
        """,
        (repository, numbers),
    ).fetchall()


def insert_issue_events(db: Connection[DictRow], events: list[dict], raw: dict) -> int:
    if not events:
        return 0

    issue_ids = {event["issue_id"] for event in events} - {None}
    rows = db.execute(
        """
        SELECT issue.id
        FROM operational.issues AS issue
        JOIN operational.repositories AS repo ON repo.id = issue.repository_id
        WHERE lower(repo.full_name) = lower(%s) AND issue.id = ANY(%s)
        """,
        (raw["repository"], list(issue_ids)),
    ).fetchall()
    known = {row["id"] for row in rows}

    matched = [event for event in events if event["issue_id"] in known]
    for event in matched:
        actor = event["actor"]
        if actor is not None:
            operational.upsert_account(db, actor, raw)
        _insert_event(db, event, actor["id"] if actor is not None else None, raw)
    study_observations.insert_issue_events(db, matched, raw)
    return len(events) - len(matched)


def _insert_event(
    db: Connection[DictRow], event: dict, actor_id: int | None, raw: dict
) -> None:
    db.execute(
        """
        INSERT INTO operational.issue_events (
            id, issue_id, actor_account_id, event_type, label_name_at_event,
            occurred_at, observed_at, source_response_id
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (id) DO NOTHING
        """,
        (
            event["id"],
            event["issue_id"],
            actor_id,
            event["event_type"],
            event["label_name_at_event"],
            event["occurred_at"],
            raw["fetched_at"],
            raw["id"],
        ),
    )
