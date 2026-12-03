import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from app.config import load_study
from app.database import pipeline as pipeline_repo
from app.database import raw as raw_repo
from app.database.connection import connect
from app.helpers import constants, env
from app.ingestion.transport.github import GitHubError
from app.pipeline.cli.main import main
from app.pipeline.runs.runner import execute
from app.pipeline.runs.runs import MissingIssueBaseline, create_run, status
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    register_fixture,
    requires_postgres,
    response,
)

REPOSITORY = "owner/events-test"
METADATA = {
    "id": 98,
    "full_name": REPOSITORY,
    "owner": {"login": "owner"},
    "name": "events-test",
    "default_branch": "main",
    "created_at": "2022-01-01T00:00:00Z",
}
ISSUE = {
    "id": 980,
    "number": 1,
    "state": "open",
    "title": "Event history test",
    "created_at": "2022-02-01T00:00:00Z",
    "updated_at": "2023-03-01T00:00:00Z",
    "labels": [{"id": 981, "name": "current"}],
}
EVENT = {
    "id": 9801,
    "event": "labeled",
    "issue": {"id": ISSUE["id"]},
    "actor": {"id": 982, "login": "maintainer", "type": "User"},
    "label": {"name": "old bug"},
    "created_at": "2022-12-31T23:59:59Z",
}


@requires_postgres
class IssueEventTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()
        register_fixture(METADATA["id"], REPOSITORY)

    def test_paginated_event_backfill_resumes_without_changing_issue_snapshot(self):
        study = load_study().model_copy(update={"repositories": [REPOSITORY]})
        with (
            patch("app.pipeline.runs.runs.load_study", return_value=study),
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get") as get,
        ):
            with self.assertRaises(MissingIssueBaseline):
                create_run(REPOSITORY, mode="issue-events")
            get.assert_not_called()

            get.side_effect = [response(METADATA), response([ISSUE])]
            self.assertEqual(execute(create_run(REPOSITORY))["status"], "completed")
            cursor = create_run(REPOSITORY, mode="incremental")
            since = status(cursor)["configuration"]["issues_since"]
            self._scan_and_resume(get)
            self._assert_integrated_history()

            get.side_effect = [response([EVENT | {"label": {"name": "renamed"}}])]
            rerun = create_run(REPOSITORY, mode="issue-events")
            self.assertEqual(execute(rerun)["status"], "completed")
            self._assert_integrated_history()
            cursor = create_run(REPOSITORY, mode="incremental")
            self.assertEqual(status(cursor)["configuration"]["issues_since"], since)

    def _scan_and_resume(self, get):
        first_url = f"{constants.GITHUB_API_URL}/repos/{REPOSITORY}/issues/events"
        next_url = (
            f"{constants.GITHUB_API_URL}/repositories/{METADATA['id']}/issues/events"
            "?per_page=10&page=2"
        )
        rejected_url = next_url.replace("/issues/events", "/issues")
        get.reset_mock(side_effect=True)
        first_page = [EVENT, EVENT | {"id": 9802, "issue": {"id": 99999}}]
        get.side_effect = [response(first_page, next_url), response([], rejected_url)]
        paused = self._run_cli(
            "issue-events",
            "--repo",
            REPOSITORY,
            "--page-size",
            "10",
            "--max-pages",
            "1",
        )
        run_id = paused["id"]
        self.assertEqual(paused["status"], "paused")
        task = paused["tasks"][0]
        self.assertEqual(task["resource"], "issue_events")
        self.assertEqual(task["unmatched_events"], 1)
        self.assertEqual(get.call_args.args[0], first_url)
        self.assertEqual(get.call_args.kwargs["params"], {"per_page": 10})
        with connect() as db:
            checkpoint = pipeline_repo.get_checkpoint(db, task["id"])
        self.assertEqual(checkpoint["next_url"], next_url)

        with self.assertRaises(GitHubError):
            execute(run_id)
        self.assertEqual(get.call_args.args[0], next_url)
        self.assertEqual(get.call_args.kwargs["params"], {})
        self._assert_checkpoint_unchanged(task, checkpoint)

        get.side_effect = [response(_last_page())]
        with (
            patch.object(pipeline_repo, "advance_checkpoint", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            execute(run_id)
        self._assert_checkpoint_unchanged(task, checkpoint)
        self.assertEqual(get.call_args.args[0], next_url)
        self.assertEqual(status(run_id)["tasks"][0]["unmatched_events"], 1)
        with connect() as db:
            self.assertIsNotNone(raw_repo.find_pending_response(db, task["id"]))
            self.assertIsNone(
                db.execute(
                    "SELECT id FROM operational.issue_events WHERE id = 9803"
                ).fetchone()
            )

        get.reset_mock()
        get.side_effect = AssertionError("Resume must replay the pending event page")
        complete = self._run_cli("resume", "--run-id", run_id)
        self.assertEqual(complete["status"], "completed")
        self.assertEqual(complete["tasks"][0]["unmatched_events"], 2)
        get.assert_not_called()

    def _run_cli(self, *args: str) -> dict:
        output = io.StringIO()
        errors = io.StringIO()
        with (
            patch("app.pipeline.cli.main.load_environment"),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            exit_code = main(list(args))
        self.assertEqual(exit_code, 0, errors.getvalue())
        return json.loads(output.getvalue())

    def _assert_checkpoint_unchanged(self, task, checkpoint):
        with connect() as db:
            self.assertEqual(pipeline_repo.get_checkpoint(db, task["id"]), checkpoint)

    def _assert_integrated_history(self):
        with connect() as db:
            events = db.execute(
                """
                SELECT event.id, event.event_type, event.label_name_at_event,
                       event.actor_account_id, raw.processing_status
                FROM operational.issue_events AS event
                JOIN raw.api_responses AS raw ON raw.id = event.source_response_id
                WHERE event.issue_id = %s
                ORDER BY event.id
                """,
                (ISSUE["id"],),
            ).fetchall()
            snapshot = db.execute(
                """
                SELECT issue.current_state, label.current_name
                FROM operational.issues AS issue
                JOIN operational.issue_labels AS link ON link.issue_id = issue.id
                JOIN operational.labels AS label ON label.id = link.label_id
                WHERE issue.id = %s
                """,
                (ISSUE["id"],),
            ).fetchall()
        self.assertEqual(
            [tuple(row.values()) for row in events],
            [
                (9801, "labeled", "old bug", 982, "processed"),
                (9803, "unlabeled", None, None, "processed"),
                (9804, "closed", None, 982, "processed"),
                (9805, "reopened", None, 982, "processed"),
            ],
        )
        self.assertEqual(
            snapshot, [{"current_state": "open", "current_name": "current"}]
        )


def _last_page():
    return [
        EVENT | {"id": 9803, "event": "unlabeled", "actor": None, "label": None},
        EVENT | {"id": 9804, "event": "closed"},
        EVENT | {"id": 9805, "event": "reopened"},
        EVENT
        | {"id": 9806, "event": "closed", "issue": {"id": 990, "pull_request": {}}},
        EVENT | {"id": 9807, "issue": None},
        EVENT | {"id": 9808, "event": "assigned"},
    ]
