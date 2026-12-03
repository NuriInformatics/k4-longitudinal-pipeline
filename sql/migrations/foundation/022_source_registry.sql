CREATE TABLE pipeline.sources (
    github_id bigint PRIMARY KEY CHECK (github_id > 0),
    full_name text NOT NULL,
    active boolean NOT NULL DEFAULT true
);

CREATE UNIQUE INDEX sources_full_name_ci ON pipeline.sources (lower(full_name));

CREATE INDEX runs_repository_started ON pipeline.runs (
    lower(configuration->>'repository'), started_at DESC, id DESC
);
