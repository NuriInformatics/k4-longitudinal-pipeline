CREATE MATERIALIZED VIEW analytics.repository_month_features AS
WITH author_activity AS (
    SELECT version.id AS dataset_version_id, scan.repository_id,
           date_trunc('month', commit.committed_at AT TIME ZONE 'UTC')::date AS month,
           commit.author_identity_id, count(*) AS commit_count
    FROM analytics.dataset_versions AS version
    JOIN operational.git_history_scans AS scan ON scan.id = version.git_scan_id
        AND scan.study_id = version.study_id
    JOIN operational.git_history_scan_commits AS member ON member.scan_id = scan.id
    JOIN operational.commits AS commit ON commit.id = member.commit_id
    GROUP BY 1, 2, 3, 4
), ranked_authors AS (
    SELECT *, row_number() OVER (
        PARTITION BY dataset_version_id, repository_id, month
        ORDER BY commit_count DESC, author_identity_id
    ) AS contributor_rank
    FROM author_activity
), git_activity AS (
    SELECT dataset_version_id, repository_id, month,
           sum(commit_count)::bigint AS commits,
           CASE WHEN bool_and(author_identity_id IS NOT NULL) THEN count(*) END
               AS active_git_authors,
           CASE WHEN bool_and(author_identity_id IS NOT NULL)
                THEN sum(commit_count) FILTER (WHERE contributor_rank <= 3)::double precision
                     / sum(commit_count)
           END AS top_3_git_author_share
    FROM ranked_authors
    GROUP BY 1, 2, 3
)
SELECT
    code.dataset_version_id, code.repository_id, code.month, code.commit_sha,
    code.analysis_run_id, code.snapshot_status, code.metrics_status,
    code.file_count, code.loc, code.function_count, code.complexity_mean,
    code.complexity_median, code.complexity_p90, code.complexity_max, code.loc_delta,
    code.churn_status, code.first_parent_commits, code.additions, code.deletions,
    code.churn, code.binary_changes, code.failed_diffs,
    CASE WHEN scan.id IS NOT NULL THEN 'complete' ELSE 'unavailable' END AS git_coverage,
    CASE WHEN scan.id IS NOT NULL THEN COALESCE(git.commits, 0) END AS commits,
    CASE WHEN scan.id IS NOT NULL AND git.commits IS NULL THEN 0
         ELSE git.active_git_authors END AS active_git_authors,
    git.top_3_git_author_share,
    CASE WHEN audit.month IS NOT NULL THEN 'audited_external' ELSE code.issue_coverage END AS issue_coverage,
    code.observed_issues_opened, code.observed_bug_labeled_issues_opened,
    CASE WHEN audit.month IS NOT NULL THEN code.observed_issues_opened END AS issues_opened,
    CASE WHEN audit.month IS NOT NULL THEN bugs.issue_count END AS bug_reports,
    version.input_manifest #>> '{issue_event_input,coverage}' AS issue_event_coverage,
    CASE WHEN version.input_manifest #>> '{issue_event_input,coverage}' = 'unverified'
         THEN closes.issue_count END AS observed_issues_closed,
    closes.median_seconds AS observed_median_issue_close_seconds,
    version.input_manifest #>> '{pull_input,coverage}' AS pull_coverage,
    version.input_manifest #>> '{review_input,coverage}' AS review_coverage,
    CASE WHEN version.input_manifest #>> '{pull_input,coverage}' = 'unverified'
         THEN opened.pull_count END AS observed_pulls_opened,
    CASE WHEN version.input_manifest #>> '{pull_input,coverage}' = 'unverified'
         THEN merged.pull_count END AS observed_pulls_merged,
    opened.median_review_seconds AS observed_median_first_review_seconds,
    merged.median_merge_seconds AS observed_median_merge_seconds
FROM analytics.pilot_month_features AS code
JOIN analytics.dataset_versions AS version ON version.id = code.dataset_version_id
LEFT JOIN operational.git_history_scans AS scan ON scan.id = version.git_scan_id
    AND scan.repository_id = code.repository_id AND scan.study_id = version.study_id
LEFT JOIN git_activity AS git ON git.dataset_version_id = code.dataset_version_id
    AND git.repository_id = code.repository_id AND git.month = code.month
LEFT JOIN analytics.dataset_issue_audits AS audit ON audit.dataset_version_id = code.dataset_version_id
    AND audit.repository_id = code.repository_id AND audit.month = code.month
LEFT JOIN LATERAL (
    SELECT count(*) AS issue_count
    FROM jsonb_each(audit.classifications) AS issue
    WHERE issue.value ->> 'classification' = 'bug'
) AS bugs ON audit.month IS NOT NULL
LEFT JOIN LATERAL (
    SELECT count(*) AS issue_count,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY issue.elapsed_seconds) AS median_seconds
    FROM analytics.dataset_issue_closes AS issue
    WHERE issue.dataset_version_id = code.dataset_version_id
      AND issue.repository_id = code.repository_id AND issue.month = code.month
) AS closes ON true
LEFT JOIN LATERAL (
    SELECT count(*) AS pull_count,
           percentile_cont(0.5) WITHIN GROUP (
               ORDER BY EXTRACT(EPOCH FROM (pull.first_review_at - pull.created_at))::double precision
           ) AS median_review_seconds
    FROM analytics.dataset_pull_inputs AS pull
    WHERE pull.dataset_version_id = code.dataset_version_id AND pull.repository_id = code.repository_id
      AND pull.created_at >= code.month::timestamp AT TIME ZONE 'UTC'
      AND pull.created_at < (code.month + INTERVAL '1 month') AT TIME ZONE 'UTC'
) AS opened ON true
LEFT JOIN LATERAL (
    SELECT count(*) AS pull_count,
           percentile_cont(0.5) WITHIN GROUP (
               ORDER BY EXTRACT(EPOCH FROM (pull.merged_at - pull.created_at))::double precision
           ) FILTER (WHERE pull.merged_at >= pull.created_at) AS median_merge_seconds
    FROM analytics.dataset_pull_inputs AS pull
    WHERE pull.dataset_version_id = code.dataset_version_id AND pull.repository_id = code.repository_id
      AND pull.merged_at >= code.month::timestamp AT TIME ZONE 'UTC'
      AND pull.merged_at < (code.month + INTERVAL '1 month') AT TIME ZONE 'UTC'
) AS merged ON true;

CREATE UNIQUE INDEX repository_month_features_key
    ON analytics.repository_month_features (dataset_version_id, repository_id, month);

CREATE VIEW analytics.monthly_churn_bug_pairs AS
WITH calendar_pairs AS (
    SELECT base.dataset_version_id, base.repository_id, base.month, base.churn,
           next_month.month AS outcome_month,
           next_month.issue_coverage AS outcome_issue_coverage,
           next_month.bug_reports AS next_month_bug_reports
    FROM analytics.repository_month_features AS base
    LEFT JOIN analytics.repository_month_features AS next_month
        ON next_month.dataset_version_id = base.dataset_version_id
       AND next_month.repository_id = base.repository_id
       AND next_month.month = (base.month + INTERVAL '1 month')::date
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
SELECT pair.*,
       CASE WHEN pair.churn IS NOT NULL AND pair.outcome_month IS NOT NULL
                 AND sizes.low_count >= 2 AND sizes.high_count >= 2
            THEN CASE WHEN pair.churn <= sizes.threshold THEN 'low' ELSE 'high' END
       END AS churn_group
FROM calendar_pairs AS pair
LEFT JOIN group_sizes AS sizes USING (dataset_version_id, repository_id);
