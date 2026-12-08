def selected_versions(db, anchor, repository):
    if repository is not None:
        return [anchor]
    return db.execute(
        """
        SELECT DISTINCT ON (lower(input_manifest->>'repository'))
            id AS dataset_version_id, input_manifest->>'repository' AS repository,
            input_manifest->>'tip_sha' AS tip_sha, built_at
        FROM analytics.dataset_versions
        WHERE study_id = %(study_id)s AND transform_version = %(transform_version)s
          AND (built_at, id) <= (%(built_at)s, %(dataset_version_id)s)
          AND input_manifest->>'repository' IS NOT NULL
        ORDER BY lower(input_manifest->>'repository'), built_at DESC, id DESC
        """,
        anchor,
    ).fetchall()


def read_export(db, versions, *, start, end, limit=None, offset=0):
    return db.execute(
        """
        SELECT version.input_manifest->>'repository' AS repo,
               pair.dataset_version_id, version.study_id, version.transform_version,
               version.built_at, version.input_manifest->>'ref' AS ref,
               version.input_manifest->>'tip_sha' AS tip_sha,
               version.input_manifest->>'source_scope_version' AS source_scope_version,
               version.input_manifest->>'analysis_config_sha256' AS analysis_config_sha256,
               pair.repository_id, pair.month, feature.commit_sha,
               feature.snapshot_status, feature.metrics_status, feature.file_count,
               feature.loc, feature.function_count, feature.complexity_mean,
               feature.complexity_median, feature.complexity_p90, feature.complexity_max,
               feature.loc_delta, feature.churn_status, feature.first_parent_commits,
               feature.additions, feature.deletions, pair.churn, feature.binary_changes,
               feature.failed_diffs, pair.churn_group, feature.git_coverage, feature.commits,
               feature.active_git_authors, feature.top_3_git_author_share,
               feature.issue_coverage, feature.observed_issues_opened,
               feature.observed_bug_labeled_issues_opened, feature.issues_opened,
               feature.bug_reports, feature.issue_event_coverage,
               feature.observed_issues_closed, feature.observed_median_issue_close_seconds,
               feature.pull_coverage, feature.review_coverage, feature.observed_pulls_opened,
               feature.observed_pulls_merged, feature.observed_median_first_review_seconds,
               feature.observed_median_merge_seconds, pair.outcome_month,
               pair.outcome_issue_coverage, pair.outcome_issue_ids_verified,
               pair.next_month_bug_labeled_issues, pair.next_month_bug_reports
        FROM analytics.monthly_churn_bug_pairs AS pair
        JOIN analytics.dataset_versions AS version ON version.id = pair.dataset_version_id
        JOIN analytics.repository_month_features AS feature
          ON feature.dataset_version_id = pair.dataset_version_id
         AND feature.repository_id = pair.repository_id AND feature.month = pair.month
        WHERE pair.dataset_version_id = ANY(%(versions)s::uuid[])
          AND (%(start)s::date IS NULL OR pair.month >= %(start)s)
          AND (%(end)s::date IS NULL OR pair.month <= %(end)s)
        ORDER BY lower(version.input_manifest->>'repository'), pair.month, pair.repository_id
        LIMIT %(limit)s OFFSET %(offset)s
        """,
        {
            "versions": [version["dataset_version_id"] for version in versions],
            "start": start,
            "end": end,
            "limit": limit,
            "offset": offset,
        },
    ).fetchall()


def dataset_repositories(db):
    return db.execute(
        """
        SELECT min(input_manifest->>'repository') AS repository
        FROM analytics.dataset_versions
        WHERE input_manifest->>'repository' IS NOT NULL
        GROUP BY lower(input_manifest->>'repository')
        ORDER BY lower(input_manifest->>'repository')
        """
    ).fetchall()
