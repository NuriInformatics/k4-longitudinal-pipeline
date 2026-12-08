import os
import sys

import psycopg
from psycopg import sql

from app.database.connection import connect, migrate
from app.helpers import constants, env

_READER_NAME = "k4_dashboard_reader"
_READER = sql.Identifier(_READER_NAME)
_GRANTS = (
    "GRANT USAGE ON SCHEMA pipeline, analytics, operational, raw TO {}",
    "GRANT SELECT ON pipeline.sources, pipeline.runs, pipeline.checkpoints TO {}",
    (
        "GRANT SELECT (id, submitted_at, started_at, finished_at, workers, retry_seconds) "
        "ON pipeline.batches TO {}"
    ),
    (
        "GRANT SELECT (batch_id, position, repository, status, started_at, finished_at, error)"
        "ON pipeline.batch_jobs TO {}"
    ),
    "GRANT SELECT (id, batch_id, position, logged_at, message) ON pipeline.batch_logs TO {}",
    "GRANT SELECT (id, run_id, resource, status, attempts, error) ON pipeline.tasks TO {}",
    "GRANT SELECT (task_id, processing_status) ON raw.api_responses TO {}",
    "GRANT SELECT (id, full_name) ON operational.repositories TO {}",
    "GRANT SELECT (id, repository_id, sha) ON operational.commits TO {}",
    "GRANT SELECT (id, commit_id, finished_at, status) ON operational.analysis_runs TO {}",
    "GRANT SELECT ON analytics.dataset_versions, analytics.studies, analytics.dataset_issue_coverage TO {}",
    "GRANT SELECT ON analytics.repository_month_features, analytics.monthly_churn_bug_pairs TO {}",
)


def provision_reader(password: str) -> None:
    with connect() as db:
        db.execute(
            "SELECT pg_advisory_xact_lock(%s)",
            (constants.DATASET_PUBLICATION_LOCK_KEY,),
        )
        exists = db.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = %s", (_READER_NAME,)
        ).fetchone()
        if not exists:
            db.execute(sql.SQL("CREATE ROLE {} LOGIN").format(_READER))
        verifier = db.pgconn.encrypt_password(
            password.encode(), _READER_NAME.encode(), b"scram-sha-256"
        )
        db.execute(
            sql.SQL(
                "ALTER ROLE {} PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
            ).format(_READER, sql.Literal(verifier.decode()))
        )
        db.execute(
            sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(
                _READER
            )
        )
        for statement in _GRANTS:
            db.execute(sql.SQL(statement).format(_READER))


def main() -> int:
    password = os.environ.get(env.DASHBOARD_DB_PASSWORD)
    if not password or password == os.environ.get(env.PGPASSWORD):
        print(
            "Set DASHBOARD_DB_PASSWORD to a separate reader password.", file=sys.stderr
        )
        return 1
    try:
        migrate()
        provision_reader(password)
    except (psycopg.Error, ValueError) as error:
        print(
            f"Dashboard database setup failed: {type(error).__name__}", file=sys.stderr
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
