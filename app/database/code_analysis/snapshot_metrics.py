from datetime import datetime
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb


def find_result(
    db: Connection[DictRow], commit_id: int, configuration: dict, config_hash: str
) -> dict | None:
    return db.execute(
        """
        SELECT id, status, total_loc
        FROM operational.analysis_runs
        WHERE commit_id = %s AND tool = %s AND tool_version = %s AND config_hash = %s
          AND status IN ('complete', 'empty')
        """,
        (commit_id, configuration["tool"], configuration["tool_version"], config_hash),
    ).fetchone()


def insert_result(
    db: Connection[DictRow],
    commit_id: int,
    configuration: dict,
    config_hash: str,
    started_at: datetime,
    result: dict,
) -> dict:
    row = db.execute(
        """
        INSERT INTO operational.analysis_runs (
            id, commit_id, tool, tool_version, config_hash, configuration,
            status, total_loc, started_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id, status, total_loc
        """,
        (
            uuid4(),
            commit_id,
            configuration["tool"],
            configuration["tool_version"],
            config_hash,
            Jsonb(configuration),
            result["status"],
            result["total_loc"],
            started_at,
        ),
    ).fetchone()
    for file in result["files"]:
        _insert_file(db, row["id"], file)
    return row


def _insert_file(db: Connection[DictRow], run_id: UUID, file: dict) -> None:
    file_id = db.execute(
        """
        INSERT INTO operational.file_metrics (analysis_run_id, path, loc, status)
        VALUES (%s, %s, %s, %s)
        RETURNING id
        """,
        (run_id, file["path"], file["loc"], file["status"]),
    ).fetchone()["id"]
    if not file["functions"]:
        return
    with db.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO operational.function_metrics (
                file_metric_id, function_key, name, start_line, end_line, cyclomatic_complexity
            )
            VALUES (
                %(file_metric_id)s, %(function_key)s, %(name)s,
                %(start_line)s, %(end_line)s, %(cyclomatic_complexity)s
            )
            """,
            (function | {"file_metric_id": file_id} for function in file["functions"]),
        )
