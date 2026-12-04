import json
import unittest
from datetime import date
from importlib.util import find_spec
from unittest.mock import patch
from uuid import uuid4

from psycopg import OperationalError

from app.database.connection import connect
from app.pipeline.code_analysis.snapshot_metrics import store_metrics
from app.pipeline.datasets.issue_coverage import IssueCoverage
from tests.pipeline.datasets import dataset_support as fixture
from tests.pipeline.support import prepare_test_database, requires_postgres

_DATASETS = "/v1/datasets"
requires_flask = unittest.skipUnless(find_spec("flask"), "Requires the api extra")


def _client():
    from app.api.main import create_app

    return create_app().test_client()


@requires_flask
class ReadApiValidationTests(unittest.TestCase):
    def test_invalid_filters_and_write_methods_do_not_connect(self):
        client = _client()
        series = f"{_DATASETS}/{uuid4()}/months"
        cases = (
            f"{_DATASETS}?limit=101",
            f"{_DATASETS}?limit=0",
            f"{_DATASETS}?offset=10001",
            f"{_DATASETS}?limit=1&limit=2",
            f"{_DATASETS}?repo=https://github.com/a/b",
            f"{_DATASETS}?sql=select",
            f"{series}?from=2023-13",
            f"{series}?from=0000-01",
            f"{series}?to=2023-01-01",
            f"{series}?from=2024-01&to=2023-01",
        )
        with patch("app.api.main.connect") as db:
            for url in cases:
                with self.subTest(url=url):
                    response = client.get(url)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("error", response.json)
            self.assertEqual(client.get(f"{_DATASETS}/invalid-uuid").status_code, 404)
            response = client.post(_DATASETS)
            self.assertEqual(response.status_code, 405)
            self.assertIn("GET", response.headers["Allow"])
            db.assert_not_called()

    def test_connection_error_is_redacted(self):
        client = _client()
        with (
            patch(
                "app.api.main.connect", side_effect=OperationalError("test-only-secret")
            ),
            self.assertLogs("app.api.main") as logs,
        ):
            response = client.get(_DATASETS)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json, {"error": "Dataset tidak dapat dibaca"})
        self.assertNotIn("test-only-secret", " ".join(logs.output))


@requires_flask
@requires_postgres
class ReadApiDatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()

    def test_http_matches_frozen_elysia_rows(self):
        path = fixture.prepare_repository(self)
        issue = fixture.issue(82, "2023-02-01T00:00:00Z")
        fixture.ingest("initial", [issue | {"labels": [{"id": 896018, "name": "bug"}]}])
        first = _build(path)
        version = _build(
            path, (_coverage("2023-02-01", [issue["id"]]), _coverage("2023-03-01", []))
        )
        version_id = version["dataset_version_id"]
        url = f"{_DATASETS}/{version_id}"
        client = _client()

        versions = _get(client, f"{_DATASETS}?repo=ELYSIAJS/ELYSIA&limit=2")
        self.assertEqual(
            [row["dataset_version_id"] for row in versions["items"]],
            [str(version_id), str(first["dataset_version_id"])],
        )
        self.assertEqual(
            _get(client, f"{_DATASETS}?repo=none/not-present")["items"], []
        )
        detail = _get(client, url)
        self.assertEqual(detail["repository"], fixture.REPOSITORY)
        self.assertEqual(detail["tip_sha"], version["input_manifest"]["tip_sha"])
        self.assertEqual(detail["bug_label_rule"]["names"], ["bug"])
        self.assertEqual(detail["verified_issue_months"], ["2023-02-01", "2023-03-01"])
        self.assertNotIn("input_manifest", detail)
        self._assert_series(client, url, version)

        old_pairs = _get(
            client, f"{_DATASETS}/{first['dataset_version_id']}/churn-bug-pairs"
        )["items"]
        self.assertIsNone(old_pairs[0]["next_month_bug_labeled_issues"])
        self.assertEqual(_get(client, f"{url}/months?from=2026-01")["items"], [])
        for suffix in ("", "/months", "/churn-bug-pairs"):
            response = client.get(f"{_DATASETS}/{uuid4()}{suffix}")
            self.assertEqual(response.status_code, 404)

    def _assert_series(self, client, url, version):
        months = _get(client, f"{url}/months?from=2023-02&to=2023-04&limit=1&offset=1")
        self.assertEqual((months["limit"], months["offset"]), (1, 1))
        _assert_rows(self, months["items"], version["code_features"][2:3])
        pairs = _get(client, f"{url}/churn-bug-pairs")["items"]
        _assert_rows(self, pairs, version["churn_bug_pairs"])
        self.assertEqual(
            [row["next_month_bug_labeled_issues"] for row in pairs[:3]], [1, 0, None]
        )
        self.assertIsNone(pairs[-1]["outcome_month"])
        self.assertIsNone(pairs[0]["next_month_bug_reports"])
        limited = _get(client, f"{url}/churn-bug-pairs?from=2023-02&to=2023-02")[
            "items"
        ]
        self.assertEqual(limited, pairs[1:2])

    def test_request_transaction_is_read_only(self):
        def read_versions(db, **filters):
            row = db.execute("SHOW transaction_read_only").fetchone()
            self.assertEqual(row["transaction_read_only"], "on")
            return []

        client = _client()
        with patch(
            "app.api.main.dataset_reads.list_versions", side_effect=read_versions
        ):
            self.assertEqual(_get(client, _DATASETS)["items"], [])
        with connect() as db:
            self.assertEqual(
                db.execute("SHOW transaction_read_only").fetchone()[
                    "transaction_read_only"
                ],
                "off",
            )


def _get(client, url):
    response = client.get(url)
    assert response.status_code == 200, (url, response.status_code, response.json)
    return response.json


def _build(path, coverage=()):
    return store_metrics(
        fixture.REPOSITORY, path, fixture.REF, versioned=True, coverage=coverage
    )


def _coverage(month, issue_ids):
    return IssueCoverage(
        repository=fixture.REPOSITORY,
        month=date.fromisoformat(month),
        evidence="Test comparator",
        issue_ids=issue_ids,
    )


def _assert_rows(test, actual, expected):
    expected = json.loads(json.dumps(expected, default=str))
    test.assertEqual(len(actual), len(expected))
    for row, original in zip(actual, expected, strict=True):
        test.assertEqual(row, {key: original[key] for key in row})
