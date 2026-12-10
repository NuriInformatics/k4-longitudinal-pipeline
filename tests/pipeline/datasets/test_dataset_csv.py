import csv
import io
import re
import unittest
from datetime import UTC, date, datetime
from html import unescape
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from app.api import dataset_csv
from tests.pipeline.datasets.test_read_api import _client, requires_flask


@requires_flask
class DatasetCSVTests(unittest.TestCase):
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
                **dict.fromkeys(dataset_csv.COMPACT_COLUMNS),
                "month": date(2023, 1, 1),
                "repo": repository,
                "churn": index,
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
                side_effect=[rows, rows[-1:], rows, rows, []],
            ) as read,
        ):
            path = "/dashboard/dataset?repo=Fixture/Repo&from=2023-01&to=2023-12"
            first = client.get(path).text
            self.assertIn("Halaman 1 · Baris 1–50", first)
            self.assertEqual(first.count("<form "), 1)
            self.assertNotIn('name="version"', first)
            self.assertNotIn("Versi lama ditampilkan", first)
            self.assertIn("Riwayat versi", first)
            self.assertNotIn('rel="prev"', first)
            next_url = unescape(re.search(r'href="([^"]+)" rel="next"', first)[1])
            expected = {
                "repo": [repository],
                "version": [str(anchor["dataset_version_id"])],
                "from": ["2023-01"],
                "to": ["2023-12"],
            }
            self.assertEqual(
                parse_qs(urlsplit(next_url).query), {**expected, "page": ["2"]}
            )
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
            second = client.get(next_url).text
            self.assertIn("Halaman 2 · Baris 51–51", second)
            self.assertIn(f"<option selected>{repository}</option>", second)
            self.assertIn('type="month" value="2023-01"', second)
            self.assertIn('type="month" value="2023-12"', second)
            self.assertIn('rel="prev"', second)
            self.assertNotIn('rel="next"', second)
            downloads = re.findall(r'href="([^"]+)">Unduh CSV', second)
            compact, full = map(unescape, downloads)
            self.assertEqual(parse_qs(urlsplit(compact).query), expected)
            self.assertEqual(
                parse_qs(urlsplit(full).query), {**expected, "format": ["full"]}
            )
            for url in (compact, full):
                self.assertEqual(len(client.get(url).text.splitlines()), 52)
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
                    dates,
                    {**dates, "limit": 51, "offset": 100},
                ],
            )

    def test_compact_and_full_preserve_values_and_snapshot(self):
        client = _client()
        version = uuid4()
        anchor = {"dataset_version_id": version, "repository": "Fixture/Repo"}
        row = dict.fromkeys(dataset_csv.COMPACT_COLUMNS)
        row.update(
            repo="=fixture/repo",
            month="2025-11-01",
            dataset_version_id=version,
            churn=0,
            next_month_bug_labeled_issues=0,
            study_id=uuid4(),
            transform_version="fixture-v1",
            issues_opened=None,
            bug_reports=None,
            next_month_bug_reports=None,
            review_coverage="unverified",
        )
        december = {**row, "month": "2025-12-01", "next_month_bug_labeled_issues": None}
        endpoint = f"/dashboard/dataset.csv?repo=Fixture/Repo&version={version}"
        with (
            patch("app.api.dashboard.connect"),
            patch("app.api.dashboard.dataset_reads.read_version", return_value=anchor),
            patch(
                "app.api.dashboard.dashboard_exports.read_export",
                return_value=[row, december],
            ) as read,
        ):
            compact = client.get(endpoint)
            full = client.get(f"{endpoint}&format=full")
            duplicate = client.get(f"{endpoint}&format=full&format=compact")
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(read.call_args_list[0], read.call_args_list[1])
        self.assertEqual(compact.status_code, 200)
        self.assertEqual(full.status_code, 200)
        self.assertIn(
            'filename="k4-bulanan.csv"', compact.headers["Content-Disposition"]
        )
        self.assertIn(
            'filename="k4-bulanan-lengkap.csv"', full.headers["Content-Disposition"]
        )
        compact_csv = csv.DictReader(io.StringIO(compact.text))
        full_csv = csv.DictReader(io.StringIO(full.text))
        self.assertEqual(tuple(compact_csv.fieldnames), dataset_csv.COMPACT_COLUMNS)
        self.assertEqual(len(compact_csv.fieldnames), 33)
        self.assertEqual(tuple(full_csv.fieldnames), tuple(row))
        compact_rows = list(compact_csv)
        self.assertEqual(
            compact_rows,
            [{key: item[key] for key in compact_csv.fieldnames} for item in full_csv],
        )
        self.assertEqual(compact_rows[0]["repo"], "'=fixture/repo")
        self.assertEqual(compact_rows[0]["next_month_bug_labeled_issues"], "0")
        self.assertEqual(compact_rows[1]["next_month_bug_labeled_issues"], "")
