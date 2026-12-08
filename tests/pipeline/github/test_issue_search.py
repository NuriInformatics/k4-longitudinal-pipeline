import os
import unittest
from datetime import date
from unittest.mock import Mock, patch

from requests import ReadTimeout

from app.helpers import env
from app.ingestion.issues.issue_search import search_issue_ids
from app.ingestion.transport.github_retry import GitHubError
from tests.pipeline.support import DUMMY_TOKEN, response

_REPO = "elysiajs/elysia"
_MONTH = date(2024, 2, 1)


def _item(issue_id):
    return {
        "id": issue_id,
        "created_at": "2024-02-29T23:59:59Z",
        "repository_url": f"https://api.github.com/repos/{_REPO}",
    }


def _page(total, items, *, incomplete=False):
    return response(
        {"total_count": total, "items": items, "incomplete_results": incomplete}
    )


class IssueSearchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}))
        self.get = self.enterContext(patch("requests.Session.get"))

    def test_paginated_query_has_fixed_scope(self):
        self.get.side_effect = [
            _page(101, [_item(i) for i in range(1, 101)]),
            _page(101, [_item(101)]),
        ]
        self.assertEqual(search_issue_ids(_REPO, _MONTH, 43), set(range(1, 102)))
        for number, call in enumerate(self.get.call_args_list, start=1):
            self.assertEqual(call.args, ("https://api.github.com/search/issues",))
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertEqual(call.kwargs["params"]["page"], number)
            self.assertEqual(
                call.kwargs["params"]["q"],
                f"repo:{_REPO} is:issue created:2024-02-01..2024-02-29",
            )

    def test_retries_network_failure_without_logging_exception_text(self):
        cooldown = Mock()
        self.get.side_effect = [ReadTimeout("sensitive request details"), _page(0, [])]
        with patch("app.ingestion.issues.issue_search.time.sleep"):
            self.assertEqual(
                search_issue_ids(_REPO, _MONTH, 43, cooldown=cooldown), set()
            )
        self.assertEqual(self.get.call_count, 2)
        _, retry, _ = cooldown.report.call_args_list
        self.assertEqual(retry.args, ("github_network_retry",))
        self.assertEqual(retry.kwargs["network_error"], "ReadTimeout")
        self.assertNotIn("sensitive", str(retry))

    def test_rejects_unreliable_results(self):
        for page, error in (
            (_page(1001, []), "1,000-result"),
            (_page(0, [], incomplete=True), "complete"),
            (_page(2, [_item(1)]), "pagination"),
            (_page(2, [_item(1), _item(1)]), "duplicate"),
            (_page(1, [_item(1) | {"pull_request": {}}]), "repository scope"),
            (
                _page(1, [_item(1) | {"created_at": "2024-03-01T00:00:00Z"}]),
                "UTC month",
            ),
        ):
            with self.subTest(error=error):
                self.get.return_value = page
                with self.assertRaisesRegex(GitHubError, error):
                    search_issue_ids(_REPO, _MONTH, 43)
        redirect = _page(0, [])
        redirect.status_code = 302
        self.get.return_value = redirect
        with self.assertRaisesRegex(GitHubError, "HTTP 302"):
            search_issue_ids(_REPO, _MONTH, 43)
