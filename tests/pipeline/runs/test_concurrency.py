import signal
import subprocess
import sys
import time
import unittest
from contextlib import ExitStack
from select import select
from unittest.mock import Mock, patch

from app.database import pipeline as pipeline_repo
from app.database.connection import connect
from app.helpers import constants
from app.helpers.retry import RetryBudgetExhausted
from app.ingestion.transport.rate_limit import GitHubCooldown
from app.pipeline.runs import runner
from tests.pipeline.support import prepare_test_database, requires_postgres

REPOSITORY = "owner/sample"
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

    def test_five_worker_slots_are_available_and_a_sixth_is_rejected(self):
        with ExitStack() as stack:
            for _ in range(5):
                db = stack.enter_context(connect(autocommit=True))
                self.assertTrue(pipeline_repo.try_worker_slot(db))
            db = stack.enter_context(connect(autocommit=True))
            self.assertFalse(pipeline_repo.try_worker_slot(db))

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
            with self.subTest(signal=signum.name), ExitStack() as stack:
                for _ in range(4):
                    other = stack.enter_context(connect(autocommit=True))
                    self.assertTrue(pipeline_repo.try_worker_slot(other))
                with subprocess.Popen(
                    [sys.executable, "-c", HOLD_LOCKS, REPOSITORY],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                ) as holder:
                    try:
                        ready, _, _ = select([holder.stdout], [], [], 10)
                        self.assertTrue(ready, "Lock holder did not report readiness")
                        self.assertEqual(holder.stdout.read1(64), b"locked\n")

                        with connect(autocommit=True) as db:
                            self.assertFalse(
                                pipeline_repo.try_repository_lock(db, REPOSITORY)
                            )
                            self.assertFalse(pipeline_repo.try_worker_slot(db))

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

    def test_job_waits_for_old_worker_slots_without_holding_its_repository_lock(self):
        progress = Mock()
        with ExitStack() as old_workers:
            for _ in range(constants.WORKER_SLOTS):
                db = old_workers.enter_context(connect(autocommit=True))
                self.assertTrue(pipeline_repo.try_worker_slot(db))

            def release_old_slots(_):
                with connect(autocommit=True) as auditor:
                    self.assertTrue(
                        pipeline_repo.try_repository_lock(auditor, REPOSITORY)
                    )
                old_workers.close()

            with (
                patch.object(runner, "sleep", side_effect=release_old_slots) as pause,
                runner.repository_session(
                    REPOSITORY, worker=True, wait_seconds=10, progress=progress
                ) as db,
            ):
                self.assertFalse(db.closed)
            pause.assert_called_once()
        progress.assert_called_once_with(constants.WORKER_WAIT_STAGE, resource="slot")

    def test_repository_wait_is_bounded(self):
        progress = Mock()
        with (
            connect(autocommit=True) as holder,
            patch("app.helpers.retry.monotonic", side_effect=[0, 0, 1]),
            patch.object(runner, "sleep") as pause,
        ):
            self.assertTrue(pipeline_repo.try_repository_lock(holder, REPOSITORY))
            with (
                self.assertRaisesRegex(RetryBudgetExhausted, "Lock repositori"),
                runner.repository_session(
                    REPOSITORY, worker=True, wait_seconds=1, progress=progress
                ),
            ):
                self.fail("Repository lock was not released by its owner")
            pause.assert_called_once_with(1)
        progress.assert_called_once_with(
            constants.WORKER_WAIT_STAGE, resource="repository"
        )

    def test_cooldown_is_shared_and_only_extended(self):
        self.addCleanup(_reset_cooldown)
        with connect(autocommit=True) as writer, connect(autocommit=True) as reader:
            self.assertEqual(pipeline_repo.github_cooldown(reader), 0)

            pipeline_repo.extend_github_cooldown(writer, 30)
            self.assertGreater(pipeline_repo.github_cooldown(reader), 25)
            pipeline_repo.extend_github_cooldown(writer, 1)
            self.assertGreater(pipeline_repo.github_cooldown(reader), 25)

    def test_cooldown_waits_for_deadline_within_budget(self):
        self.addCleanup(_reset_cooldown)
        cooldown = GitHubCooldown()
        started = time.monotonic()
        cooldown.extend(1)
        self.assertTrue(cooldown.wait(30))
        self.assertGreaterEqual(time.monotonic() - started, 0.9)

        with connect(autocommit=True) as db:
            self.assertEqual(pipeline_repo.github_cooldown(db), 0)
        cooldown.extend(5)
        self.assertFalse(cooldown.wait(0.1))


def _reset_cooldown() -> None:
    with connect() as db:
        db.execute("UPDATE pipeline.github_rate_limit SET retry_at = now()")
