import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from app.config import load_study
from app.database import dashboard as dashboard_repo
from app.database import pipeline as pipeline_repo
from app.database.connection import connect
from app.helpers import constants, env
from app.ingestion.pulls.reviews import parse_reviews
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

REPOSITORY = "owner/reviews-test"
REPOSITORY_ID = 106
REVIEW = {
    "id": 10601,
    "user": {"id": 10602, "type": "Bot", "login": "reviewer"},
    "state": "APPROVED",
    "submitted_at": "2023-01-02T00:00:00Z",
}


class ReviewParsingTests(unittest.TestCase):
    def test_nullable_review_metadata_and_invalid_records(self):
        pending = {"id": 10603, "state": "PENDING", "user": None}
        self.assertEqual(parse_reviews([pending]), [pending | {"submitted_at": None}])
        for item, error in (
            (REVIEW | {"id": True}, "ID"),
            (REVIEW | {"state": " "}, "state"),
            (REVIEW | {"user": {"id": 1}}, "account"),
            (REVIEW | {"submitted_at": "2023-01-02"}, "timestamp"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                parse_reviews([item])


@requires_postgres
class ReviewIngestionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()
        register_fixture(REPOSITORY_ID, REPOSITORY)

    def setUp(self):
        study = load_study().model_copy(update={"repositories": [REPOSITORY]})
        self.enterContext(
            patch("app.pipeline.runs.runs.load_study", return_value=study)
        )
        self.enterContext(patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}))
        self.get = self.enterContext(patch("requests.Session.get"))
        _seed_pull_requests(self.get)

    def test_selected_review_pages_and_outcomes(self):
        with self.assertRaisesRegex(InvalidSelection, "99"):
            _review_run(1, 99)
        with self.assertRaises(InvalidSelection):
            _review_run(0)

        next_url = (
            f"{constants.GITHUB_API_URL}/repositories/{REPOSITORY_ID}"
            "/pulls/1/reviews?per_page=1&page=2"
        )
        self.get.reset_mock()
        self.get.side_effect = [response([REVIEW], next_url)]
        paused = self._run_cli()
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["configuration"]["coverage"], "selected_pull_requests")
        self.assertEqual(
            _coverage(paused), [(1, "paused", 1), (2, "pending", 0), (3, "pending", 0)]
        )
        self.assertEqual(self.get.call_args.args[0], _endpoint(1))
        self.assertEqual(self.get.call_args.kwargs["params"], {"per_page": 1})
        with connect() as db:
            summary = dashboard_repo.run_task_summary(db, paused["id"])
        self.assertEqual(
            summary,
            [
                {
                    "resource": "reviews",
                    "statuses": {"paused": 1, "pending": 2},
                    "total": 3,
                    "processed": 1,
                    "open_checkpoints": 3,
                }
            ],
        )

        self.get.reset_mock()
        self.get.side_effect = [response([REVIEW]), response([])]
        resumed = execute(paused["id"], max_pages=2)
        self.assertEqual(resumed["status"], "paused")
        self.assertEqual(
            [call.args[0] for call in self.get.call_args_list], [next_url, _endpoint(2)]
        )
        self.assertEqual(
            _coverage(resumed),
            [(1, "completed", 2), (2, "completed", 0), (3, "pending", 0)],
        )
        missing = response({"message": "Not Found"})
        missing.status_code = 404
        self.get.side_effect = [missing]
        with self.assertRaises(InjectedFailure):
            execute(paused["id"], fail_after_raw=True)
        self.get.reset_mock()
        self.get.side_effect = AssertionError("Unavailable response must replay")
        finished = execute(paused["id"])
        self.get.assert_not_called()
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(
            _coverage(finished),
            [(1, "completed", 2), (2, "completed", 0), (3, "unavailable", 0)],
        )
        self.assertEqual(finished["tasks"][2]["error"], "HTTP 404")
        with connect() as db:
            summary = dashboard_repo.run_task_summary(db, finished["id"])
        self.assertEqual(
            summary,
            [
                {
                    "resource": "reviews",
                    "statuses": {"completed": 2, "unavailable": 1},
                    "total": 3,
                    "processed": 3,
                    "open_checkpoints": 0,
                }
            ],
        )
        self.assertEqual(_stored_review(REVIEW["id"])["pull_request_id"], 1061)
        with connect() as db:
            self.assertIsNone(
                pipeline_repo.latest_completed_issue_run_start(
                    db, finished["study_id"], REPOSITORY
                )
            )

    def test_review_transaction_and_observation_order(self):
        original = REVIEW | {"id": 10604}
        self.get.side_effect = [response([original])]
        old_run = _review_run(1)
        with self.assertRaises(InjectedFailure):
            execute(old_run, fail_after_raw=True)

        dismissed = original | {"state": "DISMISSED"}
        updated_run = _review_run(1)
        self.get.side_effect = [response([dismissed])]
        with (
            patch.object(pipeline_repo, "advance_checkpoint", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            execute(updated_run)
        self.assertIsNone(_stored_review(original["id"]))
        self.assertEqual(_coverage(status(updated_run)), [(1, "failed", 0)])

        self.get.reset_mock()
        self.get.side_effect = AssertionError("Resume must replay saved review pages")
        self.assertEqual(_coverage(execute(updated_run)), [(1, "completed", 1)])
        saved = _stored_review(original["id"])
        self.assertEqual(saved["state"], "DISMISSED")
        self.assertEqual(saved["reviewer_account_id"], REVIEW["user"]["id"])
        self.assertEqual(saved["submitted_at"].isoformat(), "2023-01-02T00:00:00+00:00")
        self.assertEqual(saved["processing_status"], "processed")
        self.assertEqual(execute(old_run)["status"], "completed")
        self.assertEqual(_stored_review(original["id"]), saved)
        self.get.assert_not_called()

        self.get.side_effect = [response([dismissed])]
        wrong_pull = _review_run(2)
        with self.assertRaisesRegex(ValueError, "different pull request"):
            execute(wrong_pull)
        self.assertEqual(_stored_review(original["id"]), saved)
        self.assertEqual(_coverage(status(wrong_pull)), [(2, "failed", 0)])

    def _run_cli(self):
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch("app.pipeline.cli.main.load_environment"),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            code = main(
                [
                    "reviews",
                    "--repo",
                    REPOSITORY,
                    "--page-size",
                    "1",
                    "--pull",
                    "3",
                    "--pull",
                    "1",
                    "--pull",
                    "2",
                    "--pull",
                    "1",
                    "--max-pages",
                    "1",
                ]
            )
        self.assertEqual(code, 0, errors.getvalue())
        return json.loads(output.getvalue())


def _seed_pull_requests(get):
    metadata = {
        "id": REPOSITORY_ID,
        "full_name": REPOSITORY,
        "owner": {"login": "owner"},
        "name": "reviews-test",
        "default_branch": "main",
        "created_at": "2022-01-01T00:00:00Z",
    }
    pulls = [
        {
            "id": 1060 + number,
            "number": number,
            "title": "Review fixture",
            "state": "open",
            "created_at": "2023-01-01T00:00:00Z",
            "updated_at": "2023-01-02T00:00:00Z",
            "closed_at": None,
            "merged_at": None,
            "base": {"sha": "a" * 40},
            "head": {"sha": "b" * 40},
        }
        for number in (1, 2, 3)
    ]
    get.side_effect = [response(metadata), response(pulls)]
    execute(create_run(REPOSITORY, mode="pull-requests"))


def _review_run(*numbers):
    return create_run(
        REPOSITORY, page_size=1, mode="reviews", pull_numbers=list(numbers)
    )


def _stored_review(review_id):
    with connect() as db:
        return db.execute(
            """
            SELECT review.*, raw.processing_status
            FROM operational.reviews AS review
            JOIN raw.api_responses AS raw ON raw.id = review.source_response_id
            WHERE review.id = %s
            """,
            (review_id,),
        ).fetchone()


def _endpoint(number):
    return f"{constants.GITHUB_API_URL}/repos/{REPOSITORY}/pulls/{number}/reviews"


def _coverage(run):
    return [
        (t["pull_request_number"], t["status"], t["observed_reviews"])
        for t in run["tasks"]
    ]
