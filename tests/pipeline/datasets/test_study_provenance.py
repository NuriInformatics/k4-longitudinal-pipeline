import unittest
from contextlib import contextmanager
from unittest.mock import patch

from app.config import load_study
from app.database.connection import connect
from app.pipeline.code_analysis.snapshot_metrics import store_metrics
from app.pipeline.datasets.monthly_dataset import StudyObservationError
from tests.pipeline.datasets import dataset_support as fixture
from tests.pipeline.support import prepare_test_database, requires_postgres, response


@requires_postgres
class StudyProvenanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def setUp(self):
        self.path = fixture.prepare_repository(self)
        self.study = load_study()

    def test_each_study_freezes_its_own_issue_event_pull_and_review(self):
        issue = fixture.issue(70, "2023-02-01T00:00:00Z")
        labeled = issue | {"labels": [{"id": 896001, "name": "bug"}]}
        event = {"id": 896002, "event": "closed", "created_at": "2023-02-04T00:00:00Z"}
        pull = {
            "id": 896003,
            "number": 896003,
            "title": "Study provenance",
            "state": "closed",
            "created_at": "2023-02-01T00:00:00Z",
            "updated_at": "2023-03-01T00:00:00Z",
            "closed_at": "2023-03-01T00:00:00Z",
            "merged_at": "2023-03-01T00:00:00Z",
            "base": {"sha": "a" * 40},
            "head": {"sha": "b" * 40},
            "merge_commit_sha": "c" * 40,
        }
        review = {
            "id": 896004,
            "state": "APPROVED",
            "submitted_at": "2023-02-03T00:00:00Z",
        }
        with self._study("A"):
            self._ingest(labeled, event, pull, review)
            before = self._build()
        with self._study("B"):
            self._ingest(
                issue | {"updated_at": "2023-04-01T00:00:00Z"},
                event,
                pull | {"merged_at": None, "updated_at": "2023-04-01T00:00:00Z"},
                review | {"state": "PENDING", "submitted_at": None},
            )
            second = self._build()
        with self._study("A"):
            first = self._build()

        self.assertEqual(self._counts(before), (1, 1, 1, 1, 172800))
        self.assertEqual(self._counts(first), self._counts(before))
        self.assertEqual(self._counts(second), (1, 0, 1, 0, None))
        with connect() as db:
            sources = db.execute(
                """
                SELECT closed.dataset_version_id, closed.issue_response_id,
                       closed.event_response_id, pulls.source_response_id,
                       pulls.review_response_id
                FROM analytics.dataset_issue_closes AS closed
                JOIN analytics.dataset_pull_inputs AS pulls USING (dataset_version_id)
                WHERE closed.dataset_version_id = ANY(%s)
                """,
                ([first["dataset_version_id"], second["dataset_version_id"]],),
            ).fetchall()
            for source in sources:
                ids = [
                    value
                    for key, value in source.items()
                    if key != "dataset_version_id" and value
                ]
                result = db.execute(
                    """
                    SELECT count(*) AS sources
                    FROM raw.api_responses AS raw
                    JOIN pipeline.tasks AS task ON task.id = raw.task_id
                    JOIN pipeline.runs AS run ON run.id = task.run_id
                    JOIN analytics.dataset_versions AS version ON version.study_id = run.study_id
                    WHERE version.id = %s AND raw.id = ANY(%s)
                    """,
                    (source["dataset_version_id"], ids),
                ).fetchone()
                self.assertEqual(result["sources"], len(ids))
        self.assertEqual(len(sources), 2)

    def test_legacy_pages_refuse_rebuild_without_mutating_frozen_version(self):
        run = fixture.ingest("initial", [fixture.issue(71, "2023-02-01T00:00:00Z")])
        first = self._build()
        with connect() as db:
            db.execute(
                """
                UPDATE raw.api_responses AS raw SET observations_recorded = false
                FROM pipeline.tasks AS task
                WHERE task.id = raw.task_id AND task.run_id = %s AND task.resource = 'issues'
                """,
                (run,),
            )
        with self.assertRaisesRegex(StudyObservationError, "provenance"):
            self._build()
        with connect() as db:
            rows = db.execute(
                """
                SELECT month, observed_issues_opened
                FROM analytics.repository_month_features
                WHERE dataset_version_id = %s ORDER BY month
                """,
                (first["dataset_version_id"],),
            ).fetchall()
        self.assertEqual(rows[1]["observed_issues_opened"], 1)

    def _study(self, suffix):
        return _use_study(
            self.study.model_copy(update={"title": f"{self.id()} {suffix}"})
        )

    def _build(self):
        return store_metrics(fixture.REPOSITORY, self.path, fixture.REF, versioned=True)

    def _ingest(self, issue, event, pull, review):
        fixture.ingest("initial", [issue])
        fixture.execute_fixture(
            "reconcile-issue-events",
            [response([event])],
            issue_numbers=[issue["number"]],
        )
        fixture.execute_fixture(
            "pull-requests", [response(fixture.metadata()), response([pull])]
        )
        fixture.execute_fixture(
            "reviews", [response([review])], pull_numbers=[pull["number"]]
        )

    def _counts(self, version):
        feb, mar = version["code_features"][1:3]
        return (
            feb["observed_issues_opened"],
            feb["observed_bug_labeled_issues_opened"],
            feb["observed_issues_closed"],
            mar["observed_pulls_merged"],
            feb["observed_median_first_review_seconds"],
        )


@contextmanager
def _use_study(study):
    with (
        patch("app.pipeline.runs.runs.load_study", return_value=study),
        patch(
            "app.pipeline.code_analysis.snapshot_metrics.load_study", return_value=study
        ),
    ):
        yield
