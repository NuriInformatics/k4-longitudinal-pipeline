import os
import unittest
from unittest.mock import patch

from app.config import load_study
from app.database import pipeline as pipeline_repo
from app.database.connection import connect
from app.helpers import constants, env
from app.ingestion.issues.issue_timeline import parse_link_evidence
from app.ingestion.transport.github import GitHubError, next_page
from app.pipeline.runs.runner import InjectedFailure, execute
from app.pipeline.runs.runs import InvalidSelection, create_run, status
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    register_fixture,
    requires_postgres,
    response,
)

REPOSITORY = "owner/timeline-test"
REPO_ID = 107
ISSUE_ID = 1071
PULL_ID = 1072
REPO_URL = f"{constants.GITHUB_API_URL}/repos/{REPOSITORY}"
MERGE_SHA = "b" * 40
REFERENCE = {
    "event": "cross-referenced",
    "source": {
        "type": "issue",
        "issue": {
            "id": 8721,
            "number": 2,
            "pull_request": {"url": f"{REPO_URL}/pulls/2"},
        },
    },
}
CLOSURE = {
    "event": "closed",
    "id": 10701,
    "created_at": "2023-01-04T00:00:00Z",
    "commit_id": MERGE_SHA,
    "commit_url": f"{REPO_URL}/commits/{MERGE_SHA}",
}


class TimelineTests(unittest.TestCase):
    def test_only_explicit_same_repo_pr_and_closing_commit_form_candidates(self):
        other_repo = REPO_URL.replace(REPOSITORY, "other/project")
        cases = [
            {"event": "commented", "body": "Fixes #2"},
            CLOSURE | {"event": "referenced"},
            CLOSURE | {"commit_id": None},
            CLOSURE | {"commit_url": f"{other_repo}/commits/{MERGE_SHA}"},
            _reference_to(2, other_repo),
            REFERENCE | {"source": {"type": "issue", "issue": {"number": 2}}},
            REFERENCE,
            CLOSURE,
        ]
        evidence = parse_link_evidence(cases, REPOSITORY)
        self.assertEqual(
            [(e["relation_type"], e["evidence_url"]) for e in evidence],
            [
                ("references", f"{REPO_URL}/pulls/2"),
                ("closing_commit_match", f"{REPO_URL}/issues/events/10701"),
            ],
        )
        self.assertEqual(evidence[0]["number"], 2)
        with self.assertRaisesRegex(ValueError, "commit SHA"):
            parse_link_evidence([CLOSURE | {"commit_id": "bad"}], REPOSITORY)

    def test_continuation_cannot_switch_issue_or_resource(self):
        url = f"{constants.GITHUB_API_URL}/repositories/{REPO_ID}/issues/1/timeline?per_page=10&page=2"

        def continuation(link):
            return next_page(
                f'<{link}>; rel="next"',
                REPOSITORY,
                REPO_ID,
                {"per_page": 10},
                resource="issue_timeline",
                parent_number=1,
            )

        self.assertEqual(continuation(url), url)
        for invalid in (url.replace("/1/", "/2/"), url.replace("timeline", "events")):
            with self.subTest(url=invalid), self.assertRaises(GitHubError):
                continuation(invalid)


