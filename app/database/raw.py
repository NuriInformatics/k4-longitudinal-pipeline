from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb


def insert_response(db: Connection[DictRow], record: dict) -> None:
    db.execute(
        """
        INSERT INTO raw.api_responses (
            id, task_id, repository, endpoint, request_params, fetched_at,
            http_status, response_headers, response_body, body_sha256,
            processing_status
        )
        VALUES (
            %(id)s, %(task_id)s, %(repository)s, %(endpoint)s, %(request_params)s,
            %(fetched_at)s, %(http_status)s, %(response_headers)s, %(response_body)s,
            %(body_sha256)s, %(processing_status)s
        )
        """,
        record
        | {
            "request_params": Jsonb(record["request_params"]),
            "response_headers": Jsonb(record["response_headers"]),
        },
    )


def get_response(db: Connection[DictRow], response_id: str) -> dict | None:
    return db.execute(
        "SELECT * FROM raw.api_responses WHERE id = %s",
        (response_id,),
    ).fetchone()


def find_pending_response(db: Connection[DictRow], task_id: UUID) -> dict | None:
    return db.execute(
        """
        SELECT *
        FROM raw.api_responses
        WHERE task_id = %s AND processing_status = 'pending'
        ORDER BY fetched_at
        LIMIT 1
        """,
        (task_id,),
    ).fetchone()


def set_processing_status(
    db: Connection[DictRow], response_id: UUID, status: str
) -> None:
    db.execute(
        "UPDATE raw.api_responses SET processing_status = %s WHERE id = %s",
        (status, response_id),
    )
