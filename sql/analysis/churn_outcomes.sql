WITH selected AS (
    SELECT DISTINCT ON (lower(input_manifest->>'repository'))
        id, study_id, input_manifest->>'repository' AS repo,
        input_manifest->>'tip_sha' AS tip_sha
    FROM analytics.dataset_versions
    WHERE study_id = :'study_id'::uuid
      AND transform_version = :'transform_version'
      AND built_at <= :'as_of'::timestamptz
    ORDER BY lower(input_manifest->>'repository'), built_at DESC, id DESC
), series AS (
    SELECT selected.repo, selected.id AS dataset_version_id, selected.tip_sha,
           pair.month, pair.churn, pair.churn_group, pair.outcome_month,
           pair.outcome_issue_ids_verified, pair.next_month_bug_labeled_issues,
           pair.next_month_bug_reports, feature.loc, feature.commits,
           feature.observed_bug_labeled_issues_opened, coverage.issue_count AS verified_issues_opened,
           CASE WHEN coverage.month IS NOT NULL
                THEN feature.observed_bug_labeled_issues_opened END AS verified_bug_labeled_issues_opened
    FROM selected
    JOIN analytics.monthly_churn_bug_pairs AS pair ON pair.dataset_version_id = selected.id
    JOIN analytics.repository_month_features AS feature
      ON feature.dataset_version_id = pair.dataset_version_id
     AND feature.repository_id = pair.repository_id AND feature.month = pair.month
    LEFT JOIN analytics.dataset_issue_coverage AS coverage
      ON coverage.dataset_version_id = pair.dataset_version_id
     AND coverage.repository_id = pair.repository_id AND coverage.month = pair.month
)
SELECT *,
    sum(churn) OVER (PARTITION BY dataset_version_id, EXTRACT(YEAR FROM month)) AS observed_year_churn,
    count(churn) OVER (PARTITION BY dataset_version_id, EXTRACT(YEAR FROM month)) AS observed_year_churn_months
FROM series
ORDER BY repo, month;
