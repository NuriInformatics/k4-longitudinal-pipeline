from datetime import UTC, datetime
from hashlib import sha256
from http import HTTPStatus
from uuid import UUID, uuid4

from app.database import raw as raw_repo
from app.database.connection import connect

SAFE_HEADERS = {
    "content-type",
    "link",
    "retry-after",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
    "x-github-request-id",
}


def save_response(
    task_id,
    repository: str,
    endpoint: str,
    params: dict,
    response,
    *,
    pending: bool = False,
    parent_response_id: str | UUID | None = None,
) -> str:
    response_id = str(uuid4())
    status_code = response.status_code
    processing_status = (
        "pending" if pending or status_code == HTTPStatus.OK else "http_error"
    )
    headers = {
        key.lower(): value
        for key, value in response.headers.items()
        if key.lower() in SAFE_HEADERS
    }

    with connect() as db:
        raw_repo.insert_response(
            db,
            {
                "id": response_id,
                "task_id": task_id,
                "parent_response_id": parent_response_id,
                "repository": repository,
                "endpoint": endpoint,
                "request_params": params,
                "fetched_at": datetime.now(UTC),
                "http_status": status_code,
                "response_headers": headers,
                "response_body": response.content,
                "body_sha256": sha256(response.content).hexdigest(),
                "processing_status": processing_status,
            },
        )
    return response_id
