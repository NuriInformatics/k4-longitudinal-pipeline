CREATE TABLE analytics.snapshot_churn (
    dataset_version_id uuid NOT NULL,
    repository_id bigint NOT NULL,
    month date NOT NULL,
    status text NOT NULL CHECK (status IN ('complete', 'partial', 'no_eligible_commit')),
    first_parent_commits bigint NOT NULL CHECK (first_parent_commits >= 0),
    additions bigint CHECK (additions >= 0),
    deletions bigint CHECK (deletions >= 0),
    binary_changes bigint NOT NULL CHECK (binary_changes >= 0),
    failed_diffs bigint NOT NULL CHECK (failed_diffs >= 0),
    PRIMARY KEY (dataset_version_id, repository_id, month),
    FOREIGN KEY (dataset_version_id, repository_id, month) REFERENCES analytics.snapshots,
    CHECK (
        (status = 'complete' AND additions IS NOT NULL AND deletions IS NOT NULL)
        OR (status <> 'complete' AND additions IS NULL AND deletions IS NULL)
    )
);

CREATE TABLE analytics.dataset_issue_inputs (
    dataset_version_id uuid NOT NULL,
    repository_id bigint NOT NULL,
    month date NOT NULL,
    issue_id bigint NOT NULL,
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    PRIMARY KEY (dataset_version_id, repository_id, issue_id),
    FOREIGN KEY (dataset_version_id, repository_id, month) REFERENCES analytics.snapshots,
    FOREIGN KEY (issue_id, repository_id) REFERENCES operational.issues (id, repository_id)
);

CREATE INDEX dataset_issue_inputs_by_month
    ON analytics.dataset_issue_inputs (dataset_version_id, repository_id, month);

CREATE VIEW analytics.pilot_month_features AS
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
    NULL::bigint AS bug_reports
FROM analytics.snapshot_code_features AS code
JOIN analytics.dataset_versions AS version ON version.id = code.dataset_version_id
LEFT JOIN analytics.snapshot_churn AS churn
    USING (dataset_version_id, repository_id, month)
LEFT JOIN LATERAL (
    SELECT count(*) AS issue_count
    FROM analytics.dataset_issue_inputs AS issue
    WHERE issue.dataset_version_id = code.dataset_version_id
      AND issue.repository_id = code.repository_id
      AND issue.month = code.month
) AS observed ON true;
