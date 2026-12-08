import io
import unittest
from contextlib import redirect_stderr
from datetime import date
from unittest.mock import patch

from app.code_analysis import metrics
from app.database.datasets.dataset_months import read_months
from app.pipeline.runs import job
from app.pipeline.runs.runs import status
from tests.code_analysis import support as git_fixture
from tests.pipeline.datasets import dataset_support as fixture
from tests.pipeline.support import (
    prepare_test_database,
    register_fixture,
    requires_postgres,
    response,
)


@requires_postgres
class RepositoryJobTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def test_resumes_activity_and_builds_frozen_monthly_features(self):
        path = fixture.prepare_repository(self)
        (path / "src").mkdir()
        (path / "src" / "index.ts").write_text("export const value = 1;\n")
        git_fixture.commit(path, "Add source", "2023-01-10")
        register_fixture(43, fixture.REPOSITORY)
        study = job.load_study().model_copy(
            update={
                "title": self.id(),
                "repositories": [fixture.REPOSITORY],
                "start": date(2023, 1, 1),
                "end_exclusive": date(2023, 3, 1),
            }
        )
        for module in (
            "runs.job",
            "runs.runs",
            "code_analysis.git_history",
            "code_analysis.snapshot_metrics",
            "datasets.verify_issue_coverage",
        ):
            self.enterContext(
                patch(f"app.pipeline.{module}.load_study", return_value=study)
            )
        search = {"total_count": 0, "incomplete_results": False, "items": []}
        issue = fixture.issue(52, "2022-12-31T00:00:00Z")
        closed = {
            "id": 892051,
            "event": "closed",
            "created_at": "2023-01-02T00:00:00Z",
            "issue": {"id": issue["id"]},
        }
        old_pull = _pull(70, "2022-12-31T00:00:00Z", "2023-01-02T00:00:00Z")
        open_pull = _pull(71, "2023-01-31T00:00:00Z", None)
        review = {
            "id": 896071,
            "state": "APPROVED",
            "submitted_at": "2023-02-01T00:00:00Z",
        }
        with (
            patch.object(job.mirror, "update_mirror", return_value=path),
            patch.object(job.pin.revision, "verify_commit"),
            patch(
                "requests.Session.get",
                side_effect=[
                    response(fixture.metadata()),
                    response([issue]),
                    response([closed]),
                    response(fixture.metadata()),
                    response([old_pull, open_pull]),
                    job.GitHubError("Simulated interrupted review response"),
                    response([review]),
                    response(search),
                    response(search),
                ],
            ) as requests,
            patch.object(
                metrics,
                "_analyze",
                side_effect=lambda items, version: [
                    {
                        "path": item["path"],
                        "status": "complete",
                        "loc": 1,
                        "functions": [],
                    }
                    for item in items
                ],
            ),
            redirect_stderr(io.StringIO()),
        ):
            with self.assertRaisesRegex(job.GitHubError, "interrupted review"):
                job.run_repository(fixture.REPOSITORY.upper(), fixture.REF)
            result = job.run_repository(fixture.REPOSITORY, fixture.REF)
            self.assertEqual(requests.call_count, 9)
            review_calls = [
                call.args[0]
                for call in requests.call_args_list
                if "/reviews" in call.args[0]
            ]
            self.assertEqual(len(review_calls), 2)
            self.assertTrue(
                all(url.endswith("/pulls/71/reviews") for url in review_calls)
            )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["verified_issue_months"], 2)
        self.assertEqual(result["verified_pairs"], 1)
        with job.connect() as db:
            row = db.execute(
                "SELECT input_manifest FROM analytics.dataset_versions WHERE id = %s",
                (result["dataset_version_id"],),
            ).fetchone()
            january, february = read_months(db, result["dataset_version_id"])
        self.assertEqual(january["observed_issues_closed"], 1)
        self.assertEqual(january["observed_median_issue_close_seconds"], 172800)
        self.assertEqual(january["observed_pulls_opened"], 1)
        self.assertEqual(january["observed_pulls_merged"], 1)
        self.assertEqual(january["observed_median_merge_seconds"], 172800)
        self.assertEqual(january["observed_median_first_review_seconds"], 86400)
        self.assertIsNone(february["observed_median_first_review_seconds"])
        self.assertEqual(january["review_coverage"], "unverified")
        self.assertEqual(
            row["input_manifest"]["activity_collection"], result["activity"]
        )
        review_run = status(result["activity"]["reviews"]["run_id"])
        self.assertEqual(
            [(t["pull_request_number"], t["attempts"]) for t in review_run["tasks"]],
            [(71, 2)],
        )
        self.assertEqual(row["input_manifest"]["pin"]["method"], "explicit")
        self.assertEqual(row["input_manifest"]["tip_sha"], result["tip_sha"])
        self.assertIsNotNone(row["input_manifest"]["git_scan_id"])


def _pull(number, created, merged):
    return {
        "id": 896000 + number,
        "number": number,
        "title": "Fixture PR",
        "state": "closed" if merged else "open",
        "created_at": created,
        "updated_at": merged or created,
        "merged_at": merged,
        "closed_at": merged,
        "base": {"sha": "a" * 40},
        "head": {"sha": "b" * 40},
        "merge_commit_sha": "c" * 40 if merged else None,
    }
