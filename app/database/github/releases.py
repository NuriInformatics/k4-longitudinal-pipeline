from psycopg import Connection
from psycopg.rows import DictRow

from app.database.github import operational


def upsert_releases(db: Connection[DictRow], records: list[dict], raw: dict) -> None:
    if not records:
        return
    repository_id = operational.require_repository_id(db, raw["repository"])
    for release in records:
        _upsert_release(db, release, raw, repository_id)


def _upsert_release(
    db: Connection[DictRow], release: dict, raw: dict, repository_id: int
) -> None:
    db.execute(
        """
        INSERT INTO operational.releases (
            id, repository_id, tag_name, target_commitish, draft, prerelease,
            published_at, resolved_commit_sha, tag_resolution_status, tag_observed_at,
            observed_at, source_response_id, tag_source_response_id
        )
        VALUES (
            %(id)s, %(repository_id)s, %(tag_name)s, %(target_commitish)s, %(draft)s, %(prerelease)s,
            %(published_at)s, %(resolved_commit_sha)s, %(tag_resolution_status)s, %(tag_observed_at)s,
            %(observed_at)s, %(source_response_id)s, %(tag_source_response_id)s
        )
        ON CONFLICT (id) DO UPDATE SET
            tag_name = EXCLUDED.tag_name,
            target_commitish = EXCLUDED.target_commitish,
            draft = EXCLUDED.draft,
            prerelease = EXCLUDED.prerelease,
            published_at = EXCLUDED.published_at,
            resolved_commit_sha = EXCLUDED.resolved_commit_sha,
            tag_resolution_status = EXCLUDED.tag_resolution_status,
            tag_observed_at = EXCLUDED.tag_observed_at,
            observed_at = EXCLUDED.observed_at,
            source_response_id = EXCLUDED.source_response_id,
            tag_source_response_id = EXCLUDED.tag_source_response_id
        WHERE releases.repository_id = EXCLUDED.repository_id
          AND releases.observed_at <= EXCLUDED.observed_at
        """,
        release
        | {
            "repository_id": repository_id,
            "observed_at": raw["fetched_at"],
            "source_response_id": raw["id"],
        },
    )
