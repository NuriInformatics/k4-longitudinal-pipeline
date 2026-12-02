ALTER TABLE analytics.dataset_versions
    ADD COLUMN git_scan_id uuid REFERENCES operational.git_history_scans;

CREATE TABLE analytics.dataset_issue_audits (
    dataset_version_id uuid NOT NULL,
    repository_id bigint NOT NULL,
    month date NOT NULL,
    evidence text NOT NULL CHECK (btrim(evidence) <> ''),
    classifications jsonb NOT NULL CHECK (jsonb_typeof(classifications) = 'object'),
    PRIMARY KEY (dataset_version_id, repository_id, month),
    FOREIGN KEY (dataset_version_id, repository_id, month) REFERENCES analytics.snapshots
);

CREATE TABLE analytics.dataset_issue_closes (
    dataset_version_id uuid NOT NULL,
    repository_id bigint NOT NULL,
    month date NOT NULL,
    issue_id bigint NOT NULL,
    event_id bigint NOT NULL REFERENCES operational.issue_events,
    issue_response_id uuid NOT NULL REFERENCES raw.api_responses,
    event_response_id uuid NOT NULL REFERENCES raw.api_responses,
    elapsed_seconds double precision NOT NULL CHECK (elapsed_seconds >= 0),
    PRIMARY KEY (dataset_version_id, repository_id, month, issue_id),
    FOREIGN KEY (dataset_version_id, repository_id, month) REFERENCES analytics.snapshots,
    FOREIGN KEY (issue_id, repository_id) REFERENCES operational.issues (id, repository_id)
);

ALTER TABLE operational.pull_requests ADD UNIQUE (id, repository_id);

CREATE TABLE analytics.dataset_pull_inputs (
    dataset_version_id uuid NOT NULL REFERENCES analytics.dataset_versions,
    repository_id bigint NOT NULL,
    pull_request_id bigint NOT NULL,
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    created_at timestamptz NOT NULL,
    merged_at timestamptz,
    first_review_at timestamptz,
    review_response_id uuid REFERENCES raw.api_responses,
    PRIMARY KEY (dataset_version_id, repository_id, pull_request_id),
    FOREIGN KEY (pull_request_id, repository_id) REFERENCES operational.pull_requests (id, repository_id),
    CHECK ((first_review_at IS NULL) = (review_response_id IS NULL))
);

CREATE INDEX dataset_pull_inputs_created
    ON analytics.dataset_pull_inputs (dataset_version_id, repository_id, created_at);
CREATE INDEX dataset_pull_inputs_merged
    ON analytics.dataset_pull_inputs (dataset_version_id, repository_id, merged_at);
