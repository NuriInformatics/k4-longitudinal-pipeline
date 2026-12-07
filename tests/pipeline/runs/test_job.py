import io
import unittest
from contextlib import redirect_stderr
from datetime import date
from unittest.mock import patch

from app.code_analysis import metrics
from app.pipeline.runs import job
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

    def test_builds_frozen_dataset_with_verified_coverage(self):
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
        with (
            patch.object(job.mirror, "update_mirror", return_value=path),
            patch.object(job.pin.revision, "verify_commit"),
            patch(
                "requests.Session.get",
                side_effect=[
                    response(fixture.metadata()),
                    response([]),
                    response(search),
                    response(search),
                ],
            ),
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
            result = job.run_repository(fixture.REPOSITORY.upper(), fixture.REF)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["verified_issue_months"], 2)
        self.assertEqual(result["verified_pairs"], 1)
        with job.connect() as db:
            row = db.execute(
                "SELECT input_manifest FROM analytics.dataset_versions WHERE id = %s",
                (result["dataset_version_id"],),
            ).fetchone()
        self.assertEqual(row["input_manifest"]["pin"]["method"], "explicit")
        self.assertEqual(row["input_manifest"]["tip_sha"], result["tip_sha"])
        self.assertIsNotNone(row["input_manifest"]["git_scan_id"])
