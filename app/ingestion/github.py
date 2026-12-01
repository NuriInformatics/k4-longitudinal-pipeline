import os
import random
import time
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit

import requests
from requests.utils import parse_header_links

from app.helpers import constants, env
from app.ingestion.raw import save_response

_PAGINATION_PARAMS = {"page", "after", "before"}


# The CLI displays this error text directly; keep credentials out of it.
class GitHubError(RuntimeError):
    pass


def validate_url(url: str, repository: str, repository_id: int | None) -> None:
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise GitHubError("Malformed GitHub URL") from None
    allowed_paths = {f"/repos/{repository}", f"/repos/{repository}/issues"}
    if repository_id is not None:
        allowed_paths.add(f"/repositories/{repository_id}/issues")
    allowed_params = _PAGINATION_PARAMS | {
        "per_page",
        "state",
        "sort",
        "direction",
        "since",
    }
    if (
        parsed.scheme != "https"
        or parsed.netloc != constants.GITHUB_API_HOST
        or parsed.path not in allowed_paths
        or parsed.fragment
        or not parse_qs(parsed.query, keep_blank_values=True).keys() <= allowed_params
    ):
        raise GitHubError("Unexpected GitHub URL; refusing to forward credentials")


def issue_filters(page_size: int, since: str | None) -> dict[str, str | int]:
    filters: dict[str, str | int] = {
        "state": "all",
        "sort": "created",
        "direction": "asc",
        "per_page": page_size,
    }
    if since is not None:
        filters["since"] = since
    return filters


def next_page(
    link_header: str,
    repository: str,
    repository_id: int,
    filters: dict[str, str | int],
) -> str | None:
    links = [
        link["url"]
        for link in parse_header_links(link_header)
        if link.get("rel") == "next"
    ]
    if not links:
        return None
    if len(links) != 1:
        raise GitHubError("GitHub returned multiple issue continuation links")

    url = links[0]
    validate_url(url, repository, repository_id)
    parsed = urlsplit(url)
    if not parsed.path.endswith("/issues"):
        raise GitHubError("Unexpected GitHub issue continuation")

    params = parse_qs(parsed.query, keep_blank_values=True)
    actual = {
        key: value for key, value in params.items() if key not in _PAGINATION_PARAMS
    }
    expected = {key: [str(value)] for key, value in filters.items()}
    if actual != expected:
        raise GitHubError("GitHub issue continuation changed the request filters")
    return url


def fetch(
    task_id,
    repository: str,
    endpoint: str,
    params: dict,
    *,
    repository_id: int | None = None,
    max_attempts: int = 4,
    max_wait: int = 3700,
    cooldown=None,
):
    token = os.environ.get(env.GITHUB_TOKEN)
    if not token:
        raise GitHubError(f"{env.GITHUB_TOKEN} is not configured")
    validate_url(endpoint, repository, repository_id)
    if cooldown is not None and not cooldown.wait(max_wait):
        raise GitHubError("Shared rate-limit cooldown exceeds the safety bound")

    with requests.Session() as session:
        _configure_session(session, token)
        for attempt in range(max_attempts):
            try:
                response = session.get(
                    endpoint, params=params, timeout=(10, 60), allow_redirects=False
                )
            except requests.RequestException:
                if attempt + 1 == max_attempts:
                    raise GitHubError(
                        "GitHub network request failed after bounded retries"
                    ) from None
                time.sleep(_backoff(attempt))
                continue

            response_id = save_response(task_id, repository, endpoint, params, response)
            if response.status_code == HTTPStatus.OK:
                return response_id, response

            delay = _response_retry_delay(
                response, attempt, max_attempts, max_wait, cooldown
            )
            time.sleep(delay)

    raise GitHubError("GitHub request did not complete")


def _configure_session(session: requests.Session, token: str) -> None:
    session.trust_env = False
    session.headers.update(
        {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "longitudinal-data-client",
        }
    )


def _backoff(attempt: int) -> float:
    return 2**attempt + random.random()


def _response_retry_delay(
    response: requests.Response,
    attempt: int,
    max_attempts: int,
    max_wait: int,
    cooldown=None,
) -> float:
    status_code = response.status_code
    limited = _is_rate_limited(response)
    retryable = limited or status_code in {
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
    if not retryable or attempt + 1 == max_attempts:
        raise GitHubError(f"GitHub HTTP {status_code}; raw response recorded")

    delay = _backoff(attempt)
    if limited:
        delay = _rate_limit_delay(response, delay)
        if delay > max_wait:
            raise GitHubError("Rate-limit wait exceeds configured safety bound")
        if cooldown is not None:
            cooldown.extend(delay)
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
