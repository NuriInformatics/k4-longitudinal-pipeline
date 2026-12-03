from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from app.database.github import study_observations


def require_repository_id(db: Connection[DictRow], full_name: str) -> int:
    repository = db.execute(
        """
        SELECT id
        FROM operational.repositories
        WHERE lower(full_name) = lower(%s)
        """,
        (full_name,),
    ).fetchone()
    if repository is None:
        raise ValueError("Repository metadata must be integrated first")
    return repository["id"]


def upsert_repository(db: Connection[DictRow], item: dict, raw: dict) -> None:
    db.execute(
        """
        INSERT INTO operational.repositories (
            id, full_name, owner, name, main_language, license_spdx,
            default_branch, created_at, observed_at, source_response_id
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (id) DO UPDATE SET
            full_name = EXCLUDED.full_name,
            owner = EXCLUDED.owner,
            name = EXCLUDED.name,
            main_language = EXCLUDED.main_language,
            license_spdx = EXCLUDED.license_spdx,
            default_branch = EXCLUDED.default_branch,
            observed_at = EXCLUDED.observed_at,
            source_response_id = EXCLUDED.source_response_id
        WHERE repositories.observed_at <= EXCLUDED.observed_at
        """,
        (
            item["id"],
            item["full_name"],
            item["owner"]["login"],
            item["name"],
            item.get("language"),
            (item.get("license") or {}).get("spdx_id"),
            item["default_branch"],
            item["created_at"],
            raw["fetched_at"],
            raw["id"],
        ),
    )


def upsert_issues(db: Connection[DictRow], records: list[dict], raw: dict) -> None:
    repository_id = require_repository_id(db, raw["repository"])
    for item in records:
        user = item.get("user")
        if user:
            upsert_account(db, user, raw)
        if _upsert_issue(db, repository_id, item, user["id"] if user else None, raw):
            _sync_issue_labels(db, repository_id, item, raw)
    study_observations.insert_issues(db, records, repository_id, raw)


def upsert_account(db: Connection[DictRow], user: dict, raw: dict) -> None:
    db.execute(
        """
        INSERT INTO operational.accounts (
            id, login, account_type, observed_at, source_response_id
        )
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (id) DO UPDATE SET
            login = EXCLUDED.login,
            account_type = EXCLUDED.account_type,
            observed_at = EXCLUDED.observed_at,
            source_response_id = EXCLUDED.source_response_id
        WHERE accounts.observed_at <= EXCLUDED.observed_at
        """,
        (user["id"], user["login"], user["type"], raw["fetched_at"], raw["id"]),
    )


def _upsert_issue(
    db: Connection[DictRow],
    repository_id: int,
    item: dict,
    opened_by_account_id: int | None,
    raw: dict,
) -> bool:
    accepted = db.execute(
        """
        INSERT INTO operational.issues (
            id, repository_id, number, opened_by_account_id, title, current_state,
            created_at, updated_at, closed_at, labels, observed_at,
            source_response_id
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (id) DO UPDATE SET
            title = EXCLUDED.title,
            opened_by_account_id = EXCLUDED.opened_by_account_id,
            current_state = EXCLUDED.current_state,
            updated_at = EXCLUDED.updated_at,
            closed_at = EXCLUDED.closed_at,
            labels = EXCLUDED.labels,
            observed_at = EXCLUDED.observed_at,
            source_response_id = EXCLUDED.source_response_id
        WHERE (issues.updated_at, issues.observed_at)
            <= (EXCLUDED.updated_at, EXCLUDED.observed_at)
        RETURNING 1
        """,
        (
            item["id"],
            repository_id,
            item["number"],
            opened_by_account_id,
            item["title"],
            item["state"],
            item["created_at"],
            item["updated_at"],
            item.get("closed_at"),
            Jsonb(item["labels"]),
            raw["fetched_at"],
            raw["id"],
        ),
    ).fetchone()
    return accepted is not None


def _sync_issue_labels(
    db: Connection[DictRow], repository_id: int, item: dict, raw: dict
) -> None:
    issue_id = item["id"]
    labels = item["labels"]
    for label in labels:
        _upsert_label(db, repository_id, label, raw)
        _upsert_issue_label(db, repository_id, issue_id, label["id"], raw)

    db.execute(
        """
        DELETE FROM operational.issue_labels
        WHERE issue_id = %s
          AND NOT (label_id = ANY(%s))
        """,
        (issue_id, [label["id"] for label in labels]),
    )


def _upsert_label(
    db: Connection[DictRow], repository_id: int, label: dict, raw: dict
) -> None:
    db.execute(
        """
        INSERT INTO operational.labels (
            id, repository_id, current_name, observed_at, source_response_id
        )
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (id) DO UPDATE SET
            current_name = EXCLUDED.current_name,
            observed_at = EXCLUDED.observed_at,
            source_response_id = EXCLUDED.source_response_id
        WHERE labels.observed_at <= EXCLUDED.observed_at
        """,
        (label["id"], repository_id, label["name"], raw["fetched_at"], raw["id"]),
    )


def _upsert_issue_label(
    db: Connection[DictRow],
    repository_id: int,
    issue_id: int,
    label_id: int,
    raw: dict,
) -> None:
    db.execute(
        """
        INSERT INTO operational.issue_labels (
            issue_id, label_id, repository_id, observed_at, source_response_id
        )
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (issue_id, label_id) DO UPDATE SET
            observed_at = EXCLUDED.observed_at,
            source_response_id = EXCLUDED.source_response_id
        WHERE issue_labels.observed_at <= EXCLUDED.observed_at
        """,
        (issue_id, label_id, repository_id, raw["fetched_at"], raw["id"]),
    )
