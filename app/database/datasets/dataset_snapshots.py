from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb


def insert_version(
    db: Connection[DictRow],
    study_id: UUID,
    transform_version: str,
    manifest: dict,
    git_scan_id: UUID | None,
) -> UUID:
    version_id = uuid4()
    db.execute(
        """
        INSERT INTO analytics.dataset_versions (
            id, study_id, transform_version, input_manifest, git_scan_id
        )
        VALUES (%s, %s, %s, %s, %s)
        """,
        (version_id, study_id, transform_version, Jsonb(manifest), git_scan_id),
    )
    return version_id


def mark_built(db: Connection[DictRow], version_id: UUID) -> None:
    db.execute(
        "UPDATE analytics.dataset_versions SET built_at = clock_timestamp() WHERE id = %s",
        (version_id,),
    )


def insert_snapshots(
    db: Connection[DictRow],
    version_id: UUID,
    repository_id: int,
    selection_rule: str,
    snapshots: list[dict],
    results: dict,
) -> None:
    with db.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO analytics.snapshots (
                dataset_version_id, repository_id, month, commit_id,
                analysis_run_id, status, selection_rule
            )
            VALUES (
                %s, %s, %s,
                (SELECT id FROM operational.commits WHERE repository_id = %s AND sha = %s),
                %s, %s, %s
            )
            """,
            (
                (
                    version_id,
                    repository_id,
                    snapshot["month"],
                    repository_id,
                    snapshot["commit_sha"],
                    _run_id(snapshot, results),
                    snapshot["status"],
                    selection_rule,
                )
                for snapshot in snapshots
            ),
        )


def _run_id(snapshot: dict, results: dict) -> UUID | None:
    sha = snapshot["commit_sha"]
    return None if sha is None else results[sha]["id"]
