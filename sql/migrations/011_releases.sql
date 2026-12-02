ALTER TABLE pipeline.runs DROP CONSTRAINT runs_mode_check;
ALTER TABLE pipeline.runs ADD CONSTRAINT runs_mode_check CHECK (
    mode IN ('initial', 'incremental', 'issue-events', 'reconcile-issue-events',
             'pull-requests', 'reviews', 'link-pr-issues', 'releases')
);

ALTER TABLE pipeline.tasks DROP CONSTRAINT tasks_resource_check;
ALTER TABLE pipeline.tasks ADD CONSTRAINT tasks_resource_check CHECK (
    resource IN ('repository', 'issues', 'issue_events', 'pull_requests',
                 'reviews', 'issue_timeline', 'releases')
);

ALTER TABLE raw.api_responses
    ADD COLUMN parent_response_id uuid REFERENCES raw.api_responses;

CREATE INDEX api_responses_by_parent
    ON raw.api_responses (parent_response_id, endpoint, fetched_at)
    WHERE parent_response_id IS NOT NULL;

CREATE TABLE operational.releases (
    id bigint PRIMARY KEY CHECK (id > 0),
    repository_id bigint NOT NULL REFERENCES operational.repositories,
    tag_name text NOT NULL CHECK (btrim(tag_name) <> ''),
    target_commitish text NOT NULL,
    draft boolean NOT NULL,
    prerelease boolean NOT NULL,
    published_at timestamptz,
    resolved_commit_sha text CHECK (resolved_commit_sha ~ '^[0-9a-f]{40}$'),
    tag_resolution_status text NOT NULL CHECK (
        tag_resolution_status IN ('resolved', 'unavailable', 'not_commit')
    ),
    tag_observed_at timestamptz NOT NULL,
    observed_at timestamptz NOT NULL,
    source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    tag_source_response_id uuid NOT NULL REFERENCES raw.api_responses,
    CHECK ((tag_resolution_status = 'resolved') = (resolved_commit_sha IS NOT NULL))
);

CREATE INDEX releases_by_repository ON operational.releases (repository_id, published_at, id);
