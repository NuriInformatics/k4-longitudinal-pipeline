import unittest
from unittest.mock import Mock

from app.database.github.operational import require_repository_id


class RepositoryLookupTests(unittest.TestCase):
    def test_returns_repository_id(self):
        db = Mock()
        db.execute.return_value.fetchone.return_value = {"id": 42}

        self.assertEqual(require_repository_id(db, "Owner/Repo"), 42)
        self.assertEqual(db.execute.call_args.args[1], ("Owner/Repo",))

    def test_requires_integrated_repository(self):
        db = Mock()
        db.execute.return_value.fetchone.return_value = None

        with self.assertRaisesRegex(
            ValueError, "Repository metadata must be integrated first"
        ):
            require_repository_id(db, "Owner/Missing")
