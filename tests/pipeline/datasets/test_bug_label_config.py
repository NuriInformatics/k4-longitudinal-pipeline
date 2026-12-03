import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.config import BugLabelConfigError, load_bug_report_labels


class BugLabelConfigTests(unittest.TestCase):
    def test_default_registry_preserves_exact_names_and_maps_repository_case(self):
        self.assertEqual(load_bug_report_labels("ELYSIAJS/Elysia"), ("bug",))
        self.assertEqual(load_bug_report_labels("prisma/orm"), ("kind/bug",))
        self.assertEqual(load_bug_report_labels("vuejs/core"), (":lady_beetle:  bug",))
        self.assertEqual(load_bug_report_labels("example/unmapped"), ())

    def test_invalid_registry_is_not_treated_as_unmapped(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "labels.toml"
        with patch("app.config.BUG_REPORT_LABEL_CONFIG", path):
            with self.assertRaises(BugLabelConfigError):
                load_bug_report_labels("owner/repo")
            for content in (
                "[bug_report_labels",
                "[wrong_table]",
                '[bug_report_labels]\n"owner/repo" = "bug"',
                '[bug_report_labels]\n"owner/repo" = []',
                '[bug_report_labels]\n"owner/repo" = ["bug", "bug"]',
                '[bug_report_labels]\n"owner/repo" = ["  "]',
                '[bug_report_labels]\n"Owner/repo" = ["bug"]',
            ):
                with self.subTest(content=content):
                    path.write_text(content)
                    with self.assertRaises(BugLabelConfigError):
                        load_bug_report_labels("owner/repo")
