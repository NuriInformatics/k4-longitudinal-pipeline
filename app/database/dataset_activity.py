from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb


def freeze_issue_closes(
    db: Connection[DictRow], version_id: UUID, study_id: UUID, repository: str
) -> None:
    db.execute(
        """
        INSERT INTO analytics.dataset_issue_closes (
            dataset_version_id, repository_id, month, issue_id, event_id,
            issue_response_id, event_response_id, elapsed_seconds
        )
        SELECT DISTINCT ON (snapshot.month, issue.id)
            snapshot.dataset_version_id, issue.repository_id, snapshot.month, issue.id,
            event.id, issue.source_response_id, event.source_response_id,
            EXTRACT(EPOCH FROM (event.occurred_at - issue.created_at))
        FROM analytics.snapshots AS snapshot
        JOIN operational.issues AS issue ON issue.repository_id = snapshot.repository_id
        JOIN operational.issue_events AS event ON event.issue_id = issue.id
            AND event.event_type = 'closed' AND event.occurred_at >= issue.created_at
            AND event.occurred_at >= snapshot.month::timestamp AT TIME ZONE 'UTC'
            AND event.occurred_at < (snapshot.month + INTERVAL '1 month') AT TIME ZONE 'UTC'
        JOIN raw.api_responses AS source ON source.id = issue.source_response_id
        JOIN pipeline.tasks AS issue_task ON issue_task.id = source.task_id
        JOIN pipeline.runs AS issue_run ON issue_run.id = issue_task.run_id
        JOIN raw.api_responses AS evidence ON evidence.id = event.source_response_id
        JOIN pipeline.tasks AS event_task ON event_task.id = evidence.task_id
        JOIN pipeline.runs AS event_run ON event_run.id = event_task.run_id
        WHERE snapshot.dataset_version_id = %(version)s AND issue_run.study_id = %(study)s
            AND event_run.study_id = %(study)s
            AND source.repository = %(repo)s AND issue_task.repository = %(repo)s
            AND evidence.repository = %(repo)s AND event_task.repository = %(repo)s
            AND issue_task.resource = 'issues' AND event_task.resource = 'issue_events'
            AND source.processing_status = 'processed' AND evidence.processing_status = 'processed'
        ORDER BY snapshot.month, issue.id, event.occurred_at DESC, event.id DESC
        """,
        {"version": version_id, "study": study_id, "repo": repository},
    )


def freeze_pulls(
    db: Connection[DictRow],
    version_id: UUID,
    study_id: UUID,
    repository_id: int,
    repository: str,
) -> None:
    db.execute(
        """
        INSERT INTO analytics.dataset_pull_inputs (
            dataset_version_id, repository_id, pull_request_id, source_response_id,
            created_at, merged_at, first_review_at, review_response_id
        )
        SELECT %(version)s, pull.repository_id, pull.id, pull.source_response_id,
               pull.created_at, pull.merged_at, review.submitted_at, review.source_response_id
        FROM operational.pull_requests AS pull
        JOIN raw.api_responses AS raw ON raw.id = pull.source_response_id
        JOIN pipeline.tasks AS task ON task.id = raw.task_id
        JOIN pipeline.runs AS run ON run.id = task.run_id
        LEFT JOIN LATERAL (
            SELECT review.submitted_at, review.source_response_id
            FROM operational.reviews AS review
            JOIN raw.api_responses AS evidence ON evidence.id = review.source_response_id
            JOIN pipeline.tasks AS scope ON scope.id = evidence.task_id
            JOIN pipeline.runs AS review_run ON review_run.id = scope.run_id
            WHERE review.pull_request_id = pull.id AND scope.pull_request_id = pull.id
                AND review.submitted_at >= pull.created_at AND upper(review.state) <> 'PENDING'
                AND scope.resource = 'reviews' AND review_run.study_id = %(study)s
                AND evidence.repository = %(repo)s AND scope.repository = %(repo)s
                AND evidence.processing_status = 'processed'
            ORDER BY review.submitted_at, review.id
            LIMIT 1
        ) AS review ON true
        WHERE pull.repository_id = %(repo_id)s AND raw.repository = %(repo)s
            AND task.repository = %(repo)s AND task.resource = 'pull_requests'
            AND raw.processing_status = 'processed' AND run.study_id = %(study)s
        """,
        {
            "version": version_id,
            "study": study_id,
            "repo_id": repository_id,
            "repo": repository,
        },
    )


def insert_audit(
    db: Connection[DictRow], version_id: UUID, repository_id: int, row: dict
) -> None:
    db.execute(
        """
        INSERT INTO analytics.dataset_issue_audits (
            dataset_version_id, repository_id, month, evidence, classifications
        )
        VALUES (%s, %s, %s, %s, %s)
        """,
        (
            version_id,
            repository_id,
            row["month"],
            row["evidence"],
            Jsonb(row["classifications"]),
        ),
    )


def issue_response_ids(db: Connection[DictRow], version_id: UUID, month: str) -> dict:
    rows = db.execute(
        """
        SELECT issue_id, source_response_id FROM analytics.dataset_issue_inputs
        WHERE dataset_version_id = %s AND month = %s
        """,
        (version_id, month),
    ).fetchall()
    return {str(row["issue_id"]): str(row["source_response_id"]) for row in rows}


def lock_feature_build(db: Connection[DictRow]) -> None:
    db.execute("SELECT pg_advisory_xact_lock(289112026)")


def refresh_features(db: Connection[DictRow]) -> None:
    db.execute("REFRESH MATERIALIZED VIEW analytics.repository_month_features")


def read_pairs(db: Connection[DictRow], version_id: UUID) -> list[dict]:
    return db.execute(
        """
        SELECT * FROM analytics.monthly_churn_bug_pairs
        WHERE dataset_version_id = %s ORDER BY repository_id, month
        """,
        (version_id,),
    ).fetchall()
