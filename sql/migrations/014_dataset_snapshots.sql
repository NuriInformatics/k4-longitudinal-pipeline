CREATE TABLE analytics.dataset_versions (
    id uuid PRIMARY KEY,
    study_id uuid NOT NULL REFERENCES analytics.studies,
    transform_version text NOT NULL,
    built_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    input_manifest jsonb NOT NULL
);

CREATE TABLE analytics.snapshots (
    dataset_version_id uuid NOT NULL REFERENCES analytics.dataset_versions,
    repository_id bigint NOT NULL REFERENCES operational.repositories,
    month date NOT NULL CHECK (EXTRACT(DAY FROM month) = 1),
    commit_id bigint,
    analysis_run_id uuid,
    status text NOT NULL CHECK (status IN ('selected', 'no_eligible_commit')),
    selection_rule text NOT NULL,
    PRIMARY KEY (dataset_version_id, repository_id, month),
    FOREIGN KEY (commit_id, repository_id) REFERENCES operational.commits (id, repository_id),
    FOREIGN KEY (analysis_run_id, commit_id) REFERENCES operational.analysis_runs (id, commit_id),
    CHECK ((status = 'selected') = (commit_id IS NOT NULL)),
    CHECK (analysis_run_id IS NULL OR commit_id IS NOT NULL)
);

CREATE VIEW analytics.snapshot_code_features AS
WITH monthly AS (
    SELECT
        snapshot.dataset_version_id, snapshot.repository_id, snapshot.month,
        commit.sha AS commit_sha, snapshot.analysis_run_id,
        snapshot.status AS snapshot_status, run.status AS metrics_status,
        CASE WHEN run.status IN ('complete', 'empty') THEN files.file_count END AS file_count,
        CASE WHEN run.status IN ('complete', 'empty') THEN COALESCE(files.loc, 0) END AS loc,
        CASE WHEN run.status IN ('complete', 'empty') THEN functions.function_count END AS function_count,
        CASE WHEN run.status = 'complete' THEN functions.mean END AS complexity_mean,
        CASE WHEN run.status = 'complete' THEN functions.median END AS complexity_median,
        CASE WHEN run.status = 'complete' THEN functions.p90 END AS complexity_p90,
        CASE WHEN run.status = 'complete' THEN functions.maximum END AS complexity_max
    FROM analytics.snapshots AS snapshot
    LEFT JOIN operational.commits AS commit ON commit.id = snapshot.commit_id
    LEFT JOIN operational.analysis_runs AS run ON run.id = snapshot.analysis_run_id
    LEFT JOIN LATERAL (
        SELECT count(*) AS file_count, sum(file.loc)::bigint AS loc
        FROM operational.file_metrics AS file
        WHERE file.analysis_run_id = run.id
    ) AS files ON run.status IN ('complete', 'empty')
    LEFT JOIN LATERAL (
        SELECT
            count(*) AS function_count,
            avg(func.cyclomatic_complexity)::double precision AS mean,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY func.cyclomatic_complexity) AS median,
            percentile_cont(0.9) WITHIN GROUP (ORDER BY func.cyclomatic_complexity) AS p90,
            max(func.cyclomatic_complexity) AS maximum
        FROM operational.file_metrics AS file
        JOIN operational.function_metrics AS func ON func.file_metric_id = file.id
        WHERE file.analysis_run_id = run.id
    ) AS functions ON run.status IN ('complete', 'empty')
)
SELECT
    monthly.*,
    CASE WHEN month = lag(month) OVER timeline + INTERVAL '1 month'
        THEN loc - lag(loc) OVER timeline
    END AS loc_delta
FROM monthly
WINDOW timeline AS (PARTITION BY dataset_version_id, repository_id ORDER BY month);