@requires_postgres
class TimelineIngestionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()
        register_fixture(REPO_ID, REPOSITORY)

    def test_reference_and_closing_commit_have_distinct_replayable_evidence(self):
        study = load_study().model_copy(update={"repositories": [REPOSITORY]})
        with (
            patch("app.pipeline.runs.runs.load_study", return_value=study),
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get") as get,
        ):
            _seed_issue_and_pull(get)
            with self.assertRaisesRegex(InvalidSelection, "99"):
                create_run(REPOSITORY, mode="link-pr-issues", issue_numbers=[1, 99])
            run_id = create_run(
                REPOSITORY, mode="link-pr-issues", issue_numbers=[1, 1], page_size=4
            )
            next_url = f"{REPO_URL}/issues/1/timeline?per_page=4&page=2"
            early_closure = CLOSURE | {
                "id": 10702,
                "created_at": "2023-01-02T00:00:00Z",
            }
            get.side_effect = [
                response([REFERENCE, _reference_to(99), early_closure], next_url)
            ]
            paused = execute(run_id, max_pages=1)
            self.assertEqual(_progress(paused), ("paused", 1, 2))
            self.assertEqual(get.call_args.args[0], f"{REPO_URL}/issues/1/timeline")
            ambiguous = CLOSURE | {
                "id": 10703,
                "created_at": "2023-01-06T00:00:00Z",
            }
            get.side_effect = [response([REFERENCE, CLOSURE, ambiguous])]
            with self.assertRaises(InjectedFailure):
                execute(run_id, fail_after_raw=True)
            self.assertEqual(get.call_args.args[0], next_url)
            self._replay(get, run_id)
            self._assert_evidence()

    def _replay(self, get, run_id):
        get.reset_mock()
        get.side_effect = AssertionError("Resume should replay the raw timeline page")
        with (
            patch.object(pipeline_repo, "advance_checkpoint", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            execute(run_id)
        self.assertEqual([row["relation_type"] for row in _links()], ["references"])
        self.assertEqual(_progress(status(run_id)), ("failed", 1, 2))
        self.assertEqual(_progress(execute(run_id)), ("completed", 3, 3))
        get.assert_not_called()

    def _assert_evidence(self):
        links = _links()
        self.assertEqual(
            [(r["relation_type"], r["issue_id"], r["pull_request_id"]) for r in links],
            [
                ("closing_commit_match", ISSUE_ID, PULL_ID),
                ("references", ISSUE_ID, PULL_ID),
            ],
        )
        for row in links:
            self.assertEqual(row["processing_status"], "processed")
            self.assertEqual(row["pull_endpoint"], f"{REPO_URL}/pulls")
        self.assertEqual(
            links[0]["endpoint"], f"{REPO_URL}/issues/1/timeline?per_page=4&page=2"
        )
        self.assertEqual(links[1]["endpoint"], f"{REPO_URL}/issues/1/timeline")


def _reference_to(number, repo_url=REPO_URL):
    return {
        "event": "cross-referenced",
        "source": {
            "type": "issue",
            "issue": {
                "number": number,
                "pull_request": {"url": f"{repo_url}/pulls/{number}"},
            },
        },
    }


def _seed_issue_and_pull(get):
    metadata = {
        "id": REPO_ID,
        "full_name": REPOSITORY,
        "owner": {"login": "owner"},
        "name": "timeline-test",
        "default_branch": "main",
        "created_at": "2022-01-01T00:00:00Z",
    }
    issue = {
        "id": ISSUE_ID,
        "number": 1,
        "state": "open",
        "title": "Issue fixture",
        "created_at": "2023-01-01T00:00:00Z",
        "updated_at": "2023-01-01T00:00:00Z",
        "labels": [],
    }
    pull = {
        "id": PULL_ID,
        "number": 2,
        "state": "closed",
        "title": "PR fixture",
        "created_at": "2023-01-01T00:00:00Z",
        "updated_at": "2023-01-03T00:00:00Z",
        "closed_at": "2023-01-03T00:00:00Z",
        "merged_at": "2023-01-03T00:00:00Z",
        "base": {"sha": "a" * 40},
        "head": {"sha": "c" * 40},
        "merge_commit_sha": MERGE_SHA,
    }
    get.side_effect = [response(metadata), response([issue])]
    execute(create_run(REPOSITORY))
    same_sha_later = pull | {
        "id": 1073,
        "number": 3,
        "updated_at": "2023-01-05T00:00:00Z",
        "closed_at": "2023-01-05T00:00:00Z",
        "merged_at": "2023-01-05T00:00:00Z",
    }
    get.side_effect = [response(metadata), response([pull, same_sha_later])]
    execute(create_run(REPOSITORY, mode="pull-requests"))


def _progress(run):
    (task,) = run["tasks"]
    return run["status"], task["matched_link_events"], task["unmatched_link_events"]


def _links():
    with connect() as db:
        return db.execute(
            """
            SELECT link.*, timeline.processing_status, timeline.endpoint, pull.endpoint AS pull_endpoint
            FROM operational.pull_request_issue_links AS link
            JOIN raw.api_responses AS timeline ON timeline.id = link.source_response_id
            JOIN raw.api_responses AS pull ON pull.id = link.pull_source_response_id
            WHERE link.issue_id = %s
            ORDER BY link.relation_type
            """,
            (ISSUE_ID,),
        ).fetchall()
