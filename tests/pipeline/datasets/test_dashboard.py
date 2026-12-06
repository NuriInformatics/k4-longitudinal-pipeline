import csv
import io
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.database import pipeline
from app.database.connection import connect
from tests.pipeline.datasets import dataset_support as fixture
from tests.pipeline.datasets.test_read_api import (
    _build,
    _client,
    _coverage,
    requires_flask,
)
from tests.pipeline.support import prepare_test_database, requires_postgres


@requires_flask
class DashboardValidationTests(unittest.TestCase):
    def test_reject_invalid_requests_before_connecting(self):
        client = _client()
        with patch("app.api.dashboard.connect") as db:
            paths = (
                "/dashboard?repo=bad",
                "/dashboard?repo=a/b&repo=a/b",
                "/dashboard/dataset?version=bad",
                "/dashboard/dataset?from=2025-12&to=2025-01",
                "/dashboard/dataset.csv",
                f"/dashboard/dataset.csv?version={uuid4()}&limit=1",
            )
            for path in paths:
                with self.subTest(path=path):
                    self.assertEqual(client.get(path).status_code, 400)
            denied = client.post("/dashboard")
            self.assertEqual(denied.status_code, 405)
            self.assertIn("GET", denied.headers["Allow"])
            db.assert_not_called()


@requires_flask
@requires_postgres
class DashboardDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def test_worker_and_failures_are_scoped_to_the_repo(self):
        fixture.prepare_repository(self)
        run = fixture.ingest("initial", [])
        with connect() as db:
            pipeline.set_run_status(db, run, "failed")
            task = pipeline.list_tasks(db, run)[0]
            pipeline.set_task_status(db, task["id"], "failed", error="ReadTimeout")
        client = _client()
        url = f"/dashboard?repo={fixture.REPOSITORY}"
        with connect(autocommit=True) as lock:
            self.assertTrue(pipeline.try_repository_lock(lock, fixture.REPOSITORY))
            self.assertIn(b"Lock repo aktif tanpa slot GitHub", client.get(url).data)
            self.assertTrue(pipeline.try_worker_slot(lock))
            active = client.get(url)
            self.assertEqual(active.status_code, 200)
            self.assertIn(b"Slot 1 aktif", active.data)
            self.assertIn(b"ReadTimeout", active.data)
        with connect() as db:
            pipeline.set_task_status(
                db, task["id"], "failed", error="secret-test-value"
            )
        idle = client.get(url)
        self.assertIn(b"Tidak aktif untuk repo ini", idle.data)
        self.assertNotIn(b"secret-test-value", idle.data)

    def test_all_repositories_export_is_frozen_unpaginated_and_filtered(self):
        path = fixture.prepare_repository(self)
        fixture.ingest("initial", [])
        first = _build(path, (_coverage("2023-02-01", []),))
        anchor = first["dataset_version_id"]
        second = _add_dataset(anchor)
        client = _client()
        page = client.get(f"/dashboard/dataset?version={anchor}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"50 baris pertama", page.data)
        rows = _csv_rows(client, anchor)
        self.assertEqual(len(rows), 72)
        self.assertEqual(
            {row["repo"] for row in rows}, {fixture.REPOSITORY, "Fixture/Other"}
        )
        self.assertEqual(
            {row["dataset_version_id"] for row in rows}, {str(anchor), str(second)}
        )
        older = _csv_rows(client, second)
        self.assertEqual(len(older), 36)
        self.assertEqual({row["repo"] for row in older}, {"Fixture/Other"})
        january = {
            row["repo"]: row
            for row in _csv_rows(client, anchor, "&from=2023-01&to=2023-01")
        }
        self.assertEqual(len(january), 2)
        self.assertEqual(
            january[fixture.REPOSITORY]["next_month_bug_labeled_issues"], "0"
        )
        self.assertEqual(january["Fixture/Other"]["next_month_bug_labeled_issues"], "")
        elysia = january[fixture.REPOSITORY]
        self.assertEqual(elysia["commit_sha"], first["input_manifest"]["tip_sha"])
        self.assertEqual(elysia["loc"], "0")
        self.assertEqual(elysia["complexity_mean"], "")
        self.assertIn("observed_pulls_opened", elysia)
        self.assertIn("commits", elysia)
        self.assertEqual(
            _csv_rows(client, second, "&repo=Fixture/Other")[0]["repo"], "Fixture/Other"
        )
        self.assertEqual(
            client.get(
                f"/dashboard/dataset.csv?version={second}&repo={fixture.REPOSITORY}"
            ).status_code,
            404,
        )


def _csv_rows(client, version, query=""):
    response = client.get(f"/dashboard/dataset.csv?version={version}{query}")
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.headers["Content-Disposition"].startswith("attachment;")
    return list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))


def _add_dataset(anchor):
    version = uuid4()
    with connect() as db:
        db.execute(
            """
            INSERT INTO analytics.dataset_versions (id, study_id, transform_version, built_at, input_manifest)
            SELECT %s, study_id, transform_version, built_at - INTERVAL '1 second',
                   input_manifest || '{"repository": "Fixture/Other"}'::jsonb
            FROM analytics.dataset_versions WHERE id = %s
            """,
            (version, anchor),
        )
        db.execute(
            """
            INSERT INTO analytics.snapshots (dataset_version_id, repository_id, month, status, selection_rule)
            SELECT %s, repository_id, month, 'no_eligible_commit', selection_rule
            FROM analytics.snapshots WHERE dataset_version_id = %s
            """,
            (version, anchor),
        )
        db.execute("REFRESH MATERIALIZED VIEW analytics.repository_month_features")
    return version
