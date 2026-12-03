from psycopg import Connection
from psycopg.rows import DictRow

from app.database.github import operational


def insert_links(
    db: Connection[DictRow], events: list[dict], raw: dict, issue_id: int
) -> int:
    repository_id = operational.require_repository_id(db, raw["repository"])
    unmatched = 0
    for event in events:
        pull = _find_pull(db, repository_id, event)
        if pull is None:
            unmatched += 1
            continue
        _insert_link(db, event, pull, issue_id, raw)
    return unmatched


def _find_pull(db: Connection[DictRow], repository_id: int, event: dict) -> dict | None:
    if event["relation_type"] == "references":
        return db.execute(
            """
            SELECT id, repository_id, source_response_id
            FROM operational.pull_requests
            WHERE repository_id = %s AND number = %s
            """,
            (repository_id, event["number"]),
        ).fetchone()
    matches = db.execute(
        """
        SELECT id, repository_id, source_response_id
        FROM operational.pull_requests
        WHERE repository_id = %s AND lower(merge_sha) = %s AND merged_at <= %s
        LIMIT 2
        """,
        (repository_id, event["merge_sha"], event["occurred_at"]),
    ).fetchall()
    return matches[0] if len(matches) == 1 else None


def _insert_link(
    db: Connection[DictRow], event: dict, pull: dict, issue_id: int, raw: dict
) -> None:
    db.execute(
        """
        INSERT INTO operational.pull_request_issue_links (
            repository_id, pull_request_id, issue_id, relation_type, evidence_url,
            observed_at, source_response_id, pull_source_response_id
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (pull_request_id, issue_id, relation_type, evidence_url) DO NOTHING
        """,
        (
            pull["repository_id"],
            pull["id"],
            issue_id,
            event["relation_type"],
            event["evidence_url"],
            raw["fetched_at"],
            raw["id"],
            pull["source_response_id"],
        ),
    )
