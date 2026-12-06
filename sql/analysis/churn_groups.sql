WITH selected AS (
    SELECT DISTINCT ON (lower(input_manifest->>'repository'))
        id, input_manifest->>'repository' AS repo
    FROM analytics.dataset_versions
    WHERE study_id = :'study_id'::uuid
      AND transform_version = :'transform_version'
      AND built_at <= :'as_of'::timestamptz
    ORDER BY lower(input_manifest->>'repository'), built_at DESC, id DESC
), grouped AS (
    SELECT selected.repo, selected.id AS dataset_version_id, pair.churn_group,
           count(*) AS group_months,
           count(pair.next_month_bug_labeled_issues) AS verified_months,
           sum(pair.next_month_bug_labeled_issues) AS verified_label_total,
           avg(pair.next_month_bug_labeled_issues) AS mean_next_month_labels,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY pair.next_month_bug_labeled_issues)
               AS median_next_month_labels
    FROM selected
    JOIN analytics.monthly_churn_bug_pairs AS pair ON pair.dataset_version_id = selected.id
    WHERE pair.churn_group IN ('low', 'high')
    GROUP BY selected.repo, selected.id, pair.churn_group
)
SELECT low.repo, low.dataset_version_id,
       low.group_months AS low_months, high.group_months AS high_months,
       low.verified_months AS low_verified, high.verified_months AS high_verified,
       round(low.mean_next_month_labels, 2) AS low_mean, round(high.mean_next_month_labels, 2) AS high_mean,
       low.median_next_month_labels AS low_median, high.median_next_month_labels AS high_median,
       CASE WHEN low.verified_months >= 2 AND high.verified_months >= 2
            THEN round(high.mean_next_month_labels - low.mean_next_month_labels, 2)
       END AS high_minus_low_mean
FROM grouped AS low
JOIN grouped AS high USING (repo, dataset_version_id)
WHERE low.churn_group = 'low' AND high.churn_group = 'high'
ORDER BY low.repo;
