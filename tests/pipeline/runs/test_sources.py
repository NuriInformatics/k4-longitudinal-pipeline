import io
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from app.config import load_study
from app.database import pipeline as pipeline_db
from app.database import sources as source_db
from app.database.connection import connect
from app.helpers import env
from app.ingestion.transport.github_retry import GitHubError
from app.pipeline import sources
from app.pipeline.cli.main import main
from app.pipeline.runs.runner import execute
from app.pipeline.runs.runs import create_run, status
from app.pipeline.studies import store_study
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    register_fixture,
    requires_postgres,
    response,
)


@requires_postgres
class SourceRegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}))
        self.enterContext(patch("app.pipeline.cli.main.load_environment"))

    def test_bulk_validates_before_writing_and_is_case_insensitive(self):
        names = ["fixture/bulk-a", "FIXTURE/BULK-A", "fixture/bulk-b"]
        first = _metadata(90001, "Fixture/Bulk-A")
        second = _metadata(90002, "Fixture/Bulk-B")
        with patch("requests.Session.get") as get:
            with self.assertRaises(sources.SourceError):
                sources.add_sources([names[0], "https://github.com/fixture/invalid"])
            get.assert_not_called()

            get.side_effect = [response(first), response(second | {"private": True})]
            with self.assertRaisesRegex(GitHubError, "repo publik"):
                sources.add_sources(names)
            self.assertFalse(_is_registered(names[0]))

            get.side_effect = [response(first), response(second)]
            code, rows, _ = _cli("add", "--repo", *names)
            self.assertEqual(code, 0)
            self.assertEqual(
                [row["full_name"] for row in rows], ["Fixture/Bulk-A", "Fixture/Bulk-B"]
            )
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
            self.assertEqual(sources.list_runs(names[0]), [])

            get.side_effect = [response(first), response(second)]
            self.assertEqual(sources.add_sources(names), rows)

    def test_database_conflict_rolls_back_earlier_registration(self):
        register_fixture(90004, "fixture/collision-b")
        names = ["fixture/collision-a", "fixture/collision-b"]
        pages = [
            response(_metadata(90003, names[0])),
            response(_metadata(90005, names[1])),
        ]
        with (
            patch("requests.Session.get", side_effect=pages),
            self.assertRaisesRegex(sources.SourceError, "bentrok"),
        ):
            sources.add_sources(names)
        self.assertFalse(_is_registered(names[0]))

    def test_remove_blocks_open_runs_then_retains_history_and_allows_reactivation(self):
        repository = "fixture/lifecycle"
        with self.assertRaisesRegex(sources.SourceError, "sumber tidak aktif"):
            create_run(repository)
        register_fixture(90006, repository)
        run_id = create_run(repository.upper())
        for state in ("pending", "running", "paused", "failed"):
            with self.subTest(state=state):
                with connect() as db:
                    pipeline_db.set_run_status(db, run_id, state)
                code, _, error = _cli("remove", "--repo", repository)
                self.assertEqual(code, 1)
                self.assertIn(f"{run_id} ({state})", error)
        with connect() as db:
            pipeline_db.set_run_status(db, run_id, "completed")
        self.assertFalse(_cli("remove", "--repo", repository)[1]["active"])
        code, runs, _ = _cli("runs", "--repo", repository.upper())
        self.assertEqual(code, 0)
        self.assertEqual(
            [(row["id"], row["status"]) for row in runs], [(run_id, "completed")]
        )
        self.assertIn(
            repository,
            {row["full_name"] for row in _cli("list")[1] if not row["active"]},
        )
        with self.assertRaises(sources.SourceError):
            create_run(repository)
        with patch(
            "requests.Session.get", return_value=response(_metadata(90006, repository))
        ):
            self.assertTrue(sources.add_sources([repository])[0]["active"])
        new_run = create_run(repository)
        self.assertEqual(status(new_run)["study_id"], status(run_id)["study_id"])
        self.assertEqual(
            [str(row["id"]) for row in sources.list_runs(repository)], [new_run, run_id]
        )

    def test_existing_study_and_incremental_baseline_survive_registration(self):
        repository = "Fixture/Legacy-Baseline"
        study = load_study().model_copy(
            update={"title": self.id(), "repositories": [repository]}
        )
        old_run = str(uuid4())
        started_at = datetime(2025, 12, 1, tzinfo=UTC)
        with connect() as db:
            study_id = store_study(db, study)
            pipeline_db.insert_run(
                db, old_run, study_id, "initial", {"repository": repository}
            )
            task_id = str(uuid4())
            pipeline_db.insert_task(db, task_id, old_run, repository, "issues")
            pipeline_db.set_task_status(db, task_id, "completed")
            pipeline_db.set_run_status(db, old_run, "paused")
            db.execute(
                "UPDATE pipeline.runs SET started_at = %s WHERE id = %s",
                (started_at, old_run),
            )
        self.assertEqual(_cli("runs", "--repo", repository)[1][0]["id"], old_run)
        self.assertEqual(execute(old_run)["status"], "completed")
        register_fixture(90011, repository)
        with patch("app.pipeline.runs.runs.load_study", return_value=study):
            run = status(create_run(repository.upper(), mode="incremental"))
        self.assertEqual(run["study_id"], study_id)
        self.assertEqual(
            run["configuration"]["issues_since"],
            (started_at - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )

    def test_repository_identity_change_is_rejected_before_integration(self):
        repository = "fixture/identity-change"
        register_fixture(90007, repository)
        run_id = create_run(repository)
        with (
            patch(
                "requests.Session.get",
                return_value=response(_metadata(90008, repository)),
            ) as get,
            self.assertRaisesRegex(GitHubError, "registered public source"),
        ):
            execute(run_id)
        get.assert_called_once()
        self.assertEqual(status(run_id)["status"], "failed")
        with connect() as db:
            self.assertEqual(
                db.execute(
                    "SELECT processing_status FROM raw.api_responses WHERE repository = %s",
                    (repository,),
                ).fetchone()["processing_status"],
                "rejected",
            )
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM operational.repositories WHERE id = %s", (90008,)
                ).fetchone()
            )

    def test_create_and_remove_serialize_in_both_orders(self):
        self._assert_serialized(
            "fixture/create-first",
            90009,
            create_run,
            sources.remove_source,
            "masih terbuka",
        )
        self._assert_serialized(
            "fixture/remove-first",
            90010,
            sources.remove_source,
            create_run,
            "sumber tidak aktif",
        )

    def _assert_serialized(self, repository, github_id, first, second, message):
        register_fixture(github_id, repository)
        lock_acquired = Event()
        release = Event()
        second_entered = Event()
        lookup = source_db.source_by_name

        def hold_first_lock(db, name):
            if lock_acquired.is_set():
                second_entered.set()
                return lookup(db, name)
            result = lookup(db, name)
            lock_acquired.set()
            if not release.wait(5):
                raise AssertionError("Test did not release the first transaction")
            return result

        with (
            patch.object(source_db, "source_by_name", side_effect=hold_first_lock),
            ThreadPoolExecutor(2) as pool,
        ):
            started = pool.submit(first, repository)
            try:
                self.assertTrue(lock_acquired.wait(5))
                concurrent = pool.submit(second, repository.upper())
                self.assertTrue(second_entered.wait(5))
                self.assertFalse(concurrent.done())
            finally:
                release.set()
            started.result(timeout=5)
            with self.assertRaisesRegex(sources.SourceError, message):
                concurrent.result(timeout=5)


def _metadata(github_id, repository):
    return {"id": github_id, "full_name": repository, "private": False}


def _is_registered(repository):
    with connect() as db:
        return source_db.source_by_name(db, repository) is not None


def _cli(*args):
    output = io.StringIO()
    error = io.StringIO()
    with redirect_stdout(output), redirect_stderr(error):
        code = main(list(args))
    return code, json.loads(output.getvalue()) if code == 0 else None, error.getvalue()
