from psycopg import Connection
from psycopg.rows import DictRow

from app.database.github import operational, study_observations


def upsert_reviews(
    db: Connection[DictRow], records: list[dict], raw: dict, pull_request_id: int
) -> None:
    for item in records:
        reviewer = item["user"]
        if reviewer is not None:
            operational.upsert_account(db, reviewer, raw)
        _upsert_review(db, item, raw, pull_request_id)
    study_observations.insert_reviews(db, records, pull_request_id, raw)


def _upsert_review(
    db: Connection[DictRow], item: dict, raw: dict, pull_request_id: int
) -> None:
    reviewer = item["user"]
    result = db.execute(
        """
        INSERT INTO operational.reviews (
            id, pull_request_id, reviewer_account_id, state, submitted_at,
            observed_at, source_response_id
        )
        VALUES (
            %(id)s, %(pull_request_id)s, %(reviewer_account_id)s, %(state)s,
            %(submitted_at)s, %(observed_at)s, %(source_response_id)s
        )
        ON CONFLICT (id) DO UPDATE SET
            reviewer_account_id = EXCLUDED.reviewer_account_id,
            state = EXCLUDED.state,
            submitted_at = EXCLUDED.submitted_at,
            observed_at = EXCLUDED.observed_at,
            source_response_id = EXCLUDED.source_response_id
        WHERE reviews.pull_request_id = EXCLUDED.pull_request_id
          AND reviews.observed_at <= EXCLUDED.observed_at
        """,
        item
        | {
            "pull_request_id": pull_request_id,
            "reviewer_account_id": reviewer["id"] if reviewer is not None else None,
            "observed_at": raw["fetched_at"],
            "source_response_id": raw["id"],
        },
    )
    if result.rowcount == 0:
        existing = db.execute(
            "SELECT pull_request_id FROM operational.reviews WHERE id = %s",
            (item["id"],),
        ).fetchone()
        if existing["pull_request_id"] != pull_request_id:
            raise ValueError("GitHub review belongs to a different pull request")
