CREATE TABLE pipeline.batches (
    id uuid PRIMARY KEY,
    submitted_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    started_at timestamptz,
    finished_at timestamptz,
    workers integer NOT NULL CHECK (workers BETWEEN 1 AND 5),
    retry_seconds integer NOT NULL CHECK (retry_seconds > 0)
);

CREATE INDEX batches_pending ON pipeline.batches (submitted_at, id)
    WHERE finished_at IS NULL;

CREATE TABLE pipeline.batch_jobs (
    batch_id uuid NOT NULL REFERENCES pipeline.batches,
    position integer NOT NULL CHECK (position > 0),
    repository text NOT NULL,
    ref text,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'completed', 'failed')),
    started_at timestamptz,
    finished_at timestamptz,
    result jsonb,
    error text CHECK (char_length(error) <= 1000),
    PRIMARY KEY (batch_id, position)
);

CREATE UNIQUE INDEX batch_jobs_one_open_per_repo ON pipeline.batch_jobs (lower(repository))
    WHERE status IN ('queued', 'running');

CREATE TABLE pipeline.batch_logs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id uuid NOT NULL,
    position integer NOT NULL,
    logged_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    message text NOT NULL CHECK (char_length(message) BETWEEN 1 AND 1000),
    FOREIGN KEY (batch_id, position) REFERENCES pipeline.batch_jobs
);

CREATE INDEX batch_logs_batch_cursor ON pipeline.batch_logs (batch_id, id);
