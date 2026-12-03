import os
import unittest
from unittest.mock import patch

from app.config import load_study
from app.database import pipeline as pipeline_repo
from app.database.connection import connect
from app.helpers import constants, env
from app.ingestion.releases.releases import parse_releases
from app.ingestion.transport import github
from app.pipeline.runs.runner import execute
from app.pipeline.runs.runs import create_run, status
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    register_fixture,
    requires_postgres,
    response,
)

REPOSITORY = "owner/releases-test"
REPO_ID = 108
REPO_URL = f"{constants.GITHUB_API_URL}/repos/{REPOSITORY}"
TAG_SHA = "a" * 40
COMMIT_SHA = "b" * 40
RELEASE = {
    "id": 10801,
    "tag_name": "series/v1",
    "target_commitish": "main",
    "draft": False,
    "prerelease": True,
    "published_at": "2023-01-02T00:00:00Z",
}
METADATA = {
    "id": REPO_ID,
    "full_name": REPOSITORY,
    "owner": {"login": "owner"},
    "name": "releases-test",
    "default_branch": "main",
    "created_at": "2022-01-01T00:00:00Z",
}


class ReleaseParsingTests(unittest.TestCase):
    def test_release_metadata_preserves_unpublished_drafts(self):
        draft = RELEASE | {"draft": True, "published_at": None}
        self.assertEqual(parse_releases([draft]), [draft])
        for invalid in (
            RELEASE | {"draft": 1},
            RELEASE | {"tag_name": "../main"},
            RELEASE | {"published_at": "2023-01-02"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_releases([invalid])

    def test_tag_url_keeps_slash_and_encodes_special_characters(self):
        self.assertEqual(
            github.tag_reference_url(REPOSITORY, "series/v1#test%"),
            f"{REPO_URL}/git/ref/tags/series/v1%23test%25",
        )
        for name in ("../main", "v1?a=1", "v1//next", "v1\\next"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                github.tag_reference_url(REPOSITORY, name)


@requires_postgres
class ReleaseIngestionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()
        register_fixture(REPO_ID, REPOSITORY)

    def setUp(self):
        study = load_study().model_copy(update={"repositories": [REPOSITORY]})
        self.enterContext(
            patch("app.pipeline.runs.runs.load_study", return_value=study)
        )
        self.enterContext(patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}))
        self.get = self.enterContext(patch("requests.Session.get"))

    def test_annotated_tag_and_missing_tag_replay_with_atomic_checkpoint(self):
        next_url = f"{constants.GITHUB_API_URL}/repositories/{REPO_ID}/releases?per_page=1&page=2"
        self.get.side_effect = [
            response(METADATA),
            response([RELEASE], next_url),
            response(_ref("series/v1", "tag", TAG_SHA)),
            response({"sha": TAG_SHA, "object": {"type": "commit", "sha": COMMIT_SHA}}),
        ]
        run_id = create_run(REPOSITORY, mode="releases", page_size=1)
        paused = execute(run_id, max_pages=1)
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(
            [call.args[0] for call in self.get.call_args_list],
            [
                REPO_URL,
                f"{REPO_URL}/releases",
                f"{REPO_URL}/git/ref/tags/series/v1",
                f"{REPO_URL}/git/tags/{TAG_SHA}",
            ],
        )
        release = _stored(RELEASE["id"])
        self.assertEqual(release["resolved_commit_sha"], COMMIT_SHA)
        self.assertEqual(release["tag_resolution_status"], "resolved")
        self.assertEqual(release["lookup_parent"], release["source_response_id"])
        self.assertEqual(release["tag_http_status"], 200)
        self.assertEqual(release["tag_raw_status"], "processed")
        self.assertEqual(release["page_raw_status"], "processed")
        missing = RELEASE | {"id": 10802, "tag_name": "gone"}
        self._replay_missing(run_id, missing, next_url)

    def _replay_missing(self, run_id, missing, next_url):
        unavailable = response({"message": "Not Found"})
        unavailable.status_code = 404
        self.get.reset_mock()
        self.get.side_effect = [response([missing]), unavailable]
        with (
            patch.object(pipeline_repo, "advance_checkpoint", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            execute(run_id)
        self.assertEqual(
            [call.args[0] for call in self.get.call_args_list],
            [next_url, f"{REPO_URL}/git/ref/tags/gone"],
        )
        self.assertEqual(status(run_id)["status"], "failed")
        self.assertIsNone(_stored(missing["id"]))
        self.get.reset_mock()
        self.get.side_effect = AssertionError(
            "Resume must replay the page and tag lookup"
        )
        self.assertEqual(execute(run_id)["status"], "completed")
        self.get.assert_not_called()
        saved = _stored(missing["id"])
        self.assertIsNone(saved["resolved_commit_sha"])
        self.assertEqual(saved["target_commitish"], "main")
        self.assertEqual(saved["tag_resolution_status"], "unavailable")
        self.assertEqual(saved["tag_http_status"], 404)
        self.assertEqual(saved["tag_raw_status"], "http_error")

    def test_wrong_returned_ref_is_rejected_and_refetched_on_resume(self):
        release = RELEASE | {"id": 10803, "tag_name": "v2"}
        self.get.side_effect = [
            response(METADATA),
            response([release]),
            response(_ref("v20", "commit", COMMIT_SHA)),
        ]
        run_id = create_run(REPOSITORY, mode="releases")
        with self.assertRaisesRegex(github.GitHubError, "different tag reference"):
            execute(run_id)
        self.assertIsNone(_stored(release["id"]))
        self.get.reset_mock()
        self.get.side_effect = [response(_ref("v2", "commit", COMMIT_SHA))]
        self.assertEqual(execute(run_id)["status"], "completed")
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(self.get.call_args.args[0], f"{REPO_URL}/git/ref/tags/v2")
        self.assertEqual(_stored(release["id"])["resolved_commit_sha"], COMMIT_SHA)

    def test_tag_pointing_to_non_commit_is_not_missing(self):
        release = RELEASE | {"id": 10804, "tag_name": "tree-tag"}
        self.get.side_effect = [
            response(METADATA),
            response([release]),
            response(_ref("tree-tag", "tree", TAG_SHA)),
        ]
        run_id = create_run(REPOSITORY, mode="releases")
        self.assertEqual(execute(run_id)["status"], "completed")
        saved = _stored(release["id"])
        self.assertIsNone(saved["resolved_commit_sha"])
        self.assertEqual(saved["tag_resolution_status"], "not_commit")
        self.assertEqual(saved["tag_raw_status"], "processed")


def _ref(name, kind, sha):
    return {"ref": f"refs/tags/{name}", "object": {"type": kind, "sha": sha}}


def _stored(release_id):
    with connect() as db:
        return db.execute(
            """
            SELECT release.*, page.processing_status AS page_raw_status,
                   lookup.parent_response_id AS lookup_parent, lookup.http_status AS tag_http_status,
                   lookup.processing_status AS tag_raw_status
            FROM operational.releases AS release
            JOIN raw.api_responses AS page ON page.id = release.source_response_id
            JOIN raw.api_responses AS lookup ON lookup.id = release.tag_source_response_id
            WHERE release.id = %s
            """,
            (release_id,),
        ).fetchone()
