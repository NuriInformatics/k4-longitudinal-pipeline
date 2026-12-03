CREATE TABLE analytics.dataset_issue_coverage (
    dataset_version_id uuid NOT NULL,
    repository_id bigint NOT NULL,
    month date NOT NULL,
    evidence text NOT NULL CHECK (btrim(evidence) <> ''),
    issue_count bigint NOT NULL CHECK (issue_count >= 0),
    PRIMARY KEY (dataset_version_id, repository_id, month),
    FOREIGN KEY (dataset_version_id, repository_id, month) REFERENCES analytics.snapshots
);

CREATE OR REPLACE VIEW analytics.monthly_churn_bug_pairs AS
WITH calendar_pairs AS (
    SELECT base.dataset_version_id, base.repository_id, base.month, base.churn,
           next_month.month AS outcome_month,
           next_month.issue_coverage AS outcome_issue_coverage,
           next_month.bug_reports AS next_month_bug_reports,
           coverage.month IS NOT NULL AS outcome_issue_ids_verified,
           CASE WHEN coverage.month IS NOT NULL
                THEN next_month.observed_bug_labeled_issues_opened
           END AS next_month_bug_labeled_issues
    FROM analytics.repository_month_features AS base
    LEFT JOIN analytics.repository_month_features AS next_month
        ON next_month.dataset_version_id = base.dataset_version_id
       AND next_month.repository_id = base.repository_id
       AND next_month.month = (base.month + INTERVAL '1 month')::date
    LEFT JOIN analytics.dataset_issue_coverage AS coverage
        ON coverage.dataset_version_id = next_month.dataset_version_id
       AND coverage.repository_id = next_month.repository_id AND coverage.month = next_month.month
), thresholds AS (
    SELECT dataset_version_id, repository_id,
           percentile_disc(0.5) WITHIN GROUP (ORDER BY churn) AS threshold
    FROM calendar_pairs
    WHERE churn IS NOT NULL AND outcome_month IS NOT NULL
    GROUP BY 1, 2
), group_sizes AS (
    SELECT threshold.dataset_version_id, threshold.repository_id, threshold.threshold,
           count(*) FILTER (WHERE pair.churn <= threshold.threshold) AS low_count,
           count(*) FILTER (WHERE pair.churn > threshold.threshold) AS high_count
    FROM thresholds AS threshold
    JOIN calendar_pairs AS pair USING (dataset_version_id, repository_id)
    WHERE pair.churn IS NOT NULL AND pair.outcome_month IS NOT NULL
    GROUP BY 1, 2, 3
)
SELECT pair.dataset_version_id, pair.repository_id, pair.month, pair.churn,
       pair.outcome_month, pair.outcome_issue_coverage, pair.next_month_bug_reports,
       CASE WHEN pair.churn IS NOT NULL AND pair.outcome_month IS NOT NULL
                 AND sizes.low_count >= 2 AND sizes.high_count >= 2
            THEN CASE WHEN pair.churn <= sizes.threshold THEN 'low' ELSE 'high' END
       END AS churn_group,
       pair.outcome_issue_ids_verified, pair.next_month_bug_labeled_issues
FROM calendar_pairs AS pair
LEFT JOIN group_sizes AS sizes USING (dataset_version_id, repository_id);
