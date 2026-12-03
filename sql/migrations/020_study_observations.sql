ALTER TABLE raw.api_responses ADD COLUMN observations_recorded boolean NOT NULL DEFAULT false;

CREATE TABLE operational.issue_observations (
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    issue_id bigint NOT NULL,
    repository_id bigint NOT NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    labels jsonb NOT NULL CHECK (jsonb_typeof(labels) = 'array'),
    PRIMARY KEY (source_response_id, issue_id),
    FOREIGN KEY (issue_id, repository_id) REFERENCES operational.issues (id, repository_id)
);

ALTER TABLE operational.issue_events ADD UNIQUE (id, issue_id);

CREATE TABLE operational.issue_event_observations (
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    event_id bigint NOT NULL,
    issue_id bigint NOT NULL,
    event_type text NOT NULL CHECK (event_type IN ('labeled', 'unlabeled', 'closed', 'reopened')),
    occurred_at timestamptz NOT NULL,
    PRIMARY KEY (source_response_id, event_id),
    FOREIGN KEY (event_id, issue_id) REFERENCES operational.issue_events (id, issue_id)
);

CREATE TABLE operational.pull_observations (
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    pull_request_id bigint NOT NULL,
    repository_id bigint NOT NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    merged_at timestamptz,
    PRIMARY KEY (source_response_id, pull_request_id),
    FOREIGN KEY (pull_request_id, repository_id) REFERENCES operational.pull_requests (id, repository_id)
);

ALTER TABLE operational.reviews ADD UNIQUE (id, pull_request_id);

CREATE TABLE operational.review_observations (
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    review_id bigint NOT NULL,
    pull_request_id bigint NOT NULL,
    state text NOT NULL CHECK (btrim(state) <> ''),
    submitted_at timestamptz,
    PRIMARY KEY (source_response_id, review_id),
    FOREIGN KEY (review_id, pull_request_id) REFERENCES operational.reviews (id, pull_request_id)
);

CREATE VIEW analytics.observation_sources AS
SELECT raw.id, raw.fetched_at, task.repository, task.resource,
       task.issue_id, task.pull_request_id, run.study_id
FROM raw.api_responses AS raw
JOIN pipeline.tasks AS task ON task.id = raw.task_id AND task.repository = raw.repository
JOIN pipeline.runs AS run ON run.id = task.run_id
WHERE raw.processing_status = 'processed' AND raw.observations_recorded;

CREATE VIEW analytics.study_issues AS
SELECT DISTINCT ON (source.study_id, source.repository, issue.repository_id, issue.issue_id)
       source.study_id, source.repository, issue.*
FROM analytics.observation_sources AS source
JOIN operational.issue_observations AS issue ON issue.source_response_id = source.id
WHERE source.resource = 'issues'
ORDER BY source.study_id, source.repository, issue.repository_id, issue.issue_id,
         issue.updated_at DESC, source.fetched_at DESC, source.id DESC;
