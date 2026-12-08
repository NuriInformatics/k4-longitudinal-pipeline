import unittest
from unittest.mock import Mock, patch

from requests import ReadTimeout

from app.helpers.retry import RetryBudgetExhausted
from app.ingestion.transport.github_retry import GitHubError, request_with_retries


class RetryBudgetTests(unittest.TestCase):
    def setUp(self):
        self.now = 1200.0
        self.cooldown = Mock()
        self.enterContext(
            patch("app.helpers.retry.monotonic", side_effect=lambda: self.now)
        )
        self.enterContext(patch("app.helpers.retry.sleep", side_effect=self._advance))
        self.enterContext(
            patch("app.ingestion.transport.github_retry.backoff", return_value=2)
        )

    def _advance(self, seconds):
        self.now += seconds

    def _request(self, request):
        return request_with_retries(
            request,
            max_attempts=1,
            max_wait=10,
            cooldown=self.cooldown,
            retry_seconds=10,
        )

    def test_late_failure_gets_full_budget_and_success_clears_it(self):
        ok = Mock(status_code=200)

        def request(remaining, attempt):
            if attempt == 1:
                self.assertIsNone(remaining)
                self._advance(1800)
                raise ReadTimeout()
            self.assertEqual(remaining, 10 - 2 * (attempt - 1))
            if attempt < 4:
                raise ReadTimeout()
            return ok

        self.assertIs(self._request(request), ok)
        self.assertIs(self._request(request), ok)
        events = self.cooldown.report.call_args_list
        self.assertEqual(
            [call.kwargs["retry_deadline"] for call in events],
            [3010] * 3 + [None] + [4816] * 3 + [None],
        )
        self.assertEqual(events[-1].args, ("retry_recovered",))

    def test_persistent_failure_does_not_buy_a_new_window(self):
        request = Mock(side_effect=ReadTimeout("must not leak"))
        with self.assertRaisesRegex(
            RetryBudgetExhausted, r"10s exhausted: .*ReadTimeout"
        ):
            self._request(request)
        self.assertEqual(request.call_count, 5)
        self.assertLessEqual(self.now, 1210)
        self.assertEqual(
            {
                call.kwargs["retry_deadline"]
                for call in self.cooldown.report.call_args_list
            },
            {1210},
        )

    def test_permanent_error_does_not_start_retry_budget(self):
        request = Mock(return_value=Mock(status_code=401))
        with self.assertRaisesRegex(GitHubError, "HTTP 401"):
            self._request(request)
        request.assert_called_once_with(None, 1)
        self.cooldown.report.assert_not_called()
