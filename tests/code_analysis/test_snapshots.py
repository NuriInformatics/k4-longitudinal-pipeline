import unittest
from datetime import UTC, date, datetime

from app.code_analysis.snapshots import select_month_ends


class SnapshotSelectionTests(unittest.TestCase):
    def test_boundary_ties_and_non_monotonic_timestamps_follow_first_parent_order(self):
        history = [
            ("tip", datetime(2023, 3, 1, tzinfo=UTC)),
            ("near_tip", datetime(2023, 1, 20, tzinfo=UTC)),
            ("newer_timestamp", datetime(2023, 1, 31, tzinfo=UTC)),
            ("same_timestamp", datetime(2023, 1, 20, tzinfo=UTC)),
        ]
        snapshots = select_month_ends(history, date(2022, 12, 1), date(2023, 4, 1))
        self.assertEqual(
            [(row["month"], row["commit_sha"], row["status"]) for row in snapshots],
            [
                ("2022-12-01", None, "no_eligible_commit"),
                ("2023-01-01", "near_tip", "selected"),
                ("2023-02-01", "near_tip", "selected"),
                ("2023-03-01", "tip", "selected"),
            ],
        )
        self.assertIsNone(snapshots[0]["committed_at"])

    def test_snapshot_can_carry_a_commit_from_before_the_study(self):
        history = [("before", datetime(2022, 12, 31, tzinfo=UTC))]
        snapshots = select_month_ends(history, date(2023, 1, 1), date(2023, 2, 1))
        self.assertEqual(snapshots[0]["commit_sha"], "before")
        self.assertEqual(snapshots[0]["committed_at"], history[0][1])
