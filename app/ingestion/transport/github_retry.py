import random
import time
from http import HTTPStatus
from itertools import count

import requests

from app.helpers.retry import RetryWindow


# The CLI displays this error text directly; keep credentials out of it.
class GitHubError(RuntimeError):
    pass


def backoff(attempt: int) -> float:
    return 2 ** min(attempt, 5) + random.random()


def request_with_retries(
    request,
    *,
    max_attempts: int,
    max_wait: int,
    cooldown=None,
    retry_seconds: int | None = None,
    raw_recorded: bool = False,
    success: tuple[int, ...] = (HTTPStatus.OK,),
):
    window = RetryWindow(retry_seconds)
    for attempt in count():
        remaining = window.remaining()
        if (
            cooldown is not None
            and (attempt == 0 or retry_seconds is not None)
            and not cooldown.wait(
                max_wait if remaining is None else min(remaining, max_wait)
            )
        ):
            if remaining is not None:
                raise window.exhausted()
            raise GitHubError("Shared rate-limit cooldown exceeds the safety bound")
        remaining = window.remaining()
        last_attempt = retry_seconds is None and attempt + 1 >= max_attempts
        try:
            response = request(remaining, attempt + 1)
        except (
            requests.Timeout,
            requests.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
        ) as error:
            reason = f"GitHub network failure ({type(error).__name__})"
            if last_attempt or isinstance(error, requests.exceptions.SSLError):
                raise GitHubError(reason) from None
            delay = backoff(attempt)
            state = "github_network_retry"
            details = {"network_error": type(error).__name__}
        except requests.RequestException as error:
            raise GitHubError(
                f"GitHub request failed ({type(error).__name__})"
            ) from None
        else:
            if response.status_code in success:
                window.recovered(cooldown.report if cooldown is not None else None)
                return response
            delay, reason, limited = _response_retry_delay(
                response,
                attempt,
                last_attempt,
                max_wait,
                cooldown,
                raw_recorded=raw_recorded,
            )
            state = "github_rate_limit" if limited else "github_http_retry"
            details = {"http_status": response.status_code}
        window.fail(reason)
        if cooldown is not None:
            cooldown.report(
                state,
                **details,
                attempt=attempt + 1,
                wait_seconds=round(delay, 1),
                retry_deadline=window.deadline,
                retry_error=reason,
            )
        window.pause(delay)


def request_timeout(read: int, remaining: float | None) -> tuple[float, float]:
    if remaining is None:
        return 10, read
    return min(10, remaining / 2), min(read, remaining / 2)


def _response_retry_delay(
    response: requests.Response,
    attempt: int,
    last_attempt: bool,
    max_wait: int,
    cooldown=None,
    *,
    raw_recorded: bool,
) -> tuple[float, str, bool]:
    status_code = response.status_code
    limited = _is_rate_limited(response)
    retryable = limited or status_code in {
        HTTPStatus.REQUEST_TIMEOUT,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
    reason = f"GitHub HTTP {status_code}"
    if limited:
        reason += " (rate limited)"
    if not retryable or last_attempt:
        suffix = "; raw response recorded" if raw_recorded else ""
        raise GitHubError(f"{reason}{suffix}")

    delay = backoff(attempt)
    if limited:
        delay = _rate_limit_delay(response, delay)
        if delay > max_wait:
            raise GitHubError(
                f"{reason}: retry wait {delay:.0f}s exceeds {max_wait}s safety bound"
            )
        if cooldown is not None:
            cooldown.extend(delay)
    return max(0, delay), reason, limited


def _is_rate_limited(response: requests.Response) -> bool:
    return response.status_code == HTTPStatus.TOO_MANY_REQUESTS or (
        response.status_code == HTTPStatus.FORBIDDEN
        and (
            response.headers.get("X-RateLimit-Remaining") == "0"
            or "Retry-After" in response.headers
            or "rate limit" in response.text.lower()
        )
    )


def _rate_limit_delay(response: requests.Response, delay: float) -> float:
    try:
        retry_after = float(response.headers.get("Retry-After", "0"))
        reset_at = float(response.headers.get("X-RateLimit-Reset", "0"))
    except ValueError:
        return max(delay, 60)
    return max(delay, retry_after, reset_at - time.time() + 1)
