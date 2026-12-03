ALTER TABLE pipeline.runs DROP CONSTRAINT runs_mode_check;
ALTER TABLE pipeline.runs ADD CONSTRAINT runs_mode_check
    CHECK (mode IN ('initial', 'incremental', 'issue-events', 'reconcile-issue-events', 'pull-requests'));

ALTER TABLE pipeline.tasks DROP CONSTRAINT tasks_resource_check;
ALTER TABLE pipeline.tasks ADD CONSTRAINT tasks_resource_check
    CHECK (resource IN ('repository', 'issues', 'issue_events', 'pull_requests'));

CREATE TABLE operational.pull_requests (
    id bigint PRIMARY KEY CHECK (id > 0),
    repository_id bigint NOT NULL REFERENCES operational.repositories,
    number integer NOT NULL CHECK (number > 0),
    opened_by_account_id bigint REFERENCES operational.accounts,
    title text NOT NULL,
    current_state text NOT NULL CHECK (current_state IN ('open', 'closed')),
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    closed_at timestamptz,
    merged_at timestamptz,
    base_sha text NOT NULL,
    head_sha text NOT NULL,
    merge_sha text,
    observed_at timestamptz NOT NULL,
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    UNIQUE (repository_id, number),
    CHECK (merged_at IS NULL OR current_state = 'closed'),
    CHECK (merge_sha IS NULL OR merged_at IS NOT NULL)
);

CREATE INDEX pull_requests_merged
    ON operational.pull_requests (repository_id, merged_at)
    WHERE merged_at IS NOT NULL;
