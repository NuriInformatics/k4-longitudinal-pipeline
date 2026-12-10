import unittest
from datetime import UTC, datetime
from unittest.mock import patch
from uuid import UUID

import psycopg

from app.api.main import create_app

_BATCH_ID = UUID("aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb")
_PATH = f"/dashboard/runs/{_BATCH_ID}"
_NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
_BATCH = {
    "id": _BATCH_ID,
    "submitted_at": _NOW,
    "started_at": _NOW,
    "finished_at": None,
    "workers": 2,
    "retry_seconds": 30,
    "total": 3,
    "queued": 0,
    "running": 1,
    "completed": 1,
    "failed": 1,
}
_JOB = {"position": 1, "repository": "<example>", "status": "running"}
_LOG = {
    "id": "9007199254740993",
    "position": 1,
    "repository": "<example>",
    "logged_at": _NOW,
    "message": "<example> is literal text",
}


class BatchDashboardTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app().test_client()
        self.connect = self.enterContext(patch("app.api.dashboard.connect"))
        self.db = self.connect.return_value.__enter__.return_value
        self.reads = self.enterContext(patch("app.api.dashboard.batch_reads"))
        self.reads.recent_batches.return_value = [_BATCH]
        self.reads.batch_summary.return_value = _BATCH
        self.reads.batch_jobs.return_value = [_JOB]
        self.reads.batch_logs.return_value = [_LOG]

    def test_history_and_empty_state(self):
        history = self.client.get("/dashboard/runs")
        self.assertEqual(history.status_code, 200)
        self.assertIn(_PATH, history.text)
        self.assertIn("2/3 repositori diproses", history.text)
        self.assertNotIn("script-src", history.headers["Content-Security-Policy"])
        self.assertTrue(self.db.read_only)
        self.reads.recent_batches.assert_called_once_with(self.db, limit=51, offset=0)
        self.reads.recent_batches.return_value = []
        self.assertIn("Belum ada run", self.client.get("/dashboard/runs").text)

    def test_detail_escapes_text_and_scopes_csp(self):
        detail = self.client.get(_PATH)
        self.assertEqual(detail.status_code, 200)
        self.assertIn("&lt;example&gt; is literal text", detail.text)
        self.assertNotIn("<example>", detail.text)
        self.assertIn('data-after="9007199254740993"', detail.text)
        self.assertIn('data-done="no"', detail.text)
        self.assertIn(
            "script-src 'self'; connect-src 'self'",
            detail.headers["Content-Security-Policy"],
        )
        self.assertEqual(detail.headers["Cache-Control"], "no-store")
        script = self.client.get("/static/batch-run.js")
        self.assertEqual(script.status_code, 200)
        script.close()
        self.assertEqual(self.client.post(_PATH).status_code, 405)
        self.assertTrue(self.db.read_only)
        self.assertEqual(
            self.db.isolation_level, psycopg.IsolationLevel.REPEATABLE_READ
        )

    def test_terminal_detail_and_multiselect(self):
        self.reads.batch_summary.return_value = {**_BATCH, "finished_at": _NOW}
        self.reads.latest_log_id.return_value = _LOG["id"]
        detail = self.client.get(f"{_PATH}?page=2&kind=completed&kind=failed")
        self.assertEqual(detail.status_code, 200)
        self.assertIn('data-done="yes"', detail.text)
        self.assertIn('data-limit="200"', detail.text)
        self.assertIn('value="completed" checked', detail.text)
        self.assertIn('value="failed" checked', detail.text)
        self.assertNotIn('value="progress" checked', detail.text)
        self.assertIn("kind=completed&amp;kind=failed", detail.text)
        self.assertIn("Batch selesai. Log tidak lagi diperbarui.", detail.text)
        self.reads.batch_logs.assert_called_once_with(
            self.db, _BATCH_ID, after=0, limit=200, kinds=["completed", "failed"]
        )
        self.reads.batch_jobs.assert_called_once_with(
            self.db, _BATCH_ID, limit=50, offset=50
        )

    def test_filtered_updates_advance_cursor_past_unmatched_logs(self):
        cursor = int(_LOG["id"])
        self.reads.batch_logs.return_value = []
        self.reads.latest_log_id.return_value = str(cursor + 1)
        response = self.client.get(f"{_PATH}/updates?after={cursor}&kind=failed")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json["logs"], [])
        self.assertEqual(response.json["after"], str(cursor + 1))
        self.reads.batch_logs.assert_called_once_with(
            self.db, _BATCH_ID, after=cursor, limit=200, kinds=["failed"]
        )
        self.reads.latest_log_id.return_value = str(cursor - 1)
        state = self.client.get(f"{_PATH}/updates?after={cursor}&kind=failed").json
        self.assertEqual(state["after"], str(cursor))

    def test_invalid_inputs_do_not_query_the_database(self):
        for query in (
            "after=-1",
            "after=1&after=2",
            "after=9223372036854775808",
            "page=0",
            "limit=1000",
            "after=٢",
            "kind=timeout",
            "kind=failed&kind=failed",
        ):
            with self.subTest(query=query):
                response = self.client.get(f"{_PATH}/updates?{query}")
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.is_json)
        self.assertEqual(self.client.get("/dashboard/runs/invalid").status_code, 404)
        self.connect.assert_not_called()

    def test_unknown_batch_and_database_error_formats(self):
        self.reads.batch_summary.return_value = None
        detail = self.client.get(_PATH)
        self.assertEqual(detail.status_code, 404)
        self.assertTrue(detail.mimetype == "text/html")
        self.assertEqual(self.client.get(f"{_PATH}/updates").status_code, 404)
        self.reads.batch_summary.side_effect = psycopg.OperationalError(
            "private detail"
        )
        response = self.client.get(f"{_PATH}/updates")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private detail", response.text)
