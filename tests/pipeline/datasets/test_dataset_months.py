import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.database.connection import connect
from app.database.datasets import dataset_activity, dataset_months
from app.pipeline.code_analysis.snapshot_metrics import store_metrics
from tests.pipeline.datasets import dataset_support as fixture
from tests.pipeline.support import prepare_test_database, requires_postgres, response


@requires_postgres
class DatasetMonthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def setUp(self):
        self.path = fixture.prepare_repository(self)

    def test_incremental_changes_new_version_without_mutating_old_inputs(self):
        bug = {"id": 890010, "name": "bug"}
        issue = fixture.issue(1, "2023-01-31T23:59:59Z") | {"labels": [bug]}
        pull = fixture.issue(2, "2023-02-01T00:00:00Z") | {
            "pull_request": {},
            "labels": [bug],
        }
        initial_id = fixture.ingest("initial", [issue, pull])
        first = self._build_version()
        new_issue = fixture.issue(3, "2023-02-01T00:00:00Z") | {"labels": [bug]}
        unrelated = fixture.issue(4, "2023-02-01T00:00:00Z") | {
            "title": "Bug: title alone is not a label",
            "labels": [{"id": 890011, "name": "not bug"}],
        }
        updated = issue | {"labels": [], "updated_at": "2025-12-01T00:00:00Z"}
        next_id = fixture.ingest("incremental", [updated, new_issue, unrelated])
        second = self._build_version()

        self._assert_months(first, [1, 0], [1, 0], [str(initial_id)], ["bug"])
        self._assert_months(
            second, [1, 2], [0, 1], [str(initial_id), str(next_id)], ["bug"]
        )
        with connect() as db:
            db.execute("SET LOCAL TIME ZONE 'Pacific/Honolulu'")
            old_id = first["dataset_version_id"]
            self.assertEqual(
                dataset_months.read_months(db, old_id), first["code_features"]
            )
            self.assertEqual(
                dataset_activity.read_pairs(db, old_id), first["churn_bug_pairs"]
            )
            old_sources = dataset_activity.issue_response_ids(db, old_id, "2023-01-01")
            new_sources = dataset_activity.issue_response_ids(
                db, second["dataset_version_id"], "2023-01-01"
            )
        key = str(issue["id"])
        self.assertNotEqual(old_sources[key], new_sources[key])

    def test_configured_names_match_any_once_and_are_frozen_per_version(self):
        date = "2023-02-01T00:00:00Z"
        kind = {"id": 890020, "name": "kind/bug"}
        emoji = {"id": 890021, "name": "🐛  bug"}
        wrong_space = {"id": 890022, "name": "🐛 bug"}
        wrong_case = {"id": 890023, "name": "Kind/bug"}
        issues = [
            fixture.issue(5, date) | {"labels": [kind, emoji]},
            fixture.issue(6, date) | {"state": "closed", "labels": [emoji]},
            fixture.issue(7, date) | {"labels": [wrong_space, wrong_case]},
            fixture.issue(8, date) | {"pull_request": {}, "labels": [kind]},
        ]
        run_id = str(fixture.ingest("initial", issues))
        path = Path(self.enterContext(TemporaryDirectory())) / "labels.toml"
        fixture_rule = f'"{fixture.REPOSITORY}" = ["🐛  bug", "kind/bug"]\n'
        with patch("app.config.BUG_REPORT_LABEL_CONFIG", path):
            path.write_text("[bug_report_labels]\n" + fixture_rule)
            matched = self._build_version()
            path.write_text("[bug_report_labels]\n")
            unmapped = self._build_version()

        self._assert_months(matched, [0, 3], [0, 2], [run_id], ["kind/bug", "🐛  bug"])
        self._assert_months(unmapped, [0, 3], [None, None], [run_id], None)
        with connect() as db:
            rows = dataset_months.read_months(db, matched["dataset_version_id"])
        self.assertEqual(rows, matched["code_features"])

    def test_freezes_observed_closes_and_pull_lifecycle(self):
        issue = fixture.issue(20, "2023-06-01T00:00:00Z")
        fixture.ingest("initial", [issue])
        events = [
            {
                "id": 892000 + day,
                "event": kind,
                "created_at": f"2023-06-{day:02}T00:00:00Z",
                "issue": {"id": issue["id"]},
            }
            for day, kind in (
                (2, "closed"),
                (3, "reopened"),
                (4, "closed"),
                (5, "reopened"),
            )
        ]
        fixture.execute_fixture("issue-events", [response(events)])
        pull = _merged_pull()
        fixture.execute_fixture(
            "pull-requests", [response(fixture.metadata()), response([pull])]
        )
        reviews = [
            {
                "id": 893100 + day,
                "state": "APPROVED",
                "submitted_at": f"2023-07-{day:02}T00:00:00Z",
            }
            for day in (2, 1)
        ]
        fixture.execute_fixture(
            "reviews", [response(reviews)], pull_numbers=[pull["number"]]
        )

        version = self._build_version()
        june, july = version["code_features"][5:7]
        self.assertEqual(june["observed_issues_closed"], 1)
        self.assertEqual(june["observed_median_issue_close_seconds"], 259200)
        self.assertEqual(june["observed_pulls_opened"], 1)
        self.assertEqual(june["observed_median_first_review_seconds"], 86400)
        self.assertEqual(july["observed_pulls_merged"], 1)
        self.assertEqual(july["observed_median_merge_seconds"], 172800)
        self.assertEqual(july["review_coverage"], "unverified")
        with connect() as db:
            event_id = db.execute(
                "SELECT event_id FROM analytics.dataset_issue_closes WHERE dataset_version_id = %s",
                (version["dataset_version_id"],),
            ).fetchone()["event_id"]
        self.assertEqual(event_id, 892004)

    def _build_version(self):
        return store_metrics(fixture.REPOSITORY, self.path, fixture.REF, versioned=True)

    def _assert_months(self, result, observed, bug_labeled, run_ids, names):
        manifest = result["input_manifest"]["issue_input"]
        runs = manifest["runs_with_processed_pages"]
        self.assertEqual([row["id"] for row in runs], run_ids)
        if names is None:
            self.assertNotIn("bug_label_rule", manifest)
        else:
            rule = manifest["bug_label_rule"]
            self.assertEqual(rule["names"], names)
            self.assertRegex(rule["sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue(all(row["processed_pages"] == 1 for row in runs))
        rows = result["code_features"][:2]
        self.assertEqual([row["issue_coverage"] for row in rows], ["unverified"] * 2)
        self.assertEqual([row["observed_issues_opened"] for row in rows], observed)
        self.assertEqual(
            [row["observed_bug_labeled_issues_opened"] for row in rows], bug_labeled
        )
        for row in rows:
            self.assertIsNone(row["issues_opened"])
            self.assertIsNone(row["bug_reports"])


def _merged_pull():
    return {
        "id": 893001,
        "number": 893001,
        "title": "Fixture PR",
        "state": "closed",
        "created_at": "2023-06-30T00:00:00Z",
        "updated_at": "2023-07-02T00:00:00Z",
        "merged_at": "2023-07-02T00:00:00Z",
        "closed_at": "2023-07-02T00:00:00Z",
        "base": {"sha": "a" * 40},
        "head": {"sha": "b" * 40},
        "merge_commit_sha": "c" * 40,
    }
