import tempfile
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

from app.code_analysis import git
from app.code_analysis.churn import _monthly_churn, parse_numstat
from app.code_analysis.source_scope import source_pathspecs
from tests.code_analysis import support

FILTERS = source_pathspecs(
    {
        "include_extensions": [".ts", ".tsx"],
        "exclude_directories": ["tests"],
        "exclude_patterns": ["*.d.ts"],
    },
    [],
)


class ChurnTests(unittest.TestCase):
    def test_numstat_preserves_tab_paths_and_skips_rename_path_fields(self):
        stats = parse_numstat(
            b"3\t2\tnormal\tname.ts\0" + b"0\t0\t\0old.ts\0new.ts\0-\t-\tbinary.ts\0"
        )
        self.assertEqual(
            (stats.additions, stats.deletions, stats.binary_changes), (3, 2, 1)
        )
        with self.assertRaises(git.GitHistoryError):
            parse_numstat(b"1\t0\t\0only-old.ts\0")

    def test_failed_diff_is_not_zero_or_no_history(self):
        history = [("commit", datetime(2023, 2, 1, tzinfo=UTC))]
        with patch.object(git, "first_parent_numstat", side_effect=git.GitHistoryError):
            rows = _monthly_churn(
                Path("unused"), history, date(2023, 1, 1), date(2023, 4, 1), FILTERS
            )
        self.assertEqual(
            [row["status"] for row in rows],
            ["no_eligible_commit", "partial", "complete"],
        )
        self.assertEqual([row["churn"] for row in rows], [None, None, 0])
        self.assertEqual(rows[1]["failed_diffs"], 1)

    def test_git_counts_merge_once_and_filters_before_rename_detection(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        support.git_command(path, "init", "-b", "main")
        (path / "old.ts").write_text("root\nline\n")
        (path / "tests").mkdir()
        (path / "tests/in.ts").write_text("entered\n")
        (path / "hidden.d.ts").write_text("declaration\n")
        support.commit(path, "Root", "2023-01-01")
        support.git_command(path, "switch", "-c", "side")
        (path / "side.ts").write_text("from side\n")
        support.commit(path, "Side", "2023-01-10")
        support.git_command(path, "switch", "main")
        support.git_command(path, "mv", "old.ts", "renamed.ts")
        support.git_command(path, "mv", "tests/in.ts", "in.ts")
        support.commit(path, "Rename", "2023-02-01")
        support.git_command(
            path, "merge", "--no-ff", "-m", "Merge", "side", date="2023-02-02"
        )
        (path / "binary.ts").write_bytes(b"\0\x01")
        support.commit(path, "Binary", "2023-03-01")

        git_dir = path / ".git"
        tip = git.resolve_tip(git_dir, "refs/heads/main")
        rows = _monthly_churn(
            git_dir,
            git.first_parent_dates(git_dir, tip),
            date(2023, 1, 1),
            date(2023, 4, 1),
            FILTERS,
        )
        self.assertEqual(
            [
                (
                    r["first_parent_commits"],
                    r["additions"],
                    r["deletions"],
                    r["binary_changes"],
                )
                for r in rows
            ],
            [(1, 2, 0, 0), (2, 2, 0, 0), (1, None, None, 1)],
        )
