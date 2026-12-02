import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.code_analysis import metrics
from app.config import load_study
from app.database import snapshot_metrics as metrics_repo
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

REPOSITORY = "owner/snapshot-metrics-test"
REF = "refs/heads/main"


@requires_postgres
class SnapshotMetricsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        git_fixture.git_command(self.path, "init", "-b", "main")
        git_fixture.git_command(
            self.path, "remote", "add", "origin", f"https://github.com/{REPOSITORY}"
        )
        (self.path / "code.ts").write_text("function value() { return 1; }\n")
        git_fixture.commit(self.path, "Before study", "2022-12-31")
        (self.path / "broken.ts").write_text("const broken = ;\n")
        git_fixture.commit(self.path, "Broken", "2023-02-01")

        study = load_study().model_copy(update={"repositories": [REPOSITORY]})
        self.enterContext(patch.object(metrics, "load_study", return_value=study))
        metadata = {
            "id": 12345672,
            "full_name": REPOSITORY,
            "owner": {"login": "owner"},
            "name": "snapshot-metrics-test",
            "default_branch": "main",
            "created_at": "2022-01-01T00:00:00Z",
        }
        with (
            patch("app.pipeline.runs.load_study", return_value=study),
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch(
                "requests.Session.get", side_effect=[response(metadata), response([])]
            ),
        ):
            execute(create_run(REPOSITORY))

    def test_stores_metrics_atomically_reuses_complete_and_retries_partial(self):
        self._check_rollback()
        with patch.object(metrics, "_analyze", side_effect=_fixture_analyze) as analyze:
            first = self._store()
            self.assertEqual(analyze.call_count, 2)
            second = self._store()
            self.assertEqual(analyze.call_count, 3)

        jan, feb = [row["commit_sha"] for row in first["snapshots"][:2]]
        old = first["snapshot_metrics"]
        new = second["snapshot_metrics"]
        self.assertEqual(old[jan] | {"reused": True}, new[jan])
        self.assertEqual((new[jan]["status"], new[jan]["total_loc"]), ("complete", 1))
        self.assertFalse(new[feb]["reused"])
        self.assertNotEqual(old[feb]["id"], new[feb]["id"])
        self.assertEqual((new[feb]["status"], new[feb]["total_loc"]), ("partial", None))
        self._check_rows(new[jan]["id"])

        actual_prepare = metrics.prepare_metrics

        def change_analyzer(*args):
            git_dir, pathspecs, plan = actual_prepare(*args)
            return git_dir, pathspecs, plan | {"analyzer_sha256": "1" * 64}

        with (
            patch.object(metrics, "prepare_metrics", side_effect=change_analyzer),
            patch.object(metrics, "_analyze", side_effect=_fixture_analyze),
        ):
            changed = self._store()
        self.assertNotEqual(changed["config_hash"], first["config_hash"])
        self.assertFalse(changed["snapshot_metrics"][jan]["reused"])

    def _check_rollback(self):
        original = metrics_repo.insert_result

        def fail_after_write(*args):
            original(*args)
            raise RuntimeError("Injected metrics write failure")

        with (
            patch.object(metrics, "_analyze", side_effect=_fixture_analyze),
            patch.object(metrics_repo, "insert_result", side_effect=fail_after_write),
            self.assertRaisesRegex(RuntimeError, "Injected"),
        ):
            self._store()
        with connect() as db:
            count = db.execute(
                "SELECT count(*) AS n FROM operational.commits WHERE repository_id = %s",
                (12345672,),
            ).fetchone()["n"]
            self.assertEqual(count, 0)

    def _check_rows(self, run_id):
        with connect() as db:
            row = db.execute(
                """
                SELECT file.path, file.loc, func.name, func.cyclomatic_complexity, commit.committed_at
                FROM operational.file_metrics AS file
                JOIN operational.function_metrics AS func ON func.file_metric_id = file.id
                JOIN operational.analysis_runs AS run ON run.id = file.analysis_run_id
                JOIN operational.commits AS commit ON commit.id = run.commit_id
                WHERE run.id = %s
                """,
                (run_id,),
            ).fetchone()
        self.assertEqual(
            (row["path"], row["loc"], row["name"]), ("code.ts", 1, "value")
        )
        self.assertEqual(row["cyclomatic_complexity"], 1)
        self.assertEqual(row["committed_at"].year, 2022)

    def _store(self):
        return store_metrics(REPOSITORY, self.path, REF)


def _fixture_analyze(inputs, _version):
    return [
        {
            "path": item["path"],
            "status": "parse_error",
            "loc": None,
            "functions": None,
        }
        if item["path"] == "broken.ts"
        else {
            "path": item["path"],
            "status": "complete",
            "loc": 1,
            "functions": [
                {
                    "function_key": "0:30",
                    "name": "value",
                    "start_line": 1,
                    "end_line": 1,
                    "cyclomatic_complexity": 1,
                }
            ],
        }
        for item in inputs
    ]
