import os
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

from app.database import pipeline as pipeline_repo
from app.database.connection import connect
from app.helpers import env
from app.ingestion.github import GitHubError, fetch
from app.ingestion.rate_limit import GitHubCooldown
from tests.pipeline.support import DUMMY_TOKEN, prepare_test_database, requires_postgres

REPOSITORY = "owner/sample"
ENDPOINT = f"https://api.github.com/repos/{REPOSITORY}/issues"
HOLD_LOCKS = """
import sys
from app.database import pipeline as pipeline_repo
from app.database.connection import connect

with connect(autocommit=True) as db:
    assert pipeline_repo.try_repository_lock(db, sys.argv[1])
    assert pipeline_repo.try_worker_slot(db)
    print("locked", flush=True)
    sys.stdin.read()
"""


@requires_postgres
class ConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def test_two_worker_slots_are_available_and_a_third_is_rejected(self):
        with (
            connect(autocommit=True) as first,
            connect(autocommit=True) as second,
            connect(autocommit=True) as third,
        ):
            self.assertTrue(pipeline_repo.try_worker_slot(first))
            self.assertTrue(pipeline_repo.try_worker_slot(second))
            self.assertFalse(pipeline_repo.try_worker_slot(third))

    def test_repository_lock_excludes_another_worker_until_connection_closes(self):
        with connect(autocommit=True) as first, connect(autocommit=True) as second:
            self.assertTrue(pipeline_repo.try_repository_lock(first, REPOSITORY))
            self.assertFalse(
                pipeline_repo.try_repository_lock(second, REPOSITORY.upper())
            )
            self.assertTrue(pipeline_repo.try_repository_lock(second, "other/sample"))

        with connect(autocommit=True) as again:
            self.assertTrue(pipeline_repo.try_repository_lock(again, REPOSITORY))

    def test_locks_are_released_when_lock_holder_exits_on_signal(self):
        for signum in (signal.SIGKILL, signal.SIGTERM):
            with self.subTest(signal=signum.name):
                holder = subprocess.Popen(
                    [sys.executable, "-c", HOLD_LOCKS, REPOSITORY],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                )
                try:
                    self.assertEqual(holder.stdout.readline().strip(), b"locked")

                    with connect(autocommit=True) as db:
                        self.assertFalse(
                            pipeline_repo.try_repository_lock(db, REPOSITORY)
                        )

                    holder.send_signal(signum)
                    self.assertEqual(holder.wait(timeout=10), -signum)

                    with connect(autocommit=True) as db:
                        self.assertTrue(
                            pipeline_repo.try_repository_lock(db, REPOSITORY)
                        )
                        self.assertTrue(pipeline_repo.try_worker_slot(db))
                finally:
                    if holder.poll() is None:
                        holder.kill()
                        holder.wait(timeout=10)
                    holder.stdout.close()
                    holder.stdin.close()

    def test_cooldown_is_shared_and_only_extended(self):
        with connect(autocommit=True) as db:
            db.execute("UPDATE pipeline.github_rate_limit SET retry_at = now()")
            self.assertEqual(pipeline_repo.github_cooldown(db), 0)

            pipeline_repo.extend_github_cooldown(db, 30)
            self.assertGreater(pipeline_repo.github_cooldown(db), 25)
            pipeline_repo.extend_github_cooldown(db, 1)
            self.assertGreater(pipeline_repo.github_cooldown(db), 25)

            db.execute("UPDATE pipeline.github_rate_limit SET retry_at = now()")

    def test_rate_limit_wait_uses_and_extends_shared_cooldown(self):
        failure = Mock(status_code=429, headers={"Retry-After": "2"})
        success = Mock(status_code=200)
        cooldown = Mock(wait=Mock(return_value=True))
        with (
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get") as get,
            patch("app.ingestion.github.save_response"),
            patch("app.ingestion.github.time.sleep") as wait,
        ):
            get.side_effect = [failure, success]
            fetch("task", REPOSITORY, ENDPOINT, {}, max_attempts=2, cooldown=cooldown)

        cooldown.wait.assert_called_once_with(3700)
        cooldown.extend.assert_called_once_with(2.0)
        wait.assert_called_once_with(2.0)

    def test_exhausted_cooldown_fails_before_requesting(self):
        cooldown = Mock(wait=Mock(return_value=False))
        with (
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get") as get,
            self.assertRaisesRegex(GitHubError, "safety bound"),
        ):
            fetch("task", REPOSITORY, ENDPOINT, {}, cooldown=cooldown)
        get.assert_not_called()

    def test_cooldown_blocks_the_request_until_the_deadline_passes(self):
        with connect(autocommit=True) as db:
            db.execute("UPDATE pipeline.github_rate_limit SET retry_at = now()")
            pipeline_repo.extend_github_cooldown(db, 1)

        started = time.monotonic()
        self.assertTrue(GitHubCooldown().wait(30))
        self.assertGreaterEqual(time.monotonic() - started, 0.9)

        with connect(autocommit=True) as db:
            self.assertEqual(pipeline_repo.github_cooldown(db), 0)
            pipeline_repo.extend_github_cooldown(db, 5)

        self.assertFalse(GitHubCooldown().wait(0.1))
        with connect(autocommit=True) as db:
            db.execute("UPDATE pipeline.github_rate_limit SET retry_at = now()")
