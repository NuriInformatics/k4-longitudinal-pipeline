import os
import unittest
from contextlib import contextmanager
from unittest.mock import patch
from urllib.parse import urlencode

from psycopg.errors import CheckViolation

from app.database.connection import connect
from app.helpers import constants, env
from app.ingestion.loading import load_and_integrate
from app.pipeline.runs.runner import InjectedFailure, execute
from app.pipeline.runs.runs import MissingIssueBaseline, create_run, issue_since, status
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    register_fixture,
    requires_postgres,
    response,
)

REPOSITORY = "honojs/hono"
SECOND_PAGE_QUERY = "state=all&sort=created&direction=asc&per_page=1&page=2"
BASELINE_START = "2026-01-01T00:00:00.500Z"
EXPECTED_SINCE = "2025-12-31T23:55:00Z"
INCREMENTAL_START = "2026-01-01T00:10:00.750Z"
NEXT_SINCE = "2026-01-01T00:05:00Z"
METADATA = {
    "id": 42,
    "full_name": REPOSITORY,
    "owner": {"login": "honojs"},
    "name": "hono",
    "default_branch": "main",
    "created_at": "2022-01-01T00:00:00Z",
}
OPEN_ISSUE = {
    "id": 100,
    "number": 1,
    "state": "open",
    "title": "Old issue",
    "created_at": "2022-02-01T00:00:00Z",
    "updated_at": "2022-02-01T00:00:00Z",
    "labels": [],
}
CLOSED_ISSUE = OPEN_ISSUE | {
    "state": "closed",
    "updated_at": "2025-12-31T23:58:00Z",
    "closed_at": "2025-12-31T23:58:00Z",
}
PULL_REQUEST = OPEN_ISSUE | {"id": 101, "number": 2, "pull_request": {}}


