import os
import unittest
from unittest.mock import patch

from psycopg.errors import ForeignKeyViolation

from app.config import load_study
from app.database import pipeline as pipeline_repo
from app.database import raw as raw_repo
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

REPOSITORY = "owner/label-test"
METADATA = {
    "id": 95,
    "full_name": REPOSITORY,
    "owner": {"login": "owner"},
    "name": "label-test",
    "default_branch": "main",
    "created_at": "2022-01-01T00:00:00Z",
}
BUG_LABEL = {"id": 951, "name": "bug"}
TRIAGE_LABEL = {"id": 952, "name": "triage"}
ISSUE = {
    "id": 950,
    "number": 1,
    "state": "open",
    "title": "Normalized label test",
    "created_at": "2023-02-01T00:00:00Z",
    "updated_at": "2023-02-01T00:00:00Z",
    "labels": [BUG_LABEL, TRIAGE_LABEL],
}


@requires_postgres
class IssueLabelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()
        register_fixture(METADATA["id"], REPOSITORY)
        register_fixture(97, "owner/label-fk-test")

    def test_issue_labels_sync_rename_removal_and_reject_missing_labels(self):
        updated = ISSUE | {
            "updated_at": "2023-02-02T00:00:00Z",
            "labels": [BUG_LABEL | {"name": "kind/bug"}],
        }
        stale = ISSUE | {"labels": [TRIAGE_LABEL]}
        cleared = updated | {"updated_at": "2023-02-03T00:00:00Z", "labels": []}
        cases = (
            ("initial", ISSUE, [("bug", True), ("triage", True)]),
            ("incremental", updated, [("kind/bug", True)]),
            ("incremental", stale, [("kind/bug", True)]),
        )
        for mode, issue, expected in cases:
            with self.subTest(mode=mode, issue=issue):
                self.assertEqual(_ingest_issue(METADATA, issue, mode), "completed")
                with connect() as db:
                    self.assertEqual(_issue_label_names(db, ISSUE["id"]), expected)

        invalid = cleared.copy()
        del invalid["labels"]
        run_id = _create_issue_run(METADATA, "incremental")
        with self.assertRaisesRegex(ValueError, "Unexpected GitHub issue labels"):
            _execute_issue_run(run_id, METADATA, invalid)
        self._assert_labels_and_checkpoint_unchanged(run_id)

        self.assertEqual(_ingest_issue(METADATA, cleared, "incremental"), "completed")
        with connect() as db:
            self.assertEqual(_issue_label_names(db, ISSUE["id"]), [])

    def _assert_labels_and_checkpoint_unchanged(self, run_id):
        with connect() as db:
            task_id = next(
                task["id"]
                for task in pipeline_repo.list_tasks(db, run_id)
                if task["resource"] == "issues"
            )
            checkpoint = pipeline_repo.get_checkpoint(db, task_id)
            self.assertIsNone(checkpoint["last_response_id"])
            self.assertIsNotNone(raw_repo.find_pending_response(db, task_id))
            self.assertEqual(_issue_label_names(db, ISSUE["id"]), [("kind/bug", True)])

    def test_issue_label_cannot_link_different_repositories(self):
        metadata = METADATA | {
            "id": 97,
            "name": "label-fk-test",
            "full_name": "owner/label-fk-test",
        }
        issue = ISSUE | {"id": 970, "labels": [{"id": 971, "name": "bug"}]}
        self.assertEqual(_ingest_issue(metadata, issue, "initial"), "completed")

        with connect() as db:
            db.execute(
                """
                INSERT INTO operational.repositories (
                    id, full_name, owner, name, default_branch, created_at,
                    observed_at, source_response_id
                )
                SELECT 96, 'owner/label-foreign', 'owner', 'label-foreign', 'main',
                       created_at, observed_at, source_response_id
                FROM operational.repositories
                WHERE id = %s
                """,
                (metadata["id"],),
            )
            db.execute(
                """
                INSERT INTO operational.labels (
                    id, repository_id, current_name, observed_at, source_response_id
                )
                SELECT 961, 96, 'bug', observed_at, source_response_id
                FROM operational.labels
                WHERE id = %s
                """,
                (issue["labels"][0]["id"],),
            )
            with self.assertRaises(ForeignKeyViolation), db.transaction():
                db.execute(
                    """
                    INSERT INTO operational.issue_labels (
                        issue_id, label_id, repository_id, observed_at,
                        source_response_id
                    )
                    SELECT id, 961, repository_id, observed_at, source_response_id
                    FROM operational.issues
                    WHERE id = %s
                    """,
                    (issue["id"],),
                )


def _ingest_issue(metadata: dict, issue: dict, mode: str) -> str:
    run_id = _create_issue_run(metadata, mode)
    return _execute_issue_run(run_id, metadata, issue)["status"]


def _create_issue_run(metadata: dict, mode: str) -> str:
    repository = metadata["full_name"]
    study = load_study().model_copy(update={"repositories": [repository]})
    with patch("app.pipeline.runs.runs.load_study", return_value=study):
        return create_run(repository, mode=mode)


def _execute_issue_run(run_id: str, metadata: dict, issue: dict) -> dict:
    with (
        patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
        patch(
            "requests.Session.get", side_effect=[response(metadata), response([issue])]
        ),
    ):
        return execute(run_id)


def _issue_label_names(db, issue_id: int) -> list[tuple[str, bool]]:
    rows = db.execute(
        """
        SELECT label.current_name,
               link.source_response_id = issue.source_response_id AS shares_raw
        FROM operational.issue_labels AS link
        JOIN operational.labels AS label ON label.id = link.label_id
        JOIN operational.issues AS issue ON issue.id = link.issue_id
        WHERE link.issue_id = %s
        ORDER BY label.current_name
        """,
        (issue_id,),
    ).fetchall()
    return [(row["current_name"], row["shares_raw"]) for row in rows]
