import unittest
from threading import Barrier, Lock
from unittest.mock import patch
from uuid import uuid4

from app.api.bootstrap import provision_reader
from app.api.main import create_app
from app.database import batch_reads, batches, sources
from app.database.connection import connect
from app.helpers import constants
from app.pipeline.runs import batch, dispatcher
from app.pipeline.sources import SourceError, remove_source
from tests.pipeline.support import prepare_test_database, requires_postgres


@requires_postgres
class BatchQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def test_submission_persists_and_background_logs_are_queryable(self):
        with connect() as db:
            sources.activate_source(db, 772000, "batch-fixture/active")
            sources.activate_source(db, 772001, "batch-fixture/inactive")
            sources.deactivate_source(db, 772001)
            names = sources.active_names_for_batch(db)
            self.assertIn("batch-fixture/active", names)
            self.assertNotIn("batch-fixture/inactive", names)
        receipt = batch.submit_batch("batch-fixture/active", None, 5, 600)
        batch_id = receipt["batch_id"]
        self.assertEqual(
            (receipt["status"], receipt["repositories"], receipt["workers"]),
            ("queued", 1, 1),
        )
        self.assertIn(f"/dashboard/runs/{batch_id}", receipt["dashboard_url"])
        with self.assertRaisesRegex(SourceError, "masih dalam antrean"):
            batch.submit_batch("batch-fixture/active", None, 5, 600)
        with self.assertRaisesRegex(SourceError, "masih terbuka"):
            remove_source("batch-fixture/active")
        client = create_app().test_client()
        updates = f"/dashboard/runs/{batch_id}/updates"
        self.assertEqual(client.get(updates).json["batch"]["queued"], 1)
        with connect() as db:
            scheduled = batches.next_batch(db)
        self.assertEqual(scheduled["id"], batch_id)

        def job(*args, progress):
            progress(f"{constants.WORKER_WAIT_STAGE} resource=slot")
            progress(f"still running ({constants.WORKER_WAIT_STAGE})")
            state = client.get(updates).json
            self.assertEqual(state["batch"]["running"], 1)
            self.assertEqual(state["jobs"][0]["status_label"], "Menunggu slot worker")
            progress("ingest_issues page=2")
            state = client.get(updates).json
            self.assertEqual(state["jobs"][0]["status_label"], "Berjalan")
            self.assertEqual(state["logs"][-1]["message"], "ingest_issues page=2")
            return {"status": "failed", "stage": "ingest_issues", "error": "HTTP 401"}

        with patch.object(dispatcher, "run_job", side_effect=job):
            dispatcher._dispatch(scheduled)
        state = client.get(updates).json
        self.assertEqual(state["batch"]["failed"], 1)
        self.assertIsNotNone(state["batch"]["finished_at"])
        self.assertEqual(state["jobs"][0]["error"], "HTTP 401")
        self.assertEqual(
            state["logs"][-1]["message"], "failed (ingest_issues): HTTP 401"
        )
        self.assertEqual(
            client.get(updates, query_string={"after": state["after"]}).json["logs"], []
        )
        provision_reader("batch-reader-fixture-only")
        with connect() as db:
            db.execute("SET LOCAL ROLE k4_dashboard_reader")
            self.assertEqual(batch_reads.batch_summary(db, batch_id)["failed"], 1)
            self.assertEqual(
                len(batch_reads.batch_logs(db, batch_id, after=0, limit=100)), 4
            )
            self.assertEqual(
                batch_reads.batch_jobs(db, batch_id, limit=50, offset=0)[0]["error"],
                "HTTP 401",
            )

    def test_log_window_filters_before_limit_and_keeps_numeric_cursor_order(self):
        batch_id = uuid4()
        messages = [
            "completed (freeze_dataset)",
            "failed (study_pin): Shared rate-limit cooldown exceeds the safety bound",
            "failed (ingest_reviews): Retry budget of 600s exhausted: HTTP 403",
            "verify_issue_coverage month=2025-12-01 state=github_cooldown wait_seconds=24",
            f"{constants.WORKER_WAIT_STAGE} resource=slot",
            "ingest_reviews state=completed",
        ]
        with connect() as db:
            batches.insert_batch(db, batch_id, [("log-fixture/repo", None)], 1, 600)
            batches.start_job(db, batch_id, 1)
            for message in messages:
                batches.append_log(db, batch_id, 1, message)
            db.execute(
                """
                INSERT INTO pipeline.batch_logs (batch_id, position, message)
                SELECT %s, 1, 'ingest_reviews page=' || page
                FROM generate_series(1, 250) AS page
                """,
                (batch_id,),
            )
        client = create_app().test_client()
        path = f"/dashboard/runs/{batch_id}/updates"
        state = client.get(path).json
        self.assertEqual(
            [row["message"] for row in state["logs"]],
            [f"ingest_reviews page={page}" for page in range(51, 251)],
        )
        for kinds, expected in (
            ("kind=completed&kind=failed", messages[:2]),
            ("kind=retry_exhausted", messages[2:3]),
            ("kind=retry", messages[3:5]),
        ):
            with self.subTest(kinds=kinds):
                filtered = client.get(f"{path}?{kinds}").json
                self.assertEqual([row["message"] for row in filtered["logs"]], expected)
                self.assertEqual(filtered["after"], state["after"])
        with connect() as db:
            batches.append_log(db, batch_id, 1, "completed (freeze_dataset)")
            batches.finish_job(db, batch_id, 1, {"status": "completed"}, None)
            batches.finish_batch(db, batch_id)
        newer = client.get(f"{path}?kind=completed&after={state['after']}").json
        self.assertEqual([row["message"] for row in newer["logs"]], messages[:1])
        self.assertGreater(int(newer["after"]), int(state["after"]))

    def test_retry_preserves_history_and_skips_successful_repositories(self):
        old = uuid4()
        names = [f"retry-fixture/{name}" for name in ("done", "first", "second")]
        jobs = list(
            zip(names, [None, "refs/heads/first", "refs/tags/second"], strict=True)
        )
        with connect() as db:
            for github_id, name in enumerate(names, start=772010):
                sources.activate_source(db, github_id, name)
            batches.insert_batch(db, old, jobs, 3, 720)
            for position, status in enumerate(("completed", "failed", "failed"), 1):
                batches.start_job(db, old, position)
                batches.finish_job(db, old, position, {"status": status}, None)
        with self.assertRaisesRegex(SourceError, "masih berjalan"):
            batch.retry_batch(old)
        with connect() as db:
            batches.finish_batch(db, old)
        with self.assertRaisesRegex(SourceError, "Tidak ada job gagal"):
            batch.retry_batch(old, names[0])

        receipt = batch.retry_batch(old, names[1].upper())
        self.assertEqual(receipt["retry_of"], old)
        self.assertEqual(receipt["retry_budget_seconds"], 720)
        with self.assertRaisesRegex(SourceError, "masih dalam antrean"):
            batch.retry_batch(old)
        with connect() as db:
            retry_id = receipt["batch_id"]
            self.assertEqual(batches.queued_jobs(db, retry_id)[0]["ref"], jobs[1][1])
            batches.start_job(db, retry_id, 1)
            batches.finish_job(db, retry_id, 1, {"status": "completed"}, None)
            batches.finish_batch(db, retry_id)

        remaining = batch.retry_batch(old)
        with connect() as db:
            pending = batches.queued_jobs(db, remaining["batch_id"])
            self.assertEqual(
                [(job["repository"], job["ref"]) for job in pending], jobs[2:]
            )
            self.assertEqual(batch_reads.batch_summary(db, old)["failed"], 2)
            self.assertEqual(batch_reads.batch_summary(db, old)["completed"], 1)
            batches.start_job(db, remaining["batch_id"], 1)
            batches.finish_job(
                db, remaining["batch_id"], 1, {"status": "completed"}, None
            )
            batches.finish_batch(db, remaining["batch_id"])
        with self.assertRaisesRegex(SourceError, "Tidak ada job gagal"):
            batch.retry_batch(old)

    def test_caps_worker_pool_and_recovers_only_unfinished_jobs(self):
        batch_id = uuid4()
        names = [f"batch-fixture/repo-{index}" for index in range(7)]
        with connect() as db:
            batches.insert_batch(db, batch_id, [(name, None) for name in names], 5, 600)
            batches.start_job(db, batch_id, 1)
            batches.start_job(db, batch_id, 7)
            batches.finish_job(db, batch_id, 7, {"status": "completed"}, None)
            batches.requeue_interrupted(db)
            scheduled = batches.next_batch(db)
        self.assertEqual(scheduled["id"], batch_id)
        first_wave = Barrier(5, timeout=5)
        lock = Lock()
        active = peak = 0

        def job(name, ref, retry_seconds, *, progress):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                if name in names[:5]:
                    first_wave.wait()
                progress(f"processing {name}")
                return {
                    "status": "failed" if name == names[0] else "completed",
                    "stage": "fixture",
                }
            finally:
                with lock:
                    active -= 1

        with patch.object(dispatcher, "run_job", side_effect=job) as execute:
            dispatcher._dispatch(scheduled)
        self.assertEqual(peak, 5)
        self.assertEqual(
            {call.args[0] for call in execute.call_args_list}, set(names[:6])
        )
        with connect() as db:
            summary = batch_reads.batch_summary(db, batch_id)
            logs = batch_reads.batch_logs(db, batch_id, after=0, limit=100)
        self.assertEqual(
            (
                summary["completed"],
                summary["failed"],
                summary["running"],
                summary["queued"],
            ),
            (6, 1, 0, 0),
        )
        self.assertEqual(len(logs), 12)
        self.assertEqual(
            [int(log["id"]) for log in logs], sorted(int(log["id"]) for log in logs)
        )
