ALTER TABLE pipeline.runs DROP CONSTRAINT runs_mode_check;
ALTER TABLE pipeline.runs ADD CONSTRAINT runs_mode_check CHECK (
    mode IN ('initial', 'incremental', 'issue-events', 'reconcile-issue-events', 'pull-requests', 'reviews')
);

ALTER TABLE pipeline.tasks
    ADD COLUMN pull_request_id bigint REFERENCES operational.pull_requests,
    ADD COLUMN observed_reviews bigint NOT NULL DEFAULT 0 CHECK (observed_reviews >= 0),
    DROP CONSTRAINT tasks_resource_check,
    ADD CONSTRAINT tasks_resource_check CHECK (
        resource IN ('repository', 'issues', 'issue_events', 'pull_requests', 'reviews')
    ),
    ADD CONSTRAINT tasks_review_scope CHECK ((resource = 'reviews') = (pull_request_id IS NOT NULL)),
    DROP CONSTRAINT tasks_scope_key,
    ADD CONSTRAINT tasks_scope_key UNIQUE NULLS NOT DISTINCT (
        run_id, repository, resource, issue_id, pull_request_id
    ),
    DROP CONSTRAINT tasks_status_check,
    ADD CONSTRAINT tasks_status_check CHECK (
        status IN ('pending', 'running', 'paused', 'completed', 'failed')
        OR (status = 'unavailable' AND (issue_id IS NOT NULL OR pull_request_id IS NOT NULL))
    );

CREATE TABLE operational.reviews (
    id bigint PRIMARY KEY CHECK (id > 0),
    pull_request_id bigint NOT NULL REFERENCES operational.pull_requests,
    reviewer_account_id bigint REFERENCES operational.accounts,
    state text NOT NULL CHECK (btrim(state) <> ''),
    submitted_at timestamptz,
    observed_at timestamptz NOT NULL,
    source_response_id uuid NOT NULL REFERENCES raw.api_responses
);

CREATE INDEX reviews_by_pull ON operational.reviews (pull_request_id, submitted_at, id);
