ALTER TABLE pipeline.runs DROP CONSTRAINT runs_mode_check;
ALTER TABLE pipeline.runs ADD CONSTRAINT runs_mode_check
    CHECK (mode IN ('initial', 'incremental', 'issue-events', 'reconcile-issue-events'));

ALTER TABLE pipeline.tasks
    ADD COLUMN issue_id bigint REFERENCES operational.issues,
    ADD COLUMN observed_events bigint NOT NULL DEFAULT 0 CHECK (observed_events >= 0),
    ADD CONSTRAINT tasks_issue_event_scope CHECK (issue_id IS NULL OR resource = 'issue_events'),
    DROP CONSTRAINT tasks_run_id_repository_resource_key,
    ADD CONSTRAINT tasks_scope_key UNIQUE NULLS NOT DISTINCT (run_id, repository, resource, issue_id),
    DROP CONSTRAINT tasks_status_check,
    ADD CONSTRAINT tasks_status_check CHECK (
        status IN ('pending', 'running', 'paused', 'completed', 'failed')
        OR (status = 'unavailable' AND issue_id IS NOT NULL)
    );
