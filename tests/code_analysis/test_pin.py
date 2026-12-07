import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from app.code_analysis import git, pin
from app.config import load_study
from tests.code_analysis.support import commit, git_command


class PinTests(unittest.TestCase):
    def test_date_pin_excludes_cutoff_and_requires_remote_agreement(self):
        repository = "honojs/hono"
        study = load_study().model_copy(update={"end_exclusive": date(2023, 3, 1)})
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        git_command(path, "init", "-b", "main")
        git_command(path, "remote", "add", "origin", f"https://github.com/{repository}")
        (path / "src").mkdir()
        source = path / "src" / "index.ts"
        source.write_text("export const x = 1;\n")
        commit(path, "Before cutoff", "2023-02-28")
        sha = git.resolve_tip(path / ".git", "refs/heads/main")
        source.write_text("export const x = 2;\n")
        commit(path, "After cutoff", "2023-03-01")

        with (
            patch.object(pin.revision, "default_branch", return_value="main"),
            patch.object(pin.revision, "commit_at", return_value=sha) as remote,
        ):
            selected = pin.resolve_pin(study, repository, 43, path, None)
            self.assertEqual(selected["tip_sha"], sha)
            self.assertEqual(selected["method"], "date")
            self.assertEqual(
                git.resolve_tip(path / ".git", f"refs/pipeline/pins/{sha}"), sha
            )
            remote.assert_called_once_with(repository, "main", "2023-02-28T23:59:59Z")
            remote.return_value = "a" * 40
            with self.assertRaisesRegex(git.GitHistoryError, "candidates differ"):
                pin.resolve_pin(study, repository, 43, path, None)

        oid = subprocess.check_output(
            ["git", "-C", str(path), "rev-parse", f"{sha}:src/index.ts"], text=True
        ).strip()
        (path / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
        with self.assertRaises(git.GitHistoryError):
            git.require_complete_objects(path / ".git", sha)
