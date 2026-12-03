import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from app.code_analysis import metrics
from app.config import load_study
from app.database.code_analysis import snapshot_metrics as metrics_repo
from app.database.connection import connect
from app.database.datasets import dataset_months as months_repo
from app.helpers import env
from app.pipeline.cli.main import main
from app.pipeline.code_analysis.snapshot_metrics import store_metrics
from app.pipeline.runs.runner import execute
from app.pipeline.runs.runs import create_run
from tests.code_analysis import support as git_fixture
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    register_fixture,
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
        register_fixture(12345672, REPOSITORY)

    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        git_fixture.git_command(self.path, "init", "-b", "main")
        git_fixture.git_command(
            self.path, "remote", "add", "origin", f"https://github.com/{REPOSITORY}"
        )
        (self.path / "code.ts").write_text(
            "function value() { return 1; } function two() {} function four() {}\n"
        )
        git_fixture.commit(self.path, "Before study", "2022-12-31")
        (self.path / "broken.ts").write_text("const broken = ;\n")
        git_fixture.commit(self.path, "Broken", "2023-02-01")

        study = load_study().model_copy(update={"repositories": [REPOSITORY]})
        self.enterContext(
            patch(
                "app.pipeline.code_analysis.snapshot_metrics.load_study",
                return_value=study,
            )
        )
        metadata = {
            "id": 12345672,
            "full_name": REPOSITORY,
            "owner": {"login": "owner"},
            "name": "snapshot-metrics-test",
            "default_branch": "main",
            "created_at": "2022-01-01T00:00:00Z",
        }
        with (
            patch("app.pipeline.runs.runs.load_study", return_value=study),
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

    def test_unavailable_empty_and_no_functions_are_distinct(self):
        (self.path / "code.ts").unlink()
        (self.path / "broken.ts").unlink()
        git_fixture.commit(self.path, "No source", "2023-03-01")
        (self.path / "types.ts").write_text("type Value = number;\n")
        git_fixture.commit(self.path, "No functions", "2023-04-01")

        actual_prepare = metrics.prepare_metrics

        def mark_first_month_unavailable(*args):
            git_dir, pathspecs, plan = actual_prepare(*args)
            plan["snapshots"][0].update(
                commit_sha=None, committed_at=None, status="no_eligible_commit"
            )
            return git_dir, pathspecs, plan

        with patch.object(
            metrics, "prepare_metrics", side_effect=mark_first_month_unavailable
        ):
            result = self._code_dataset()
        jan, feb, mar, apr = result["code_features"][:4]
        self.assertEqual(jan["snapshot_status"], "no_eligible_commit")
        self.assertIsNone(jan["metrics_status"])
        self.assertIsNone(jan["loc"])
        self.assertEqual(feb["metrics_status"], "partial")
        self.assertEqual(
            (mar["metrics_status"], mar["loc"], mar["function_count"]), ("empty", 0, 0)
        )
        self.assertEqual(
            (apr["metrics_status"], apr["loc"], apr["function_count"]),
            ("complete", 1, 0),
        )
        self.assertIsNone(mar["complexity_p90"])
        self.assertIsNone(apr["complexity_p90"])
        self.assertEqual(apr["loc_delta"], 1)

    def test_versions_pin_results_and_aggregate_without_loc_duplication(self):
        first = self._code_dataset()
        jan, feb, mar = first["code_features"][:3]
        self.assertEqual(
            (jan["loc"], jan["file_count"], jan["function_count"]), (1, 1, 3)
        )
        self.assertAlmostEqual(float(jan["complexity_mean"]), 7 / 3)
        self.assertEqual((jan["complexity_median"], jan["complexity_max"]), (2, 4))
        self.assertAlmostEqual(jan["complexity_p90"], 3.6)
        self.assertIsNone(jan["loc_delta"])
        self.assertEqual(feb["metrics_status"], "partial")
        self.assertIsNone(feb["loc"])
        self.assertIsNone(feb["complexity_mean"])
        self.assertEqual(feb["analysis_run_id"], mar["analysis_run_id"])
        self.assertEqual((jan["churn"], feb["additions"], mar["churn"]), (0, 1, 0))

        (self.path / "broken.ts").unlink()
        git_fixture.commit(self.path, "Fix", "2023-03-01")
        second = self._code_dataset()
        self.assertNotEqual(first["dataset_version_id"], second["dataset_version_id"])
        self.assertEqual(
            second["code_features"][0]["analysis_run_id"], jan["analysis_run_id"]
        )
        self.assertEqual(second["code_features"][2]["metrics_status"], "complete")
        self.assertIsNone(second["code_features"][2]["loc_delta"])
        self.assertEqual(second["code_features"][3]["loc_delta"], 0)
        self.assertEqual(second["code_features"][2]["deletions"], 1)
        with connect() as db:
            original = months_repo.read_months(db, UUID(first["dataset_version_id"]))
        self.assertEqual(
            json.loads(json.dumps(original, default=str)), first["code_features"]
        )

    def _code_dataset(self):
        output = io.StringIO()
        with (
            patch("app.pipeline.cli.main.load_environment"),
            patch.object(metrics, "_analyze", side_effect=_fixture_analyze),
            redirect_stdout(output),
        ):
            self.assertEqual(
                main(
                    [
                        "code-dataset",
                        "--repo",
                        REPOSITORY,
                        "--path",
                        str(self.path),
                        "--ref",
                        REF,
                    ]
                ),
                0,
            )
        return json.loads(output.getvalue())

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
                WHERE run.id = %s AND func.name = 'value'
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
                    "function_key": key,
                    "name": name,
                    "start_line": 1,
                    "end_line": 1,
                    "cyclomatic_complexity": score,
                }
                for key, name, score in (
                    ("0:30", "value", 1),
                    ("31:48", "two", 2),
                    ("49:67", "four", 4),
                )
                if item["path"] == "code.ts"
            ],
        }
        for item in inputs
    ]
