import csv
import io
import re
import unittest
from datetime import UTC, date, datetime
from html import unescape
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from app.database import batches, pipeline, sources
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
                "/dashboard/dataset?page=0",
                "/dashboard/dataset?page=-1",
                "/dashboard/dataset?page=",
                "/dashboard/dataset?page=9999999999",
                "/dashboard/dataset?page=1&page=2",
                "/dashboard/dataset.csv",
                f"/dashboard/dataset.csv?version={uuid4()}&page=2",
                f"/dashboard/dataset.csv?version={uuid4()}&limit=1",
            )
            for path in paths:
                with self.subTest(path=path):
                    self.assertEqual(client.get(path).status_code, 400)
            denied = client.post("/dashboard")
            self.assertEqual(denied.status_code, 405)
            self.assertIn("GET", denied.headers["Allow"])
            db.assert_not_called()

    def test_pagination_and_csv_keep_resolved_version_and_filters(self):
        client = _client()
        repository = "Fixture/Repo"
        anchor = {
            "dataset_version_id": uuid4(),
            "repository": repository,
            "built_at": datetime(2023, 1, 1, tzinfo=UTC),
            "transform_version": "test",
        }
        earlier = {**anchor, "dataset_version_id": uuid4()}
        rows = [
            {
                "month": date(2023, 1, 1),
                "repo": repository,
                "churn": index,
                "next_month_bug_labeled_issues": None,
                "outcome_month": None,
            }
            for index in range(51)
        ]
        db = "app.api.dashboard."
        with (
            patch(db + "connect"),
            patch(db + "dashboard_exports.dataset_repositories", return_value=[anchor]),
            patch(db + "dataset_reads.list_versions", return_value=[anchor, earlier]),
            patch(db + "dataset_reads.read_version", return_value=anchor),
            patch(
                db + "dashboard_exports.read_export",
                side_effect=[rows, rows[-1:], rows, []],
            ) as read,
        ):
            path = "/dashboard/dataset?repo=Fixture/Repo&from=2023-01&to=2023-12"
            first = client.get(path).get_data(as_text=True)
            self.assertIn("Halaman 1 · Baris 1–50", first)
            self.assertEqual(first.count("<form "), 1)
            self.assertNotIn('name="version"', first)
            self.assertNotIn("Versi lama ditampilkan", first)
            self.assertIn("Riwayat versi", first)
            self.assertNotIn('rel="prev"', first)
            next_url = unescape(re.search(r'href="([^"]+)" rel="next"', first)[1])
            query = parse_qs(urlsplit(next_url).query)
            expected = {
                "repo": [repository],
                "version": [str(anchor["dataset_version_id"])],
                "from": ["2023-01"],
                "to": ["2023-12"],
            }
            self.assertEqual(query, {**expected, "page": ["2"]})

            history_url = unescape(
                re.search(
                    rf'href="([^"]+version={earlier["dataset_version_id"]}[^"]*)"',
                    first,
                )[1]
            )
            self.assertEqual(
                parse_qs(urlsplit(history_url).query),
                {**expected, "version": [str(earlier["dataset_version_id"])]},
            )
            second = client.get(next_url).get_data(as_text=True)
            self.assertIn("Halaman 2 · Baris 51–51", second)
            self.assertIn(f"<option selected>{repository}</option>", second)
            self.assertIn('type="month" value="2023-01"', second)
            self.assertIn('type="month" value="2023-12"', second)
            self.assertIn('rel="prev"', second)
            self.assertNotIn('rel="next"', second)
            export_url = unescape(re.search(r'href="([^"]+)">Unduh CSV', second)[1])
            self.assertEqual(parse_qs(urlsplit(export_url).query), expected)
            self.assertEqual(
                len(client.get(export_url).get_data(as_text=True).splitlines()), 52
            )
            self.assertEqual(
                client.get(next_url.replace("page=2", "page=3")).status_code, 404
            )
            dates = {"start": date(2023, 1, 1), "end": date(2023, 12, 1)}
            self.assertEqual(
                [call.kwargs for call in read.call_args_list],
                [
                    {**dates, "limit": 51, "offset": 0},
                    {**dates, "limit": 51, "offset": 50},
                    dates,
                    {**dates, "limit": 51, "offset": 100},
                ],
            )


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

    def test_completed_reviews_do_not_mark_pipeline_or_dataset_ready(self):
        path = fixture.prepare_repository(self)
        initial = fixture.ingest("initial", [])
        repo = "Fixture/Status"
        batch, review = uuid4(), uuid4()
        with connect() as db:
            sources.activate_source(db, 772099, repo)
            study = pipeline.get_run(db, initial)["study_id"]
            pipeline.insert_run(db, str(review), study, "reviews", {"repository": repo})
            pipeline.set_run_status(db, review, "completed")
            batches.insert_batch(db, batch, [(repo, None)], 1, 600)
            batches.start_job(db, batch, 1)
        self.addCleanup(_finish_fixture_job, batch)
        client = _client()
        url = f"/dashboard?repo={repo}"
        running = client.get(url).get_data(as_text=True)
        self.assertIn("Pipeline: Berjalan", running)
        self.assertIn("Dataset: Belum tersedia", running)
        self.assertIn("Review PR · Selesai", running)
        self.assertIn(f'href="/dashboard/runs/{batch}"', running)
        self.assertNotIn("Buka dataset", running)

        version_id = _add_dataset(_build(path)["dataset_version_id"], repo)
        saved = client.get(url).get_data(as_text=True)
        self.assertIn("Pipeline: Berjalan", saved)
        self.assertIn("Dataset: Tersedia", saved)
        link = unescape(re.search(r'href="([^"]+)">Buka dataset', saved)[1])
        self.assertEqual(
            parse_qs(urlsplit(link).query),
            {"repo": [repo], "version": [str(version_id)]},
        )
        self.assertEqual(client.get(link).status_code, 200)
        _finish_fixture_job(batch)
        self.assertIn("Pipeline: Selesai", client.get(url).get_data(as_text=True))

    def test_all_repositories_export_is_frozen_unpaginated_and_filtered(self):
        path = fixture.prepare_repository(self)
        fixture.ingest("initial", [])
        first = _build(path, (_coverage("2023-02-01", []),))
        anchor = first["dataset_version_id"]
        second = _add_dataset(anchor, "Fixture/Other")
        client = _client()
        page = client.get(f"/dashboard/dataset?version={anchor}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Halaman 1 · Baris 1–50".encode(), page.data)
        self.assertIn(b"Versi dataset", page.data)
        self.assertIn(b"2 repositori", page.data)
        self.assertNotIn(b'name="version"', page.data)
        legacy_page = client.get(f"/dashboard/dataset?version={second}")
        self.assertEqual(legacy_page.status_code, 200)
        self.assertIn(b"Versi lama ditampilkan", legacy_page.data)
        self.assertIn(b"1 repositori", legacy_page.data)
        page_two = client.get(f"/dashboard/dataset?version={anchor}&page=2")
        self.assertEqual(page_two.status_code, 200)
        self.assertIn("Halaman 2 · Baris 51–72".encode(), page_two.data)
        self.assertEqual(
            client.get(f"/dashboard/dataset?version={anchor}&page=3").status_code, 404
        )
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


def _finish_fixture_job(batch):
    with connect() as db:
        batches.finish_job(db, batch, 1, {"status": "completed"}, None)
        batches.finish_batch(db, batch)


def _csv_rows(client, version, query=""):
    response = client.get(f"/dashboard/dataset.csv?version={version}{query}")
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.headers["Content-Disposition"].startswith("attachment;")
    return list(csv.DictReader(io.StringIO(response.get_data(as_text=True))))


def _add_dataset(anchor, repo):
    version = uuid4()
    with connect() as db:
        db.execute(
            """
            INSERT INTO analytics.dataset_versions (id, study_id, transform_version, built_at, input_manifest)
            SELECT %s, study_id, transform_version, built_at - INTERVAL '1 second',
                   input_manifest || jsonb_build_object('repository', %s::text)
            FROM analytics.dataset_versions WHERE id = %s
            """,
            (version, repo, anchor),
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