@requires_postgres
class IncrementalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()
        register_fixture(METADATA["id"], REPOSITORY)
        register_fixture(43, "elysiajs/elysia")

    def test_old_issue_updates_once_and_cursor_waits_for_completed_run(self):
        with (
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get") as get,
        ):
            baseline_id = create_run(REPOSITORY, page_size=1)
            with connect() as db:
                db.execute(
                    "UPDATE pipeline.runs SET started_at = %s WHERE id = %s",
                    (BASELINE_START, baseline_id),
                )

            next_url = (
                f"{constants.GITHUB_API_URL}/repositories/{METADATA['id']}/issues"
                f"?{SECOND_PAGE_QUERY}"
            )
            get.side_effect = [
                response(METADATA),
                response([OPEN_ISSUE], next_url),
                response([PULL_REQUEST]),
            ]
            self.assertEqual(execute(baseline_id)["status"], "paused")
            with self.assertRaises(MissingIssueBaseline):
                create_run(REPOSITORY, mode="incremental")
            baseline = execute(baseline_id)
            self.assertEqual(baseline["status"], "completed")
            with connect() as db:
                opened = db.execute(
                    "SELECT current_state FROM operational.issues WHERE id = 100"
                ).fetchone()
                self.assertEqual(opened["current_state"], "open")

            run_id = create_run(REPOSITORY, page_size=1, mode="incremental")
            with connect() as db:
                db.execute(
                    "UPDATE pipeline.runs SET started_at = %s WHERE id = %s",
                    (INCREMENTAL_START, run_id),
                )
            incremental_url = next_url + "&" + urlencode({"since": EXPECTED_SINCE})
            get.reset_mock()
            get.side_effect = [
                response(METADATA),
                response([CLOSED_ISSUE], incremental_url),
                response([CLOSED_ISSUE]),
            ]
            paused = execute(run_id)
            self.assertEqual(paused["status"], "paused")
            self.assertEqual(paused["configuration"]["issues_since"], EXPECTED_SINCE)
            self.assertEqual(get.call_args.kwargs["params"]["since"], EXPECTED_SINCE)
            with connect() as db:
                self.assertEqual(
                    issue_since(db, baseline["study_id"], REPOSITORY), EXPECTED_SINCE
                )

            with self.assertRaises(InjectedFailure):
                execute(run_id, fail_after_raw=True)
            self.assertEqual(status(run_id)["status"], "failed")
            self.assertEqual(get.call_args.args[0], incremental_url)
            with connect() as db:
                self.assertEqual(
                    issue_since(db, baseline["study_id"], REPOSITORY), EXPECTED_SINCE
                )

            get.reset_mock()
            get.side_effect = AssertionError("Resume must replay stored raw")
            with _reject_final_checkpoint(), self.assertRaises(CheckViolation) as error:
                execute(run_id)
            self.assertEqual(
                error.exception.diag.constraint_name, "test_checkpoint_failure"
            )

            with connect() as db:
                page = db.execute(
                    """
                    SELECT raw.processing_status, checkpoint.next_url, issue.source_response_id,
                           raw.id AS pending_response_id
                    FROM raw.api_responses AS raw
                    JOIN pipeline.checkpoints AS checkpoint ON checkpoint.task_id = raw.task_id
                    CROSS JOIN operational.issues AS issue
                    WHERE raw.endpoint = %s AND issue.id = 100
                    """,
                    (incremental_url,),
                ).fetchone()
                self.assertEqual(page["processing_status"], "pending")
                self.assertEqual(page["next_url"], incremental_url)
                self.assertNotEqual(
                    page["source_response_id"], page["pending_response_id"]
                )

            completed = execute(run_id)
            get.assert_not_called()
            self.assertEqual(completed["status"], "completed")
            issue_task = next(
                task for task in completed["tasks"] if task["resource"] == "issues"
            )
            self.assertEqual(issue_task["attempts"], 4)

            with connect() as db:
                issues = db.execute(
                    """
                    SELECT issue.id, issue.current_state, issue.closed_at,
                           raw.processing_status, raw.endpoint
                    FROM operational.issues AS issue
                    JOIN raw.api_responses AS raw ON raw.id = issue.source_response_id
                    WHERE issue.repository_id = %s
                    """,
                    (METADATA["id"],),
                ).fetchall()
                self.assertEqual(len(issues), 1)
                self.assertEqual(issues[0]["id"], 100)
                self.assertEqual(issues[0]["current_state"], "closed")
                self.assertEqual(
                    issues[0]["closed_at"].isoformat(), "2025-12-31T23:58:00+00:00"
                )
                self.assertEqual(issues[0]["processing_status"], "processed")
                self.assertEqual(issues[0]["endpoint"], incremental_url)
                self.assertEqual(
                    issue_since(db, baseline["study_id"], REPOSITORY), NEXT_SINCE
                )

            next_run = create_run(REPOSITORY, mode="incremental")
            self.assertEqual(
                status(next_run)["configuration"]["issues_since"], NEXT_SINCE
            )

    def test_resume_after_commit_only_fetches_unprocessed_pages(self):
        repository = "elysiajs/elysia"
        metadata = METADATA | {
            "id": 43,
            "full_name": repository,
            "owner": {"login": "elysiajs"},
            "name": "elysia",
        }
        first_url = f"{constants.GITHUB_API_URL}/repos/{repository}"
        next_url = (
            f"{constants.GITHUB_API_URL}/repositories/{metadata['id']}/issues"
            f"?{SECOND_PAGE_QUERY}"
        )
        first_issue = OPEN_ISSUE | {"id": 200}
        second_issue = OPEN_ISSUE | {"id": 201, "number": 2}

        def stop_after_commit(raw, resource, following, **scope):
            load_and_integrate(raw, resource, following, **scope)
            if resource == "issues":
                raise SystemExit(1)

        with (
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get") as get,
        ):
            run_id = create_run(repository, page_size=1)
            get.side_effect = [
                response(metadata),
                response([first_issue], next_url),
                response([second_issue]),
            ]

            with patch(
                "app.pipeline.runs.runner.load_and_integrate",
                side_effect=stop_after_commit,
            ):
                for issue, following in ((first_issue, next_url), (second_issue, None)):
                    with self.assertRaises(SystemExit):
                        execute(run_id)
                    interrupted = status(run_id)
                    self.assertEqual(interrupted["status"], "running")
                    issue_task = next(
                        task
                        for task in interrupted["tasks"]
                        if task["resource"] == "issues"
                    )
                    self.assertEqual(issue_task["status"], "running")

                    with connect() as db:
                        saved = db.execute(
                            """
                            SELECT checkpoint.next_url, checkpoint.status,
                                   raw.processing_status, issue.id
                            FROM pipeline.checkpoints AS checkpoint
                            JOIN raw.api_responses AS raw
                                ON raw.id = checkpoint.last_response_id
                            JOIN operational.issues AS issue
                                ON issue.source_response_id = raw.id
                            WHERE checkpoint.task_id = %s
                            """,
                            (issue_task["id"],),
                        ).fetchone()
                    self.assertEqual(
                        saved,
                        {
                            "next_url": following,
                            "status": "running" if following else "completed",
                            "processing_status": "processed",
                            "id": issue["id"],
                        },
                    )

            self.assertEqual(
                [call.args[0] for call in get.call_args_list],
                [first_url, f"{first_url}/issues", next_url],
            )
            get.reset_mock()
            with patch("app.pipeline.runs.runner.load_and_integrate") as integrate:
                completed = execute(run_id)
            get.assert_not_called()
            integrate.assert_not_called()
            self.assertEqual(completed["status"], "completed")
            self.assertTrue(
                all(task["status"] == "completed" for task in completed["tasks"])
            )


@contextmanager
def _reject_final_checkpoint():
    with connect() as db:
        db.execute(
            """
            ALTER TABLE pipeline.checkpoints ADD CONSTRAINT test_checkpoint_failure
            CHECK (next_url IS NOT NULL) NOT VALID
            """
        )
    try:
        yield
    finally:
        with connect() as db:
            db.execute(
                "ALTER TABLE pipeline.checkpoints DROP CONSTRAINT test_checkpoint_failure"
            )
