import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from app.config import Study
from app.database.connection import connect
from app.database.datasets import dashboard_exports, dataset_activity, dataset_reads
from app.pipeline.datasets.monthly_dataset import build_version
from tests.pipeline.datasets import dataset_support as fixture
from tests.pipeline.support import prepare_test_database, requires_postgres

_OTHER_REPO = "freeze-fixture/other"
_REPOS = {fixture.REPOSITORY: fixture.metadata()["id"], _OTHER_REPO: 772098}
_PLAN = {
    "ref": fixture.REF,
    "tip_sha": "a" * 40,
    "config_hash": "fixture",
    "analysis_config_sha256": "fixture",
    "git_version": "fixture",
    "source_scope_version": "fixture",
    "source_roots": [],
    "snapshots": [
        {"month": "2023-01-01", "commit_sha": None, "status": "no_eligible_commit"}
    ],
    "snapshot_metrics": {},
}


@requires_postgres
class FreezeConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def setUp(self):
        fixture.prepare_repository(self)
        run_id = fixture.ingest("initial", [])
        with connect() as db:
            study = db.execute(
                """
                SELECT study.id, study.definition FROM pipeline.runs AS run
                JOIN analytics.studies AS study ON study.id = run.study_id
                WHERE run.id = %s
                """,
                (run_id,),
            ).fetchone()
            self.study_id = study["id"]
            self.study = Study.model_validate(study["definition"])
            db.execute(
                """
                INSERT INTO operational.repositories (
                    id, full_name, owner, name, default_branch, created_at, observed_at,
                    source_response_id
                )
                SELECT %s, %s, 'freeze-fixture', 'other', default_branch, created_at,
                       observed_at, source_response_id
                FROM operational.repositories WHERE id = %s ON CONFLICT (id) DO NOTHING
                """,
                (
                    _REPOS[_OTHER_REPO],
                    _OTHER_REPO,
                    _REPOS[fixture.REPOSITORY],
                ),
            )

    def test_preparation_overlaps_and_published_cutoff_includes_both_versions(self):
        preparing, release = Event(), Event()
        original = dataset_activity.freeze_pulls
        slow, fast = _REPOS

        def pause_after_pulls(db, version_id, study_id, repository_id, repository):
            original(db, version_id, study_id, repository_id, repository)
            if repository == slow:
                preparing.set()
                if not release.wait(15):
                    raise TimeoutError("Fixture never released the first transaction")

        with (
            patch.object(
                dataset_activity, "freeze_pulls", side_effect=pause_after_pulls
            ),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first = pool.submit(self._build, slow)
            try:
                self.assertTrue(preparing.wait(5))
                self.assertEqual(self._published(), set())
                second = pool.submit(self._build, fast).result(timeout=10)
                self.assertEqual(self._published(), {second["dataset_version_id"]})
            finally:
                release.set()
            last = first.result(timeout=10)

        ids = {last["dataset_version_id"], second["dataset_version_id"]}
        self.assertEqual(self._published(), ids)
        with connect() as db:
            anchor = dataset_reads.read_version(db, last["dataset_version_id"])
            included = dashboard_exports.selected_versions(db, anchor, None)
            self.assertEqual({row["dataset_version_id"] for row in included}, ids)
            earlier = dataset_reads.read_version(db, second["dataset_version_id"])
            self.assertLess(earlier["built_at"], anchor["built_at"])
            self.assertEqual(
                len(dashboard_exports.selected_versions(db, earlier, None)), 1
            )

    def test_failed_refresh_rolls_back_and_retry_publishes_one_version(self):
        original = dataset_activity.refresh_features

        def fail_after_refresh(db):
            original(db)
            raise RuntimeError("fixture failure")

        with (
            patch.object(
                dataset_activity, "refresh_features", side_effect=fail_after_refresh
            ),
            self.assertRaisesRegex(RuntimeError, "fixture failure"),
        ):
            self._build(fixture.REPOSITORY)
        self.assertEqual(self._published(), set())
        version = self._build(fixture.REPOSITORY)
        self.assertEqual(self._published(), {version["dataset_version_id"]})
        self.assertEqual(len(version["code_features"]), 1)

    def _published(self):
        with connect() as db:
            rows = db.execute(
                """
                SELECT version.id, count(feature.month) AS months
                FROM analytics.dataset_versions AS version
                LEFT JOIN analytics.repository_month_features AS feature
                    ON feature.dataset_version_id = version.id
                WHERE version.study_id = %s GROUP BY version.id
                """,
                (self.study_id,),
            ).fetchall()
        self.assertTrue(all(row["months"] == 1 for row in rows))
        return {row["id"] for row in rows}

    def _build(self, repo):
        with connect(autocommit=True) as db:
            db.execute("SET statement_timeout = '12s'")
            return build_version(
                db,
                self.study,
                _REPOS[repo],
                {**_PLAN, "repository": repo},
                (),
                (),
                (),
                (),
            )
