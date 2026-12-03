import os
import unittest
from unittest.mock import patch

from app.database import pipeline as pipeline_repo
from app.database.connection import connect
from app.helpers import constants, env
from app.ingestion.transport.github import GitHubError
from app.pipeline.runs.runner import execute
from app.pipeline.runs.runs import create_run, status
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    register_fixture,
    requires_postgres,
    response,
)


@requires_postgres
class PaginationRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()
        register_fixture(44, "prisma/orm")

    def test_resume_refetches_checkpoint_after_rejected_link(self):
        repository = "prisma/orm"
        metadata = {
            "id": 44,
            "full_name": repository,
            "owner": {"login": "prisma"},
            "name": "orm",
            "default_branch": "main",
            "created_at": "2022-01-01T00:00:00Z",
        }
        first = {
            "id": 300,
            "number": 1,
            "state": "open",
            "title": "First issue",
            "created_at": "2023-01-01T00:00:00Z",
            "updated_at": "2023-01-01T00:00:00Z",
            "labels": [],
        }
        second = first | {"id": 301, "number": 2, "title": "Second issue"}
        next_url = (
            f"{constants.GITHUB_API_URL}/repositories/{metadata['id']}/issues"
            "?state=all&sort=created&direction=asc&per_page=1&page=2"
        )
        invalid = next_url.replace("state=all", "state=open").replace(
            "page=2", "page=3"
        )
        rejected = response([second], invalid)

        with (
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get") as get,
        ):
            run_id = create_run(repository, page_size=1)
            get.side_effect = [
                response(metadata),
                response([first], next_url),
                rejected,
            ]
            paused = execute(run_id)
            self.assertEqual(paused["status"], "paused")
            task_id = next(
                task["id"] for task in paused["tasks"] if task["resource"] == "issues"
            )
            with connect() as db:
                checkpoint = pipeline_repo.get_checkpoint(db, task_id)

            with self.assertRaisesRegex(GitHubError, "changed the request filters"):
                execute(run_id)
            self.assertEqual(status(run_id)["status"], "failed")
            with connect() as db:
                self.assertEqual(pipeline_repo.get_checkpoint(db, task_id), checkpoint)
                self.assertEqual(issue_ids(db, metadata["id"]), [first["id"]])
                self.assertEqual(rejected_responses(db, task_id), [rejected.content])

            get.reset_mock()
            get.side_effect = [response([second])]
            self.assertEqual(execute(run_id)["status"], "completed")
            self.assertEqual([call.args[0] for call in get.call_args_list], [next_url])
            with connect() as db:
                self.assertEqual(
                    issue_ids(db, metadata["id"]), [first["id"], second["id"]]
                )
                self.assertEqual(rejected_responses(db, task_id), [rejected.content])


def issue_ids(db, repository_id: int) -> list[int]:
    rows = db.execute(
        "SELECT id FROM operational.issues WHERE repository_id = %s ORDER BY id",
        (repository_id,),
    ).fetchall()
    return [row["id"] for row in rows]


def rejected_responses(db, task_id) -> list[bytes]:
    rows = db.execute(
        """
        SELECT response_body
        FROM raw.api_responses
        WHERE task_id = %s AND processing_status = 'rejected'
        """,
        (task_id,),
    ).fetchall()
    return [row["response_body"] for row in rows]
