from datetime import date
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow


def insert_churn(
    db: Connection[DictRow], version_id: UUID, repository_id: int, months: list[dict]
) -> None:
    with db.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO analytics.snapshot_churn (
                dataset_version_id, repository_id, month, status, first_parent_commits,
                additions, deletions, binary_changes, failed_diffs
            )
            VALUES (
                %(version_id)s, %(repository_id)s, %(month)s, %(status)s,
                %(first_parent_commits)s, %(additions)s, %(deletions)s,
                %(binary_changes)s, %(failed_diffs)s
            )
            """,
            (
                row | {"version_id": version_id, "repository_id": repository_id}
                for row in months
            ),
        )


def input_manifest(
    db: Connection[DictRow], study_id: UUID, repository: str, resource: str
) -> dict:
    runs = db.execute(
        """
        SELECT run.id, run.status, task.status AS task_status,
               count(raw.id) AS processed_pages
        FROM pipeline.runs AS run
        JOIN pipeline.tasks AS task ON task.run_id = run.id
        JOIN raw.api_responses AS raw ON raw.task_id = task.id
            AND raw.repository = task.repository AND raw.processing_status = 'processed'
        WHERE run.study_id = %s AND task.repository = %s AND task.resource = %s
        GROUP BY run.id, task.status
        ORDER BY run.started_at, run.id, task.status
        """,
        (study_id, repository, resource),
    ).fetchall()
    return {
        "coverage": "unverified" if runs else "unavailable",
        "coverage_basis": "processed-resource-pages-not-monthly-coverage",
        "runs_with_processed_pages": [row | {"id": str(row["id"])} for row in runs],
    }


def study_issue_ids(
    db: Connection[DictRow], study_id: UUID, repository: str, month: date
) -> set[int]:
    rows = db.execute(
        """
        SELECT issue_id FROM analytics.study_issues
        WHERE study_id = %s AND repository = %s
            AND created_at >= (%s::timestamp AT TIME ZONE 'UTC')
            AND created_at < ((%s::date + INTERVAL '1 month') AT TIME ZONE 'UTC')
        """,
        (study_id, repository, month, month),
    ).fetchall()
    return {row["issue_id"] for row in rows}


def freeze_issue_inputs(
    db: Connection[DictRow],
    version_id: UUID,
    study_id: UUID,
    repository: str,
    bug_labels: tuple[str, ...],
) -> None:
    db.execute(
        """
        INSERT INTO analytics.dataset_issue_inputs (
            dataset_version_id, repository_id, month, issue_id, source_response_id,
            bug_label_seen
        )
        SELECT snapshot.dataset_version_id, issue.repository_id, snapshot.month,
               issue.issue_id, issue.source_response_id,
               CASE WHEN %(labels)s::text[] IS NOT NULL
                         AND jsonb_typeof(issue.labels) = 'array'
                    THEN EXISTS (
                        SELECT 1
                        FROM unnest(%(labels)s::text[]) AS label(name)
                        WHERE issue.labels @> jsonb_build_array(jsonb_build_object('name', label.name))
                    )
               END
        FROM analytics.snapshots AS snapshot
        JOIN analytics.study_issues AS issue ON issue.repository_id = snapshot.repository_id
            AND issue.created_at >= (snapshot.month::timestamp AT TIME ZONE 'UTC')
            AND issue.created_at < ((snapshot.month + INTERVAL '1 month') AT TIME ZONE 'UTC')
        WHERE snapshot.dataset_version_id = %(version_id)s AND issue.study_id = %(study_id)s
            AND issue.repository = %(repository)s
        """,
        {
            "version_id": version_id,
            "study_id": study_id,
            "repository": repository,
            "labels": list(bug_labels) or None,
        },
    )


def read_months(db: Connection[DictRow], version_id: UUID) -> list[dict]:
    return db.execute(
        """
        SELECT * FROM analytics.repository_month_features
        WHERE dataset_version_id = %s
        ORDER BY repository_id, month
        """,
        (version_id,),
    ).fetchall()
