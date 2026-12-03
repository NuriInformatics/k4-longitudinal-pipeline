import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.database.connection import _migration_paths, migrate


class MigrationLayoutTests(unittest.TestCase):
    def test_order_is_numeric_across_folders_and_flat_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [
                root / name
                for name in ("z/2_base.sql", "010_data.sql", "a/11_views.sql")
            ]
            for path in paths:
                path.parent.mkdir(exist_ok=True)
                path.touch()
            self.assertEqual(_migration_paths(root), paths)

    def test_duplicate_number_is_rejected_before_connecting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "001_base.sql").touch()
            (root / "nested").mkdir()
            (root / "nested/001_other.sql").touch()
            with patch("app.database.connection.connect") as connect:
                with self.assertRaisesRegex(
                    ValueError, "Duplicate migration number: 1"
                ):
                    migrate(root)
                connect.assert_not_called()

    def test_empty_migration_directory_cannot_report_success(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            self.assertRaisesRegex(ValueError, "No SQL migrations found"),
        ):
            _migration_paths(Path(directory))
