from psycopg import Connection
from psycopg.rows import DictRow

from app.database.github import operational, study_observations


def list_pull_requests(
    db: Connection[DictRow], repository: str, numbers: list[int]
) -> list[dict]:
    return db.execute(
        """
        SELECT pr.id, pr.number
        FROM operational.pull_requests AS pr
        JOIN operational.repositories AS repo ON repo.id = pr.repository_id
        WHERE lower(repo.full_name) = lower(%s) AND pr.number = ANY(%s)
        ORDER BY pr.number
        """,
        (repository, numbers),
    ).fetchall()


def upsert_pull_requests(
    db: Connection[DictRow], records: list[dict], raw: dict
) -> None:
    if not records:
        return
    repository_id = operational.require_repository_id(db, raw["repository"])
    for item in records:
        opener = item["user"]
        if opener is not None:
            operational.upsert_account(db, opener, raw)
        _upsert_pull_request(db, item, repository_id, raw)
    study_observations.insert_pulls(db, records, repository_id, raw)


def _upsert_pull_request(
    db: Connection[DictRow], item: dict, repository_id: int, raw: dict
) -> None:
    opener = item["user"]
    db.execute(
        """
        INSERT INTO operational.pull_requests (
            id, repository_id, number, opened_by_account_id, title,
            current_state, created_at, updated_at, closed_at, merged_at,
            base_sha, head_sha, merge_sha, observed_at, source_response_id
        )
        VALUES (
            %(id)s, %(repository_id)s, %(number)s, %(opened_by_account_id)s, %(title)s,
            %(current_state)s, %(created_at)s, %(updated_at)s, %(closed_at)s, %(merged_at)s,
            %(base_sha)s, %(head_sha)s, %(merge_sha)s, %(observed_at)s, %(source_response_id)s
        )
        ON CONFLICT (id) DO UPDATE SET
            repository_id = EXCLUDED.repository_id,
            number = EXCLUDED.number,
            opened_by_account_id = EXCLUDED.opened_by_account_id,
            title = EXCLUDED.title,
            current_state = EXCLUDED.current_state,
            updated_at = EXCLUDED.updated_at,
            closed_at = EXCLUDED.closed_at,
            merged_at = EXCLUDED.merged_at,
            base_sha = EXCLUDED.base_sha,
            head_sha = EXCLUDED.head_sha,
            merge_sha = EXCLUDED.merge_sha,
            observed_at = EXCLUDED.observed_at,
            source_response_id = EXCLUDED.source_response_id
        WHERE (pull_requests.updated_at, pull_requests.observed_at)
            <= (EXCLUDED.updated_at, EXCLUDED.observed_at)
        """,
        item
        | {
            "repository_id": repository_id,
            "opened_by_account_id": opener["id"] if opener is not None else None,
            "observed_at": raw["fetched_at"],
            "source_response_id": raw["id"],
        },
    )
