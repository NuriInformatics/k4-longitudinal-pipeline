import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from app.config import load_study
from app.database import pipeline as pipeline_repo
from app.database.connection import connect
from app.helpers import constants, env
from app.ingestion.pulls.pull_requests import parse_pull_requests
from app.pipeline.cli.main import main
from app.pipeline.runs.runner import InjectedFailure, execute
from app.pipeline.runs.runs import create_run, status
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    register_fixture,
    requires_postgres,
    response,
)

REPOSITORY = "owner/pulls-test"
METADATA = {
    "id": 105,
    "full_name": REPOSITORY,
    "owner": {"login": "owner"},
    "name": "pulls-test",
    "default_branch": "main",
    "created_at": "2022-01-01T00:00:00Z",
}
OPEN = {
    "id": 1051,
    "number": 1,
    "title": "Pull request fixture",
    "state": "open",
    "user": {"id": 1053, "type": "User", "login": "opener"},
    "created_at": "2023-01-01T00:00:00Z",
    "updated_at": "2023-01-02T00:00:00Z",
    "closed_at": None,
    "merged_at": None,
    "base": {"sha": "a" * 40},
    "head": {"sha": "b" * 40},
    "merge_commit_sha": "c" * 40,
}
MERGED = OPEN | {
    "state": "closed",
    "updated_at": "2023-01-03T00:00:00Z",
    "closed_at": "2023-01-03T00:00:00Z",
    "merged_at": "2023-01-03T00:00:00Z",
    "merge_commit_sha": "d" * 40,
}


class PullRequestParsingTests(unittest.TestCase):
    def test_merely_closed_pr_does_not_store_test_merge_sha(self):
        closed = MERGED | {"merged_at": None, "user": None}
        parsed = parse_pull_requests([closed])[0]
        self.assertEqual(parsed["current_state"], "closed")
        self.assertIsNotNone(parsed["closed_at"])
        self.assertIsNone(parsed["merged_at"])
        self.assertIsNone(parsed["merge_sha"])
        self.assertIsNone(parsed["user"])

    def test_missing_merge_state_and_invalid_pr_fields_fail(self):
        missing = {key: value for key, value in OPEN.items() if key != "merged_at"}
        for item, error in (
            (missing, "lifecycle"),
            (MERGED | {"state": "open"}, "must be closed"),
            (OPEN | {"updated_at": "2023-01-02"}, "timestamp"),
            (OPEN | {"number": True}, "ID or number"),
            (OPEN | {"base": {"sha": "missing"}}, "commit SHA"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                parse_pull_requests([item])


@requires_postgres
class PullRequestIngestionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()
        register_fixture(METADATA["id"], REPOSITORY)

    def test_pr_run_replays_pending_page_and_preserves_newer_merge(self):
        study = load_study().model_copy(update={"repositories": [REPOSITORY]})
        with (
            patch("app.pipeline.runs.runs.load_study", return_value=study),
            patch("app.pipeline.cli.main.load_environment"),
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get") as get,
        ):
            run_id = self._start_run(get)
            get.side_effect = [response([MERGED])]
            with self.assertRaises(InjectedFailure):
                execute(run_id, fail_after_raw=True)
            self.assertEqual(status(run_id)["status"], "failed")
            self.assertEqual(_stored_pull()["current_state"], "open")

            get.reset_mock()
            get.side_effect = AssertionError("Resume should replay the raw PR page")
            with (
                patch.object(
                    pipeline_repo, "advance_checkpoint", side_effect=RuntimeError
                ),
                self.assertRaises(RuntimeError),
            ):
                execute(run_id)
            self.assertEqual(_stored_pull()["current_state"], "open")
            self.assertEqual(execute(run_id)["status"], "completed")
            get.assert_not_called()
            merged = _stored_pull()
            self.assertEqual(merged["current_state"], "closed")
            self.assertEqual(
                merged["merged_at"].isoformat(), "2023-01-03T00:00:00+00:00"
            )
            self.assertEqual(merged["merge_sha"], MERGED["merge_commit_sha"])
            self.assertEqual(merged["opened_by_account_id"], OPEN["user"]["id"])
            self.assertEqual(merged["processing_status"], "processed")

            get.side_effect = [response(METADATA), response([OPEN])]
            stale_run = create_run(REPOSITORY, mode="pull-requests")
            self.assertEqual(execute(stale_run)["status"], "completed")
            self.assertEqual(_stored_pull(), merged)
            with connect() as db:
                self.assertIsNone(
                    db.execute(
                        "SELECT 1 FROM operational.issues WHERE repository_id = %s",
                        (METADATA["id"],),
                    ).fetchone()
                )

    def _start_run(self, get):
        next_url = (
            f"{constants.GITHUB_API_URL}/repositories/{METADATA['id']}/pulls"
            "?state=all&sort=created&direction=asc&per_page=1&page=2"
        )
        get.side_effect = [response(METADATA), response([OPEN], next_url)]
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            result = main(
                [
                    "pull-requests",
                    "--repo",
                    REPOSITORY,
                    "--page-size",
                    "1",
                    "--max-pages",
                    "1",
                ]
            )
        self.assertEqual(result, 0, errors.getvalue())
        run = json.loads(output.getvalue())
        self.assertEqual(run["status"], "paused")
        self.assertEqual(
            get.call_args.args[0],
            f"{constants.GITHUB_API_URL}/repos/{REPOSITORY}/pulls",
        )
        self.assertEqual(
            get.call_args.kwargs["params"],
            {
                "state": "all",
                "sort": "created",
                "direction": "asc",
                "per_page": 1,
            },
        )
        task = next(
            task for task in run["tasks"] if task["resource"] == "pull_requests"
        )
        with connect() as db:
            self.assertEqual(
                pipeline_repo.get_checkpoint(db, task["id"])["next_url"], next_url
            )
        self.assertIsNone(_stored_pull()["merge_sha"])
        return run["id"]


def _stored_pull():
    with connect() as db:
        return db.execute(
            """
            SELECT pr.current_state, pr.merged_at, pr.merge_sha, pr.opened_by_account_id,
                   pr.source_response_id, raw.processing_status
            FROM operational.pull_requests AS pr
            JOIN raw.api_responses AS raw ON raw.id = pr.source_response_id
            WHERE pr.id = %s
            """,
            (OPEN["id"],),
        ).fetchone()
