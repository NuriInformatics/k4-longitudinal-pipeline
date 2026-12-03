ALTER TABLE pipeline.runs DROP CONSTRAINT runs_mode_check;
ALTER TABLE pipeline.runs ADD CONSTRAINT runs_mode_check CHECK (
    mode IN ('initial', 'incremental', 'issue-events', 'reconcile-issue-events',
             'pull-requests', 'reviews', 'link-pr-issues')
);

ALTER TABLE pipeline.tasks
    DROP CONSTRAINT tasks_resource_check,
    ADD CONSTRAINT tasks_resource_check CHECK (
        resource IN ('repository', 'issues', 'issue_events', 'pull_requests', 'reviews', 'issue_timeline')
    ),
    DROP CONSTRAINT tasks_issue_event_scope,
    ADD CONSTRAINT tasks_issue_scope CHECK (
        (issue_id IS NULL OR resource IN ('issue_events', 'issue_timeline'))
        AND (resource <> 'issue_timeline' OR issue_id IS NOT NULL)
    ),
    ADD COLUMN matched_link_events bigint NOT NULL DEFAULT 0 CHECK (matched_link_events >= 0),
    ADD COLUMN unmatched_link_events bigint NOT NULL DEFAULT 0 CHECK (unmatched_link_events >= 0);

ALTER TABLE operational.pull_requests
    ADD CONSTRAINT pull_requests_id_repository_unique UNIQUE (id, repository_id);

CREATE TABLE operational.pull_request_issue_links (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    repository_id bigint NOT NULL,
    pull_request_id bigint NOT NULL,
    issue_id bigint NOT NULL,
    relation_type text NOT NULL CHECK (relation_type IN ('references', 'closing_commit_match')),
    evidence_url text NOT NULL CHECK (btrim(evidence_url) <> ''),
    observed_at timestamptz NOT NULL,
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    pull_source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    FOREIGN KEY (pull_request_id, repository_id) REFERENCES operational.pull_requests (id, repository_id),
    FOREIGN KEY (issue_id, repository_id) REFERENCES operational.issues (id, repository_id),
    UNIQUE (pull_request_id, issue_id, relation_type, evidence_url)
);

CREATE INDEX pull_request_issue_links_by_issue
    ON operational.pull_request_issue_links (issue_id, relation_type);

CREATE INDEX pull_requests_by_merge_sha
    ON operational.pull_requests (repository_id, lower(merge_sha)) WHERE merge_sha IS NOT NULL;
