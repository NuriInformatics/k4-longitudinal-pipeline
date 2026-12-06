WITH selected AS (
    SELECT DISTINCT ON (lower(input_manifest->>'repository'))
        id, study_id, transform_version, built_at, input_manifest
    FROM analytics.dataset_versions
    WHERE study_id = :'study_id'::uuid
      AND transform_version = :'transform_version'
      AND built_at <= :'as_of'::timestamptz
    ORDER BY lower(input_manifest->>'repository'), built_at DESC, id DESC
)
SELECT selected.input_manifest->>'repository' AS repo,
       selected.study_id, selected.transform_version, selected.built_at,
       selected.input_manifest->>'tip_sha' AS tip_sha,
       selected.input_manifest->>'source_scope_version' AS source_scope_version,
       selected.input_manifest->>'analysis_config_sha256' AS analysis_config_sha256,
       feature.*,
       coverage.issue_count AS verified_issues_opened,
       CASE WHEN coverage.month IS NOT NULL
            THEN feature.observed_bug_labeled_issues_opened END AS verified_bug_labeled_issues_opened,
       pair.churn_group, pair.outcome_month, pair.outcome_issue_coverage,
       pair.outcome_issue_ids_verified, pair.next_month_bug_labeled_issues,
       pair.next_month_bug_reports
FROM selected
JOIN analytics.repository_month_features AS feature ON feature.dataset_version_id = selected.id
JOIN analytics.monthly_churn_bug_pairs AS pair
  ON pair.dataset_version_id = feature.dataset_version_id
 AND pair.repository_id = feature.repository_id AND pair.month = feature.month
LEFT JOIN analytics.dataset_issue_coverage AS coverage
  ON coverage.dataset_version_id = feature.dataset_version_id
 AND coverage.repository_id = feature.repository_id AND coverage.month = feature.month
ORDER BY repo, feature.month;
