CREATE TABLE operational.analysis_runs (
    id uuid PRIMARY KEY,
    commit_id bigint NOT NULL REFERENCES operational.commits,
    tool text NOT NULL,
    tool_version text NOT NULL,
    config_hash text NOT NULL CHECK (config_hash ~ '^[0-9a-f]{64}$'),
    configuration jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('complete', 'empty', 'partial')),
    total_loc bigint,
    started_at timestamptz NOT NULL,
    finished_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (
        (status = 'partial' AND total_loc IS NULL)
        OR (status = 'empty' AND total_loc IS NOT NULL AND total_loc = 0)
        OR (status = 'complete' AND total_loc IS NOT NULL AND total_loc >= 0)
    ),
    UNIQUE (id, commit_id)
);

CREATE UNIQUE INDEX analysis_runs_reusable_result
    ON operational.analysis_runs (commit_id, tool, tool_version, config_hash)
    WHERE status IN ('complete', 'empty');

CREATE TABLE operational.file_metrics (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    analysis_run_id uuid NOT NULL REFERENCES operational.analysis_runs,
    path text NOT NULL CHECK (path <> ''),
    loc bigint,
    status text NOT NULL CHECK (status IN ('complete', 'unsupported', 'parse_error', 'read_error')),
    UNIQUE (analysis_run_id, path),
    CHECK (
        (status = 'complete' AND loc IS NOT NULL AND loc >= 0)
        OR (status <> 'complete' AND loc IS NULL)
    )
);

CREATE TABLE operational.function_metrics (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file_metric_id bigint NOT NULL REFERENCES operational.file_metrics,
    function_key text NOT NULL,
    name text,
    start_line integer NOT NULL CHECK (start_line > 0),
    end_line integer NOT NULL CHECK (end_line >= start_line),
    cyclomatic_complexity integer NOT NULL CHECK (cyclomatic_complexity > 0),
    UNIQUE (file_metric_id, function_key)
);
