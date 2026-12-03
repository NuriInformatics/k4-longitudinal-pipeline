import unittest
from datetime import UTC, datetime

from app.ingestion.issues.issue_events import parse_issue_events


class IssueEventParsingTests(unittest.TestCase):
    def test_event_time_and_optional_fields(self):
        record = {
            "id": 1,
            "event": "unlabeled",
            "created_at": "2023-01-01T07:00:00+07:00",
            "issue": {"id": 2, "pull_request": None},
        }
        self.assertEqual(
            parse_issue_events([record]),
            [
                {
                    "id": 1,
                    "event_type": "unlabeled",
                    "occurred_at": datetime(2023, 1, 1, tzinfo=UTC),
                    "issue_id": 2,
                    "actor": None,
                    "label_name_at_event": None,
                }
            ],
        )

    def test_issue_scope_rejects_a_different_issue_or_pull_request(self):
        record = {"id": 1, "event": "closed", "created_at": "2023-01-01T00:00:00Z"}
        for issue, message in (
            ({"id": 3}, "different issue"),
            ({"id": 2, "pull_request": {}}, "pull request"),
        ):
            with self.subTest(issue=issue), self.assertRaisesRegex(ValueError, message):
                parse_issue_events([record | {"issue": issue}], issue_id=2)
        self.assertEqual(parse_issue_events([record], issue_id=2)[0]["issue_id"], 2)

    def test_malformed_events_are_not_silently_skipped(self):
        event = {"id": 1, "event": "labeled", "created_at": "2023-01-01T00:00:00Z"}
        for fields, error in (
            ({"event": None}, "type"),
            ({"id": True}, "ID"),
            ({"issue": {"id": 2**63}}, "ID"),
            ({"actor": {"id": 1}}, "actor"),
            ({"label": {"name": " "}}, "label"),
            ({"created_at": "2023-01-01"}, "timestamp"),
        ):
            with (
                self.subTest(fields=fields),
                self.assertRaisesRegex(ValueError, f"GitHub issue event {error}"),
            ):
                parse_issue_events([event | fields])
