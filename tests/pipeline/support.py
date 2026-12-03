import json
import os
import unittest
from functools import cache

from requests import Response

from app.database import sources
from app.database.connection import connect, migrate

DUMMY_TOKEN = "test-only"
requires_postgres = unittest.skipUnless(
    os.environ.get("PIPELINE_TEST_POSTGRES") == "1", "Requires dedicated PostgreSQL"
)


@cache
def prepare_test_database() -> None:
    with connect() as db:
        if (
            db.info.dbname != "pipeline_incremental_test"
            or db.execute(
                "SELECT to_regclass('pipeline.runs') AS table_name"
            ).fetchone()["table_name"]
            is not None
        ):
            raise RuntimeError("Requires an empty pipeline_incremental_test database")
    migrate()


def register_fixture(github_id: int, repository: str) -> None:
    with connect() as db:
        assert sources.activate_source(db, github_id, repository) is not None


def response(payload, next_url: str | None = None) -> Response:
    result = Response()
    result.status_code = 200
    result._content = json.dumps(payload).encode()
    if next_url:
        result.headers["Link"] = f'<{next_url}>; rel="next"'
    return result
