from app.helpers import constants


def repository_overview(db) -> list[dict]:
    return db.execute(
        """
        WITH names AS (
            SELECT full_name AS repository, active FROM pipeline.sources
            UNION ALL
            SELECT min(configuration->>'repository'), NULL::boolean
            FROM pipeline.runs AS run
            WHERE configuration->>'repository' IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM pipeline.sources AS source
                  WHERE lower(source.full_name) = lower(run.configuration->>'repository')
              )
            GROUP BY lower(configuration->>'repository')
        )
        SELECT names.*, latest.batch_id, latest.status AS batch_status,
               dataset.id AS dataset_version_id, dataset.built_at AS dataset_built_at
        FROM names
        LEFT JOIN LATERAL (
            SELECT job.batch_id, job.status
            FROM pipeline.batch_jobs AS job
            JOIN pipeline.batches AS batch ON batch.id = job.batch_id
            WHERE lower(job.repository) = lower(names.repository)
            ORDER BY batch.submitted_at DESC, batch.id DESC LIMIT 1
        ) AS latest ON true
        LEFT JOIN LATERAL (
            SELECT id, built_at FROM analytics.dataset_versions
            WHERE lower(input_manifest->>'repository') = lower(names.repository)
            ORDER BY built_at DESC, id DESC LIMIT 1
        ) AS dataset ON true
        ORDER BY lower(names.repository)
        """
    ).fetchall()


def worker_status(db, repository: str) -> dict:
    return db.execute(
        """
        WITH locks AS MATERIALIZED (
            SELECT pid, classid, objid FROM pg_catalog.pg_locks
            WHERE locktype = 'advisory' AND granted AND mode = 'ExclusiveLock'
              AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
              AND objsubid = 2 AND classid IN (%(worker_key)s, %(repo_key)s)
        ), repository_lock AS (
            SELECT pid FROM locks WHERE classid = %(repo_key)s
              AND objid = hashtext(lower(%(repository)s))::oid
        )
        SELECT count(*) AS occupied,
               min(slot.objid::int + 1) FILTER (WHERE slot.pid IN (SELECT pid FROM repository_lock)) AS repository_slot,
               EXISTS (SELECT 1 FROM repository_lock) AS repository_locked
        FROM locks AS slot
        WHERE slot.classid = %(worker_key)s AND slot.objid < %(capacity)s
        """,
        {
            "worker_key": constants.WORKER_LOCK_KEY,
            "repo_key": constants.REPOSITORY_LOCK_KEY,
            "capacity": constants.WORKER_SLOTS,
            "repository": repository,
        },
    ).fetchone()


def recent_runs(db, repository: str) -> list[dict]:
    return db.execute(
        """
        SELECT run.id, run.mode, run.status, run.started_at, run.finished_at,
               ARRAY(SELECT DISTINCT task.resource || COALESCE(' (' || safe_error.error || ')', '')
                     FROM pipeline.tasks AS task
                     CROSS JOIN LATERAL (SELECT CASE
                         WHEN task.error ~ '^(GitHubError|RetryBudgetExhausted|Timeout|ReadTimeout|ConnectTimeout|ConnectionError|HTTP [1-5][0-9]{2}|InjectedFailure)$'
                         THEN task.error END AS error) AS safe_error
                     WHERE task.run_id = run.id AND task.status = 'failed'
                     ORDER BY 1) AS failures
        FROM pipeline.runs AS run
        WHERE lower(run.configuration->>'repository') = lower(%s)
        ORDER BY run.started_at DESC, run.id DESC
        LIMIT 12
        """,
        (repository,),
    ).fetchall()


def run_task_summary(db, run_id) -> list[dict]:
    return db.execute(
        """
        WITH by_status AS (
            SELECT task.resource, task.status, count(*) AS tasks,
                   count(*) FILTER (WHERE checkpoint.status IN ('pending', 'running')) AS open_checkpoints,
                   sum(pages.processed)::bigint AS processed
            FROM pipeline.tasks AS task
            LEFT JOIN pipeline.checkpoints AS checkpoint ON checkpoint.task_id = task.id
            CROSS JOIN LATERAL (
                SELECT count(*) AS processed FROM raw.api_responses AS response
                WHERE response.task_id = task.id AND response.processing_status = 'processed'
            ) AS pages
            WHERE task.run_id = %s
            GROUP BY task.resource, task.status
        )
        SELECT resource, jsonb_object_agg(status, tasks) AS statuses,
               sum(tasks)::bigint AS total, sum(processed)::bigint AS processed,
               sum(open_checkpoints)::bigint AS open_checkpoints
        FROM by_status
        GROUP BY resource
        ORDER BY (resource <> 'repository'), resource
        """,
        (run_id,),
    ).fetchall()


def recent_snapshots(db, version_id) -> list[dict]:
    return db.execute(
        """
        SELECT feature.month, feature.commit_sha, feature.snapshot_status, feature.metrics_status
        FROM analytics.repository_month_features AS feature
        WHERE dataset_version_id = %s
        ORDER BY feature.month DESC LIMIT 12
        """,
        (version_id,),
    ).fetchall()


def recent_analysis(db, repository: str) -> list[dict]:
    return db.execute(
        """
        SELECT run.status, run.finished_at, commit.sha
        FROM operational.analysis_runs AS run
        JOIN operational.commits AS commit ON commit.id = run.commit_id
        JOIN operational.repositories AS repo ON repo.id = commit.repository_id
        WHERE lower(repo.full_name) = lower(%s)
        ORDER BY run.finished_at DESC, run.id DESC LIMIT 12
        """,
        (repository,),
    ).fetchall()
