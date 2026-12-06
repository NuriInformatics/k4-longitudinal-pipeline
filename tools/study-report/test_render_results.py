import unittest
from datetime import date

from render_results import PROVENANCE, summarize


class ReleaseTest(unittest.TestCase):
    def test_verified_zero_and_missing_outcome(self):
        study = {
            "start": date(2025, 11, 1),
            "end_exclusive": date(2026, 1, 1),
            "refs": {"owner/repo": "pin"},
        }
        provenance = dict.fromkeys(PROVENANCE, "value") | {"tip_sha": "pin"}
        manifest = [provenance | {"repo": "owner/repo", "label_rule_sha256": "hash"}]
        base = provenance | {
            "repo": "owner/repo",
            "churn": "0",
            "additions": "0",
            "deletions": "0",
            "metrics_status": "complete",
            "churn_group": "",
            "observed_issues_opened": "0",
            "observed_bug_labeled_issues_opened": "0",
        }
        months = [
            base
            | {
                "month": "2025-11-01",
                "verified_issues_opened": "",
                "verified_bug_labeled_issues_opened": "",
                "outcome_month": "2025-12-01",
                "next_month_bug_labeled_issues": "0",
                "outcome_issue_ids_verified": "t",
            },
            base
            | {
                "month": "2025-12-01",
                "verified_issues_opened": "0",
                "verified_bug_labeled_issues_opened": "0",
                "outcome_month": "",
                "next_month_bug_labeled_issues": "",
                "outcome_issue_ids_verified": "f",
            },
        ]
        result = summarize(study, manifest, months, [])["owner/repo"]
        self.assertEqual(result["verified_pairs"], 1)
        self.assertEqual(result["years"]["2025"]["verified_months"], 1)
        months[0]["next_month_bug_labeled_issues"] = ""
        with self.assertRaisesRegex(ValueError, "wrong next-month count"):
            summarize(study, manifest, months, [])
        months[0]["tip_sha"] = "wrong-pin"
        with self.assertRaisesRegex(ValueError, "provenance mismatch"):
            summarize(study, manifest, months, [])
