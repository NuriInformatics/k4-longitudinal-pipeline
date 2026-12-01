ALTER TABLE pipeline.runs DROP CONSTRAINT runs_mode_check;
ALTER TABLE pipeline.runs ADD CONSTRAINT runs_mode_check
    CHECK (mode IN ('initial', 'incremental', 'issue-events'));

ALTER TABLE pipeline.tasks DROP CONSTRAINT tasks_resource_check;
ALTER TABLE pipeline.tasks ADD CONSTRAINT tasks_resource_check
    CHECK (resource IN ('repository', 'issues', 'issue_events'));

ALTER TABLE pipeline.tasks ADD COLUMN unmatched_events bigint NOT NULL DEFAULT 0
    CHECK (unmatched_events >= 0);

CREATE TABLE operational.issue_events (
    id bigint PRIMARY KEY CHECK (id > 0),
    issue_id bigint NOT NULL REFERENCES operational.issues,
    actor_account_id bigint REFERENCES operational.accounts,
    event_type text NOT NULL CHECK (event_type IN ('labeled', 'unlabeled', 'closed', 'reopened')),
    label_name_at_event text,
    occurred_at timestamptz NOT NULL,
    observed_at timestamptz NOT NULL,
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    CHECK (label_name_at_event IS NULL OR event_type IN ('labeled', 'unlabeled'))
);

CREATE INDEX issue_events_by_issue_time
    ON operational.issue_events (issue_id, occurred_at, id);
