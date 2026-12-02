import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from app.database import dataset_activity, dataset_months
from app.database.connection import connect
from app.pipeline.__main__ import main
from app.pipeline.git_history import ingest_history
from app.pipeline.issue_audit import IssueAuditError, read_issue_audit
from app.pipeline.snapshot_metrics import store_metrics
from tests.pipeline import dataset_support as fixture
from tests.pipeline.support import prepare_test_database, requires_postgres


@requires_postgres
class IssueAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def setUp(self):
        self.path = fixture.prepare_repository(self)

    def test_cli_distinguishes_an_audited_count_from_null(self):
        issue = fixture.issue(10, "2023-03-01T00:00:00Z")
        fixture.ingest("initial", [issue])
        scan = ingest_history(fixture.REPOSITORY, self.path, fixture.REF)
        before = self._build_version()
        self.assertEqual(before["code_features"][0]["commits"], 1)
        self.assertEqual(before["code_features"][0]["active_git_authors"], 1)
        self.assertEqual(before["code_features"][0]["top_3_git_author_share"], 1)
        self.assertEqual(before["code_features"][1]["commits"], 0)
        self.assertIsNone(before["churn_bug_pairs"][1]["churn_group"])
        self.assertIsNone(before["churn_bug_pairs"][1]["next_month_bug_reports"])

        path = self._audit_file("2023-03-01", _classification(before, issue))
        result = self._run_cli(path)
        self.assertEqual(result["input_manifest"]["git_scan_id"], str(scan["id"]))
        march = result["code_features"][2]
        self.assertEqual(march["observed_bug_labeled_issues_opened"], 0)
        self.assertEqual(march["issues_opened"], 1)
        pair = result["churn_bug_pairs"][1]
        self.assertEqual(
            (pair["month"], pair["outcome_month"]), ("2023-02-01", "2023-03-01")
        )
        self.assertEqual((pair["churn"], pair["next_month_bug_reports"]), (0, 1))
        self.assertEqual(pair["outcome_issue_coverage"], "audited_external")
        self.assertIsNone(result["churn_bug_pairs"][-1]["outcome_month"])
        self.assertIsNone(result["churn_bug_pairs"][-1]["next_month_bug_reports"])

        empty = self._run_cli(self._audit_file("2023-04-01", {}))
        self.assertEqual(empty["churn_bug_pairs"][2]["next_month_bug_reports"], 0)
        self.assertIsNone(empty["churn_bug_pairs"][1]["next_month_bug_reports"])
        with connect() as db:
            self.assertEqual(
                dataset_activity.read_pairs(db, before["dataset_version_id"]),
                before["churn_bug_pairs"],
            )

    def test_rejects_incomplete_and_stale_audits_without_leaving_a_version(self):
        issue = fixture.issue(11, "2023-03-01T00:00:00Z")
        fixture.ingest("initial", [issue])
        first = self._build_version()
        before_count = _version_count()
        missing = self._audit_file("2023-03-01", {})
        with self.assertRaisesRegex(IssueAuditError, "frozen issue IDs"):
            self._build_version(read_issue_audit(missing, fixture.REPOSITORY))

        path = self._audit_file("2023-03-01", _classification(first, issue))
        fixture.ingest("incremental", [issue | {"updated_at": "2025-12-01T00:00:00Z"}])
        with self.assertRaisesRegex(IssueAuditError, "frozen issue IDs"):
            self._build_version(read_issue_audit(path, fixture.REPOSITORY))

        self.assertEqual(_version_count(), before_count)
        with connect() as db:
            saved = dataset_months.read_months(db, first["dataset_version_id"])
        self.assertEqual(saved, first["code_features"])

    def _build_version(self, audit=None):
        return store_metrics(
            fixture.REPOSITORY, self.path, fixture.REF, versioned=True, audit=audit
        )

    def _run_cli(self, audit_path):
        output = io.StringIO()
        with patch("app.pipeline.__main__.load_environment"), redirect_stdout(output):
            status = main(
                [
                    "code-dataset",
                    "--repo",
                    fixture.REPOSITORY,
                    "--path",
                    str(self.path),
                    "--ref",
                    fixture.REF,
                    "--issue-audit",
                    str(audit_path),
                ]
            )
        self.assertEqual(status, 0)
        return json.loads(output.getvalue())

    def _audit_file(self, month, classifications):
        path = self.path / "audit.json"
        path.write_text(
            json.dumps(
                {
                    "repository": fixture.REPOSITORY,
                    "month": month,
                    "coverage_complete": True,
                    "evidence": "Synthetic fixture enumerates every issue in this month",
                    "classifications": classifications,
                }
            )
        )
        return path


def _classification(result, issue):
    key = str(issue["id"])
    with connect() as db:
        sources = dataset_activity.issue_response_ids(
            db, result["dataset_version_id"], "2023-03-01"
        )
    return {
        key: {
            "source_response_id": sources[key],
            "classification": "bug",
            "rationale": "Synthetic report describes a reproducible defect",
        }
    }


def _version_count():
    with connect() as db:
        return db.execute("SELECT count(*) FROM analytics.dataset_versions").fetchone()[
            "count"
        ]
