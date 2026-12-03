import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from app.pipeline.__main__ import main
from app.pipeline.issue_coverage import IssueCoverageError, read_issue_coverage
from app.pipeline.snapshot_metrics import store_metrics
from tests.pipeline import dataset_support as fixture
from tests.pipeline.support import prepare_test_database, requires_postgres


@requires_postgres
class IssueCoverageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def test_pairs_use_adjacent_verified_label_counts_not_audit(self):
        path = fixture.prepare_repository(self)
        root = Path(self.enterContext(TemporaryDirectory()))
        issue = fixture.issue(80, "2023-02-01T00:00:00Z")
        fixture.ingest("initial", [issue | {"labels": [{"id": 896010, "name": "bug"}]}])
        feb = self._coverage(root, "2023-02-01", [issue["id"]])
        mar = self._coverage(root, "2023-03-01", [])
        wrong = self._coverage(root, "2023-04-01", [issue["id"]])
        with self.assertRaisesRegex(IssueCoverageError, "frozen issue IDs"):
            store_metrics(
                fixture.REPOSITORY,
                path,
                fixture.REF,
                versioned=True,
                coverage=read_issue_coverage([feb, wrong]),
            )
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(
                main(
                    [
                        "code-dataset",
                        "--repo",
                        fixture.REPOSITORY,
                        "--path",
                        str(path),
                        "--ref",
                        fixture.REF,
                        "--issue-coverage",
                        str(feb),
                        "--issue-coverage",
                        str(mar),
                    ]
                ),
                0,
            )
        result = json.loads(output.getvalue())
        pairs = result["churn_bug_pairs"]
        self.assertEqual(
            [row["outcome_issue_ids_verified"] for row in pairs[:3]],
            [True, True, False],
        )
        self.assertEqual(
            [row["next_month_bug_labeled_issues"] for row in pairs[:3]], [1, 0, None]
        )
        self.assertTrue(all(row["next_month_bug_reports"] is None for row in pairs))
        self.assertIsNone(pairs[-1]["next_month_bug_labeled_issues"])
        self.assertEqual(
            result["input_manifest"]["issue_input"]["issue_ids_verified_months"],
            ["2023-02-01", "2023-03-01"],
        )

    def _coverage(self, root, month, ids):
        path = root / f"{month}.json"
        path.write_text(
            json.dumps(
                {
                    "repository": fixture.REPOSITORY,
                    "month": month,
                    "evidence": "Synthetic public issue inventory",
                    "issue_ids": ids,
                }
            )
        )
        return path
