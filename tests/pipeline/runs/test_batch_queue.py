import unittest
from threading import Barrier, Lock
from unittest.mock import patch
from uuid import uuid4

from app.api.bootstrap import provision_reader
from app.api.main import create_app
from app.database import batch_reads, batches, sources
from app.database.connection import connect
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
            progress("ingest_issues page=2")
            state = client.get(updates).json
            self.assertEqual(state["batch"]["running"], 1)
            self.assertEqual(
                [row["message"] for row in state["logs"]], ["ingest_issues page=2"]
            )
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
                len(batch_reads.batch_logs(db, batch_id, after=0, limit=100)), 2
            )
            self.assertEqual(
                batch_reads.batch_jobs(db, batch_id, limit=50, offset=0)[0]["error"],
                "HTTP 401",
            )

    def test_caps_worker_pool_and_recovers_only_unfinished_jobs(self):
        batch_id = uuid4()
        names = [f"batch-fixture/repo-{index}" for index in range(7)]
        with connect() as db:
            batches.insert_batch(db, batch_id, names, None, 5, 600)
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
