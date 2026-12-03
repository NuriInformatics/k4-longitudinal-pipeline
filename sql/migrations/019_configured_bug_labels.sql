CREATE OR REPLACE VIEW analytics.pilot_month_features AS
SELECT
    code.*,
    churn.status AS churn_status,
    churn.first_parent_commits,
    churn.additions,
    churn.deletions,
    churn.additions + churn.deletions AS churn,
    churn.binary_changes,
    churn.failed_diffs,
    version.input_manifest #>> '{issue_input,coverage}' AS issue_coverage,
    CASE WHEN version.input_manifest #>> '{issue_input,coverage}' = 'unverified'
        THEN observed.issue_count
    END AS observed_issues_opened,
    NULL::bigint AS issues_opened,
    NULL::bigint AS bug_reports,
    CASE WHEN version.input_manifest #>> '{issue_input,coverage}' = 'unverified'
              AND (
                  version.input_manifest #>> '{issue_input,bug_label_rule,name}' IS NOT NULL
                  OR version.input_manifest #>> '{issue_input,bug_label_rule,names,0}' IS NOT NULL
              )
              AND observed.classified_count = observed.issue_count
        THEN observed.bug_label_count
    END AS observed_bug_labeled_issues_opened
FROM analytics.snapshot_code_features AS code
JOIN analytics.dataset_versions AS version ON version.id = code.dataset_version_id
LEFT JOIN analytics.snapshot_churn AS churn
    USING (dataset_version_id, repository_id, month)
LEFT JOIN LATERAL (
    SELECT count(*) AS issue_count,
           count(issue.bug_label_seen) AS classified_count,
           count(*) FILTER (WHERE issue.bug_label_seen) AS bug_label_count
    FROM analytics.dataset_issue_inputs AS issue
    WHERE issue.dataset_version_id = code.dataset_version_id
      AND issue.repository_id = code.repository_id
      AND issue.month = code.month
) AS observed ON true;
