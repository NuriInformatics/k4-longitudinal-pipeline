from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from app.helpers import constants


def freeze_issue_closes(
    db: Connection[DictRow], version_id: UUID, study_id: UUID, repository: str
) -> None:
    db.execute(
        """
        WITH events AS (
            SELECT DISTINCT ON (event.event_id) event.*
            FROM analytics.observation_sources AS source
            JOIN operational.issue_event_observations AS event ON event.source_response_id = source.id
            WHERE source.study_id = %(study)s AND source.repository = %(repo)s
                AND source.resource = 'issue_events'
                AND (source.issue_id IS NULL OR source.issue_id = event.issue_id)
            ORDER BY event.event_id, source.fetched_at, source.id
        )
        INSERT INTO analytics.dataset_issue_closes (
            dataset_version_id, repository_id, month, issue_id, event_id,
            issue_response_id, event_response_id, elapsed_seconds
        )
        SELECT DISTINCT ON (snapshot.month, issue.issue_id)
            snapshot.dataset_version_id, issue.repository_id, snapshot.month, issue.issue_id,
            event.event_id, issue.source_response_id, event.source_response_id,
            EXTRACT(EPOCH FROM (event.occurred_at - issue.created_at))
        FROM analytics.snapshots AS snapshot
        JOIN analytics.study_issues AS issue ON issue.repository_id = snapshot.repository_id
        JOIN events AS event ON event.issue_id = issue.issue_id
            AND event.event_type = 'closed' AND event.occurred_at >= issue.created_at
            AND event.occurred_at >= snapshot.month::timestamp AT TIME ZONE 'UTC'
            AND event.occurred_at < (snapshot.month + INTERVAL '1 month') AT TIME ZONE 'UTC'
        WHERE snapshot.dataset_version_id = %(version)s AND issue.study_id = %(study)s
            AND issue.repository = %(repo)s
        ORDER BY snapshot.month, issue.issue_id, event.occurred_at DESC, event.event_id DESC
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
        WITH sources AS MATERIALIZED (
            SELECT id, resource, fetched_at, pull_request_id
            FROM analytics.observation_sources
            WHERE study_id = %(study)s AND repository = %(repo)s
                AND resource IN ('pull_requests', 'reviews')
        ), pulls AS (
            SELECT DISTINCT ON (pull.pull_request_id) pull.*
            FROM sources AS source
            JOIN operational.pull_observations AS pull ON pull.source_response_id = source.id
            WHERE source.resource = 'pull_requests' AND pull.repository_id = %(repo_id)s
            ORDER BY pull.pull_request_id, pull.updated_at DESC, source.fetched_at DESC,
                     source.id DESC
        ), reviews AS (
            SELECT DISTINCT ON (review.review_id) review.*
            FROM sources AS source
            JOIN operational.review_observations AS review ON review.source_response_id = source.id
                AND review.pull_request_id = source.pull_request_id
            WHERE source.resource = 'reviews'
            ORDER BY review.review_id, source.fetched_at DESC, source.id DESC
        ), first_reviews AS (
            SELECT DISTINCT ON (review.pull_request_id) review.*
            FROM reviews AS review
            JOIN pulls AS pull ON pull.pull_request_id = review.pull_request_id
            WHERE review.submitted_at >= pull.created_at AND upper(review.state) <> 'PENDING'
            ORDER BY review.pull_request_id, review.submitted_at, review.review_id
        )
        INSERT INTO analytics.dataset_pull_inputs (
            dataset_version_id, repository_id, pull_request_id, source_response_id,
            created_at, merged_at, first_review_at, review_response_id
        )
        SELECT %(version)s, pull.repository_id, pull.pull_request_id, pull.source_response_id,
               pull.created_at, pull.merged_at, review.submitted_at, review.source_response_id
        FROM pulls AS pull
        LEFT JOIN first_reviews AS review USING (pull_request_id)
        """,
        {
            "version": version_id,
            "study": study_id,
            "repo_id": repository_id,
            "repo": repository,
        },
    )


def insert_issue_coverage(
    db: Connection[DictRow], version_id: UUID, repository_id: int, month: str, row: dict
) -> None:
    db.execute(
        """
        INSERT INTO analytics.dataset_issue_coverage (
            dataset_version_id, repository_id, month, evidence, issue_count
        ) VALUES (%s, %s, %s, %s, %s)
        """,
        (version_id, repository_id, month, row["evidence"], row["issue_count"]),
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


def lock_publication(db: Connection[DictRow]) -> None:
    db.execute(
        "SELECT pg_advisory_xact_lock(%s)", (constants.DATASET_PUBLICATION_LOCK_KEY,)
    )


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
