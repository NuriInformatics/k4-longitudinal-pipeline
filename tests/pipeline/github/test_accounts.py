import os
import unittest
from unittest.mock import patch

from app.config import load_study
from app.database.connection import connect
from app.helpers import env
from app.pipeline.runs.runner import execute
from app.pipeline.runs.runs import create_run
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    register_fixture,
    requires_postgres,
    response,
)

REPOSITORY = "example/account-fixture"
METADATA = {
    "id": 90,
    "full_name": REPOSITORY,
    "owner": {"login": "example"},
    "name": "account-fixture",
    "default_branch": "main",
    "created_at": "2022-01-01T00:00:00Z",
}
ISSUE = {
    "id": 900,
    "number": 1,
    "state": "open",
    "title": "Account provenance",
    "created_at": "2023-01-01T00:00:00Z",
    "updated_at": "2023-01-01T00:00:00Z",
    "labels": [],
    "user": {"id": 901, "login": "sample-user", "type": "User"},
}


@requires_postgres
class AccountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()
        register_fixture(METADATA["id"], REPOSITORY)

    def test_issue_ingestion_records_account_provenance(self):
        unknown = ISSUE | {"id": 902, "number": 2, "user": None}
        study = load_study().model_copy(update={"repositories": [REPOSITORY]})
        with (
            patch("app.pipeline.runs.runs.load_study", return_value=study),
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get") as get,
        ):
            get.side_effect = [response(METADATA), response([ISSUE, unknown])]
            self.assertEqual(execute(create_run(REPOSITORY))["status"], "completed")

        with connect() as db:
            rows = db.execute(
                """
                SELECT issue.id, issue.opened_by_account_id, account.login,
                       account.account_type, account.source_response_id =
                           issue.source_response_id AS shares_raw
                FROM operational.issues AS issue
                LEFT JOIN operational.accounts AS account
                    ON account.id = issue.opened_by_account_id
                WHERE issue.repository_id = %s
                ORDER BY issue.number
                """,
                (METADATA["id"],),
            ).fetchall()

        self.assertEqual(
            rows,
            [
                {
                    "id": ISSUE["id"],
                    "opened_by_account_id": ISSUE["user"]["id"],
                    "login": ISSUE["user"]["login"],
                    "account_type": "User",
                    "shares_raw": True,
                },
                {
                    "id": unknown["id"],
                    "opened_by_account_id": None,
                    "login": None,
                    "account_type": None,
                    "shares_raw": None,
                },
            ],
        )
