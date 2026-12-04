from datetime import date
from uuid import UUID

from psycopg import Connection, sql
from psycopg.rows import DictRow


def list_versions(
    db: Connection[DictRow], repository: str | None, *, limit: int, offset: int
) -> list[dict]:
    return db.execute(
        """
        SELECT id AS dataset_version_id, study_id, transform_version, built_at,
               input_manifest->>'repository' AS repository,
               input_manifest->>'tip_sha' AS tip_sha
        FROM analytics.dataset_versions
        WHERE (%(repo)s::text IS NULL
               OR lower(input_manifest->>'repository') = lower(%(repo)s))
        ORDER BY built_at DESC, id DESC
        LIMIT %(limit)s OFFSET %(offset)s
        """,
        {"repo": repository, "limit": limit, "offset": offset},
    ).fetchall()


def read_version(db: Connection[DictRow], version_id: UUID) -> dict | None:
    return db.execute(
        """
        SELECT version.id AS dataset_version_id, version.study_id,
               version.transform_version, version.built_at,
               study.definition->>'start' AS study_start,
               study.definition->>'end_exclusive' AS study_end_exclusive,
               study.definition->>'timezone' AS timezone,
               version.input_manifest->>'repository' AS repository,
               version.input_manifest->>'ref' AS ref,
               version.input_manifest->>'tip_sha' AS tip_sha,
               version.input_manifest->'source_scope_version' AS source_scope_version,
               version.input_manifest->'source_roots' AS source_roots,
               version.input_manifest->>'analysis_config_sha256' AS analysis_config_sha256,
               version.input_manifest #> '{issue_input,bug_label_rule}' AS bug_label_rule,
               version.input_manifest #>> '{issue_input,coverage}' AS issue_input_coverage,
               version.input_manifest #>> '{issue_input,coverage_basis}' AS issue_input_coverage_basis,
               ARRAY(SELECT coverage.month FROM analytics.dataset_issue_coverage AS coverage
                     WHERE coverage.dataset_version_id = version.id
                     ORDER BY coverage.repository_id, coverage.month) AS verified_issue_months
        FROM analytics.dataset_versions AS version
        JOIN analytics.studies AS study ON study.id = version.study_id
        WHERE version.id = %s
        """,
        (version_id,),
    ).fetchone()


def read_months(
    db: Connection[DictRow],
    version_id: UUID,
    *,
    start: date | None,
    end: date | None,
    limit: int,
    offset: int,
) -> list[dict]:
    return _series(
        db,
        version_id,
        start,
        end,
        limit,
        offset,
        sql.Identifier("analytics", "repository_month_features"),
        sql.SQL("""repository_id, month, commit_sha, snapshot_status, metrics_status,
                   file_count, loc, function_count, complexity_mean, complexity_median,
                   complexity_p90, complexity_max, loc_delta, churn_status, churn,
                   additions, deletions, issue_coverage, observed_issues_opened,
                   observed_bug_labeled_issues_opened, bug_reports"""),
    )


def read_pairs(
    db: Connection[DictRow],
    version_id: UUID,
    *,
    start: date | None,
    end: date | None,
    limit: int,
    offset: int,
) -> list[dict]:
    return _series(
        db,
        version_id,
        start,
        end,
        limit,
        offset,
        sql.Identifier("analytics", "monthly_churn_bug_pairs"),
        sql.SQL("""repository_id, month, churn, churn_group, outcome_month,
                   outcome_issue_coverage, outcome_issue_ids_verified,
                   next_month_bug_labeled_issues, next_month_bug_reports"""),
    )


def _series(db, version_id, start, end, limit, offset, view, columns):
    query = sql.SQL("""
        SELECT {columns} FROM {view}
        WHERE dataset_version_id = %(id)s
            AND (%(start)s::date IS NULL OR month >= %(start)s)
            AND (%(end)s::date IS NULL OR month <= %(end)s)
        ORDER BY month, repository_id
        LIMIT %(limit)s OFFSET %(offset)s
        """).format(columns=columns, view=view)
    return db.execute(
        query,
        {
            "id": version_id,
            "start": start,
            "end": end,
            "limit": limit,
            "offset": offset,
        },
    ).fetchall()
