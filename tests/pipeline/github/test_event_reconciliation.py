import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from app.config import load_study
from app.database import raw as raw_repo
from app.database.connection import connect
from app.helpers import constants, env
from app.pipeline.cli.main import main
from app.pipeline.runs.runner import InjectedFailure, execute
from app.pipeline.runs.runs import InvalidSelection, create_run, status
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    register_fixture,
    requires_postgres,
    response,
)

REPOSITORY = "owner/reconcile-test"
ISSUE_NUMBERS = [1, 2, 3]
EVENT = {"id": 9901, "event": "closed", "created_at": "2023-01-03T00:00:00Z"}


@requires_postgres
class EventReconciliationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()
        register_fixture(99, REPOSITORY)

    def test_reconciliation_budget_resume_and_per_issue_outcomes(self):
        study = load_study().model_copy(update={"repositories": [REPOSITORY]})
        with (
            patch("app.pipeline.runs.runs.load_study", return_value=study),
            patch("app.pipeline.cli.main.load_environment"),
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get") as get,
        ):
            _seed_issue_snapshot(get)
            with self.assertRaisesRegex(InvalidSelection, "99"):
                create_run(
                    REPOSITORY, mode="reconcile-issue-events", issue_numbers=[99]
                )
            self._reconcile(get)

    def _reconcile(self, get):
        next_url = f"{constants.GITHUB_API_URL}/repositories/99/issues/1/events?per_page=1&page=2"
        get.reset_mock()
        get.side_effect = [response([EVENT], next_url)]
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()) as errors:
            code = main(
                [
                    "reconcile-issue-events",
                    "--repo",
                    REPOSITORY,
                    "--issue",
                    "1",
                    "--issue",
                    "2",
                    "--issue",
                    "3",
                    "--issue",
                    "1",
                    "--page-size",
                    "1",
                    "--max-pages",
                    "1",
                ]
            )
        self.assertEqual(code, 0, errors.getvalue())
        paused = json.loads(output.getvalue())
        run_id = paused["id"]
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(
            _coverage(paused), [(1, "paused", 1), (2, "pending", 0), (3, "pending", 0)]
        )
        self.assertEqual(get.call_args.args[0], _endpoint(1))

        get.reset_mock()
        get.side_effect = [response([EVENT]), response([])]
        resumed = execute(run_id, max_pages=2)
        self.assertEqual(resumed["status"], "paused")
        self.assertEqual(
            [call.args[0] for call in get.call_args_list], [next_url, _endpoint(2)]
        )
        self.assertEqual(
            _coverage(resumed),
            [(1, "completed", 2), (2, "completed", 0), (3, "pending", 0)],
        )

        missing = response({"message": "Gone"})
        missing.status_code = 410
        get.side_effect = [missing]
        with self.assertRaises(InjectedFailure):
            execute(run_id, fail_after_raw=True)
        failed = status(run_id)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["tasks"][2]["status"], "failed")

        get.reset_mock()
        get.side_effect = AssertionError(
            "Unavailable response must replay without HTTP"
        )
        finished = execute(run_id)
        get.assert_not_called()
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(
            _coverage(finished),
            [(1, "completed", 2), (2, "completed", 0), (3, "unavailable", 0)],
        )
        task = finished["tasks"][2]
        self.assertEqual(task["error"], "HTTP 410")
        self._assert_saved_evidence(task["id"])

    def _assert_saved_evidence(self, task_id):
        with connect() as db:
            events = db.execute(
                "SELECT id, issue_id FROM operational.issue_events WHERE issue_id IN (991, 992, 993)"
            ).fetchall()
            raws = db.execute(
                "SELECT http_status, processing_status FROM raw.api_responses WHERE task_id = %s",
                (task_id,),
            ).fetchall()
            pending = raw_repo.find_pending_response(db, task_id)
        self.assertEqual(events, [{"id": EVENT["id"], "issue_id": 991}])
        self.assertEqual(
            raws, [{"http_status": 410, "processing_status": "http_error"}]
        )
        self.assertIsNone(pending)


def _seed_issue_snapshot(get):
    metadata = {
        "id": 99,
        "full_name": REPOSITORY,
        "owner": {"login": "owner"},
        "name": "reconcile-test",
        "default_branch": "main",
        "created_at": "2022-01-01T00:00:00Z",
    }
    issues = [
        {
            "id": 990 + n,
            "number": n,
            "state": "open",
            "title": "Reconciliation fixture",
            "created_at": "2022-02-01T00:00:00Z",
            "updated_at": "2023-02-01T00:00:00Z",
            "labels": [],
        }
        for n in ISSUE_NUMBERS
    ]
    get.side_effect = [response(metadata), response(issues)]
    execute(create_run(REPOSITORY))


def _endpoint(number):
    return f"{constants.GITHUB_API_URL}/repos/{REPOSITORY}/issues/{number}/events"


def _coverage(run):
    return [
        (t["issue_number"], t["status"], t["observed_events"]) for t in run["tasks"]
    ]
