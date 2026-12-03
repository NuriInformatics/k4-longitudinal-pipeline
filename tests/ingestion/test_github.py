import unittest
from unittest.mock import Mock, patch

from app.helpers import env
from app.ingestion.transport.github import GitHubError, fetch, next_page

REPOSITORY = "owner/sample"
REPOSITORY_ID = 42
ENDPOINT = f"https://api.github.com/repos/{REPOSITORY}/issues"
ISSUE_FILTERS = {"state": "all", "sort": "created", "direction": "asc", "per_page": 10}
NEXT_ISSUES_URL = (
    f"https://api.github.com/repositories/{REPOSITORY_ID}/issues"
    "?page=2&state=all&sort=created&direction=asc&per_page=10"
)
DUMMY_TOKEN = "test-only"


class GitHubTests(unittest.TestCase):
    def test_links_accept_same_repo_by_id(self):
        url = NEXT_ISSUES_URL
        self.assertEqual(
            next_page(f'<{url}>; rel="next"', REPOSITORY, REPOSITORY_ID, ISSUE_FILTERS),
            url,
        )
        self.assertIsNone(
            next_page(f'<{url}>; rel="last"', REPOSITORY, REPOSITORY_ID, ISSUE_FILTERS)
        )
        for invalid in (
            url.replace("api.github.com", "elsewhere.example"),
            url.replace(f"/{REPOSITORY_ID}/", f"/{REPOSITORY_ID + 1}/"),
            url.replace("api.github.com", "[malformed"),
            url + "&access_token=invalid",
        ):
            with self.subTest(url=invalid), self.assertRaises(GitHubError):
                next_page(
                    f'<{invalid}>; rel="next"', REPOSITORY, REPOSITORY_ID, ISSUE_FILTERS
                )

    def test_initial_links_keep_request_filters(self):
        url = NEXT_ISSUES_URL
        for invalid in (
            url.replace("state=all", "state=open"),
            url.replace("sort=created", "sort=updated"),
            url.replace("direction=asc", "direction=desc"),
            url.replace("per_page=10", "per_page=20"),
            url.replace("&per_page=10", ""),
            url + "&since=2026-11-28T10:00:00Z",
            url + "&state=all",
        ):
            with (
                self.subTest(url=invalid),
                self.assertRaisesRegex(GitHubError, "changed the request filters"),
            ):
                next_page(
                    f'<{invalid}>; rel="next"', REPOSITORY, REPOSITORY_ID, ISSUE_FILTERS
                )

    def test_incremental_links_keep_the_exact_since_filter(self):
        since = "2026-11-28T10:00:00Z"
        filters = ISSUE_FILTERS | {"since": since}
        base = NEXT_ISSUES_URL
        url = base + "&since=2026-11-28T10%3A00%3A00Z"
        self.assertEqual(
            next_page(f'<{url}>; rel="next"', REPOSITORY, REPOSITORY_ID, filters), url
        )
        for invalid in (base, url.replace("10%3A", "11%3A"), url + f"&since={since}"):
            with (
                self.subTest(url=invalid),
                self.assertRaisesRegex(GitHubError, "changed the request filters"),
            ):
                next_page(
                    f'<{invalid}>; rel="next"', REPOSITORY, REPOSITORY_ID, filters
                )

    def test_event_links_keep_resource_and_page_size(self):
        url = f"https://api.github.com/repositories/{REPOSITORY_ID}/issues/events?per_page=10&page=2"
        filters = {"per_page": 10}
        self.assertEqual(
            next_page(
                f'<{url}>; rel="next"',
                REPOSITORY,
                REPOSITORY_ID,
                filters,
                resource="issue_events",
            ),
            url,
        )
        for invalid in (
            url.replace("/issues/events", "/issues"),
            url.replace("per_page=10", "per_page=20"),
            url + "&since=2023-01-01",
        ):
            with self.subTest(url=invalid), self.assertRaises(GitHubError):
                next_page(
                    f'<{invalid}>; rel="next"',
                    REPOSITORY,
                    REPOSITORY_ID,
                    filters,
                    resource="issue_events",
                )

    def test_per_issue_continuation_cannot_switch_issue(self):
        url = f"https://api.github.com/repositories/{REPOSITORY_ID}/issues/2/events?per_page=10&page=2"
        with self.assertRaises(GitHubError):
            next_page(
                f'<{url}>; rel="next"',
                REPOSITORY,
                REPOSITORY_ID,
                {"per_page": 10},
                resource="issue_events",
                parent_number=1,
            )

    def test_review_continuation_keeps_pull_request_scope(self):
        url = f"https://api.github.com/repositories/{REPOSITORY_ID}/pulls/1/reviews?per_page=10&page=2"

        def continuation(link):
            return next_page(
                f'<{link}>; rel="next"',
                REPOSITORY,
                REPOSITORY_ID,
                {"per_page": 10},
                resource="reviews",
                parent_number=1,
            )

        self.assertEqual(continuation(url), url)
        for invalid in (
            url.replace("/pulls/1/", "/pulls/2/"),
            url.replace("/reviews?", "/comments?"),
            url.replace("per_page=10", "per_page=20"),
        ):
            with self.subTest(url=invalid), self.assertRaises(GitHubError):
                continuation(invalid)

    def test_fetch_sends_token_only_to_validated_endpoint_without_redirects(self):
        with (
            patch.dict("os.environ", {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get", autospec=True) as get,
            patch("app.ingestion.transport.github.save_response"),
        ):
            get.return_value.status_code = 200
            with self.assertRaises(GitHubError):
                fetch(
                    "task",
                    REPOSITORY,
                    ENDPOINT.replace("api.github.com", "elsewhere.example"),
                    {},
                )
            get.assert_not_called()

            params = {"state": "all"}
            fetch("task", REPOSITORY, ENDPOINT, params)
            session = get.call_args.args[0]
            get.assert_called_once_with(
                session,
                ENDPOINT,
                params=params,
                timeout=(10, 60),
                allow_redirects=False,
            )
            self.assertEqual(session.headers["Authorization"], f"Bearer {DUMMY_TOKEN}")
            self.assertFalse(session.trust_env)

    def test_rate_limit_retry_captures_both_responses_and_extends_cooldown(self):
        failure = Mock(status_code=429, headers={"Retry-After": "2"})
        success = Mock(status_code=200)
        cooldown = Mock()
        cooldown.wait.return_value = True
        with (
            patch.dict("os.environ", {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get", side_effect=[failure, success]),
            patch(
                "app.ingestion.transport.github.save_response",
                side_effect=["first", "second"],
            ) as save,
            patch("app.ingestion.transport.github.time.sleep") as wait,
        ):
            result, response = fetch(
                "task", REPOSITORY, ENDPOINT, {}, max_attempts=2, cooldown=cooldown
            )

        self.assertEqual(result, "second")
        self.assertIs(response, success)
        self.assertEqual(
            [call.args[-1] for call in save.call_args_list], [failure, success]
        )
        cooldown.wait.assert_called_once_with(3700)
        cooldown.extend.assert_called_once_with(2.0)
        wait.assert_called_once_with(2.0)

    def test_exhausted_cooldown_fails_before_requesting(self):
        cooldown = Mock()
        cooldown.wait.return_value = False
        with (
            patch.dict("os.environ", {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch(
                "requests.Session.get",
                side_effect=AssertionError("Cooldown must block the request"),
            ) as get,
            self.assertRaisesRegex(GitHubError, "safety bound"),
        ):
            fetch("task", REPOSITORY, ENDPOINT, {}, cooldown=cooldown)
        get.assert_not_called()

    def test_forbidden_is_not_retried_without_rate_limit(self):
        response = Mock(status_code=403, headers={}, text="Permission denied")
        with (
            patch.dict("os.environ", {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch("requests.Session.get") as get,
            patch("app.ingestion.transport.github.save_response") as save,
            patch("app.ingestion.transport.github.time.sleep") as wait,
        ):
            get.return_value = response
            with self.assertRaisesRegex(GitHubError, "HTTP 403"):
                fetch("task", REPOSITORY, ENDPOINT, {})
            save.assert_called_once()
            wait.assert_not_called()
