import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.code_analysis import git, mirror


class MirrorRetryTests(unittest.TestCase):
    def test_network_error_starts_retry_and_success_disarms_it(self):
        failure = subprocess.CalledProcessError(128, "git", stderr=b"fatal: early EOF")
        progress = Mock()
        with (
            patch.object(mirror.subprocess, "run", side_effect=[failure, None]) as run,
            patch("app.helpers.retry.monotonic", return_value=1800),
            patch("app.helpers.retry.sleep"),
        ):
            mirror._fetch(
                Path("mirror.git"), "https://github.com/a/b.git", (), 60, progress
            )
        first, second = run.call_args_list
        self.assertIn("http.lowSpeedTime=120", first.args[0])
        self.assertNotIn("timeout", first.kwargs)
        self.assertIn("http.lowSpeedTime=60", second.args[0])
        retry, recovered = progress.call_args_list
        self.assertEqual(retry.args, ("git_retry",))
        self.assertEqual(retry.kwargs["retry_deadline"], 1860)
        self.assertEqual(recovered.args, ("retry_recovered",))
        self.assertIsNone(recovered.kwargs["retry_deadline"])

    def test_storage_error_is_not_retried(self):
        failure = subprocess.CalledProcessError(
            128, "git", stderr=b"No space left on device"
        )
        progress = Mock()
        with (
            patch.object(mirror.subprocess, "run", side_effect=failure) as run,
            self.assertRaisesRegex(git.GitHistoryError, "storage full"),
        ):
            mirror._fetch(
                Path("mirror.git"), "https://github.com/a/b.git", (), 60, progress
            )
        run.assert_called_once()
        progress.assert_not_called()
