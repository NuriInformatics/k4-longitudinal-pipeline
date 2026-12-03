CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS operational;
CREATE SCHEMA IF NOT EXISTS analytics;
CREATE SCHEMA IF NOT EXISTS pipeline;

CREATE TABLE analytics.studies (
    id uuid PRIMARY KEY,
    config_hash text NOT NULL UNIQUE,
    definition jsonb NOT NULL
);
CREATE TABLE pipeline.runs (
    id uuid PRIMARY KEY,
    study_id uuid NOT NULL REFERENCES analytics.studies,
    mode text NOT NULL CHECK (mode IN ('initial','incremental')),
    status text NOT NULL CHECK (status IN ('pending','running','paused','completed','failed')),
    configuration jsonb NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz
);
CREATE TABLE pipeline.tasks (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES pipeline.runs,
    repository text NOT NULL,
    resource text NOT NULL CHECK (resource IN ('repository','issues')),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','paused','completed','failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    error text,
    UNIQUE (run_id, repository, resource)
);
CREATE TABLE raw.api_responses (
    id uuid PRIMARY KEY,
    task_id uuid NOT NULL REFERENCES pipeline.tasks,
    repository text NOT NULL,
    endpoint text NOT NULL,
    request_params jsonb NOT NULL,
    fetched_at timestamptz NOT NULL,
    http_status integer NOT NULL CHECK (http_status BETWEEN 100 AND 599),
    response_headers jsonb NOT NULL,
    response_body bytea NOT NULL,
    body_sha256 text NOT NULL,
    processing_status text NOT NULL DEFAULT 'pending'
        CHECK (processing_status IN ('pending','processed','http_error'))
);
CREATE INDEX api_responses_task ON raw.api_responses(task_id, fetched_at);
CREATE TABLE pipeline.checkpoints (
    task_id uuid PRIMARY KEY REFERENCES pipeline.tasks,
    next_url text,
    next_params jsonb NOT NULL DEFAULT '{}',
    status text NOT NULL CHECK (status IN ('pending','running','completed')),
    last_response_id uuid REFERENCES raw.api_responses
);
CREATE TABLE operational.repositories (
    id bigint PRIMARY KEY,
    full_name text NOT NULL,
    owner text NOT NULL,
    name text NOT NULL,
    main_language text,
    license_spdx text,
    default_branch text NOT NULL,
    created_at timestamptz NOT NULL,
    observed_at timestamptz NOT NULL,
    source_response_id uuid NOT NULL REFERENCES raw.api_responses
);
CREATE TABLE operational.contributors (
    id bigint PRIMARY KEY,
    login text NOT NULL,
    account_type text NOT NULL,
    observed_at timestamptz NOT NULL
);
CREATE TABLE operational.issues (
    id bigint PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES operational.repositories,
    number integer NOT NULL CHECK (number > 0),
    creator_id bigint REFERENCES operational.contributors,
    title text NOT NULL,
    current_state text NOT NULL CHECK (current_state IN ('open','closed')),
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    closed_at timestamptz,
    -- Pilot only: current observed labels, NOT historical classification.
    -- Normalized labels/events will be introduced in a later migration.
    labels jsonb NOT NULL,
    observed_at timestamptz NOT NULL,
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    UNIQUE (repository_id, number)
);
CREATE INDEX issues_created ON operational.issues(repository_id, created_at);
CREATE INDEX issues_updated ON operational.issues(repository_id, updated_at);
