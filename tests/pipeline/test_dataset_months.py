import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.code_analysis import metrics
from app.config import load_study
from app.database import dataset_months
from app.database.connection import connect
from app.helpers import env
from app.pipeline.runner import execute
from app.pipeline.runs import create_run
from app.pipeline.snapshot_metrics import store_metrics
from tests.code_analysis import support as git_fixture
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    requires_postgres,
    response,
)

_REPO = "elysiajs/elysia"
_REF = "refs/heads/main"


@requires_postgres
class DatasetMonthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def test_incremental_changes_new_version_without_mutating_old_inputs(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        git_fixture.git_command(path, "init", "-b", "main")
        git_fixture.git_command(
            path, "remote", "add", "origin", f"https://github.com/{_REPO}"
        )
        (path / "README.md").write_text("No TypeScript\n")
        git_fixture.commit(path, "Root", "2023-01-01")

        study = load_study().model_copy(update={"repositories": [_REPO]})
        self.enterContext(patch("app.pipeline.runs.load_study", return_value=study))
        self.enterContext(
            patch("app.pipeline.snapshot_metrics.load_study", return_value=study)
        )
        self.enterContext(patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}))
        self.enterContext(patch.object(metrics, "_analyze", return_value=[]))

        bug = {"id": 890010, "name": "bug"}
        issue = _issue(1, "2023-01-31T23:59:59Z") | {"labels": [bug]}
        pull = _issue(2, "2023-02-01T00:00:00Z") | {"pull_request": {}, "labels": [bug]}
        initial_id = _ingest("initial", [issue, pull])
        first = store_metrics(_REPO, path, _REF, versioned=True)
        new_issue = _issue(3, "2023-02-01T00:00:00Z") | {"labels": [bug]}
        unrelated = _issue(4, "2023-02-01T00:00:00Z") | {
            "title": "Bug: title alone is not a label",
            "labels": [{"id": 890011, "name": "not bug"}],
        }
        updated = issue | {"labels": [], "updated_at": "2025-12-01T00:00:00Z"}
        next_id = _ingest("incremental", [updated, new_issue, unrelated])
        second = store_metrics(_REPO, path, _REF, versioned=True)

        self._assert_months(first, [1, 0], [1, 0], [str(initial_id)])
        self._assert_months(second, [1, 2], [0, 1], [str(initial_id), str(next_id)])
        with connect() as db:
            db.execute("SET LOCAL TIME ZONE 'Pacific/Honolulu'")
            old_rows = dataset_months.read_months(db, first["dataset_version_id"])
            self.assertEqual(old_rows, first["code_features"])
            old_source = _issue_source(db, first["dataset_version_id"], issue["id"])
            new_source = _issue_source(db, second["dataset_version_id"], issue["id"])
        self.assertNotEqual(old_source, new_source)

    def _assert_months(self, result, observed, bug_labeled, run_ids):
        manifest = result["input_manifest"]["issue_input"]
        self.assertEqual(
            [row["id"] for row in manifest["runs_with_processed_pages"]], run_ids
        )
        self.assertEqual(manifest["bug_label_rule"]["name"], "bug")
        self.assertTrue(
            all(
                row["processed_pages"] == 1
                for row in manifest["runs_with_processed_pages"]
            )
        )
        rows = result["code_features"][:2]
        self.assertEqual([row["issue_coverage"] for row in rows], ["unverified"] * 2)
        self.assertEqual([row["observed_issues_opened"] for row in rows], observed)
        self.assertEqual(
            [row["observed_bug_labeled_issues_opened"] for row in rows], bug_labeled
        )
        for row in rows:
            self.assertIsNone(row["issues_opened"])
            self.assertIsNone(row["bug_reports"])


def _ingest(mode, issues):
    metadata = {
        "id": 43,
        "full_name": _REPO,
        "owner": {"login": "elysiajs"},
        "name": "elysia",
        "default_branch": "main",
        "created_at": "2022-01-01T00:00:00Z",
    }
    with patch(
        "requests.Session.get", side_effect=[response(metadata), response(issues)]
    ):
        run = create_run(_REPO, mode=mode)
        assert execute(run)["status"] == "completed"
        return run


def _issue(number, timestamp):
    return {
        "id": 890000 + number,
        "number": 890000 + number,
        "state": "open",
        "title": "Fixture",
        "created_at": timestamp,
        "updated_at": timestamp,
        "labels": [],
    }


def _issue_source(db, version_id, issue_id):
    return db.execute(
        """
        SELECT source_response_id
        FROM analytics.dataset_issue_inputs
        WHERE dataset_version_id = %s AND issue_id = %s
        """,
        (version_id, issue_id),
    ).fetchone()["source_response_id"]
