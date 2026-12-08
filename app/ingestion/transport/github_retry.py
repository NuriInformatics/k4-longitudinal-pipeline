import random
import time
from http import HTTPStatus

import requests


# The CLI displays this error text directly; keep credentials out of it.
class GitHubError(RuntimeError):
    pass


def backoff(attempt: int) -> float:
    return 2**attempt + random.random()


def response_retry_delay(
    response: requests.Response,
    attempt: int,
    max_attempts: int,
    max_wait: int,
    cooldown=None,
    *,
    raw_recorded: bool = True,
) -> float:
    status_code = response.status_code
    limited = _is_rate_limited(response)
    retryable = limited or status_code in {
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
    reason = f"GitHub HTTP {status_code}"
    if limited:
        reason += " (rate limited)"
    if not retryable or attempt + 1 == max_attempts:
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
    if cooldown is not None:
        cooldown.report(
            "github_rate_limit" if limited else "github_http_retry",
            http_status=status_code,
            attempt=attempt + 1,
            wait_seconds=round(delay, 1),
        )
    return max(0, delay)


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
