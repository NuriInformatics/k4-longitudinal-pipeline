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
_RESOURCE_PATHS = {
    "repository": "",
    "issues": "/issues",
    "issue_events": "/issues/events",
    "pull_requests": "/pulls",
}
_RESOURCE_QUERY_KEYS = {
    "repository": set(),
    "issues": {"per_page", "state", "sort", "direction", "since"},
    "issue_events": {"per_page"},
    "issue_timeline": {"per_page"},
    "pull_requests": {"per_page", "state", "sort", "direction"},
    "reviews": {"per_page"},
}


# The CLI displays this error text directly; keep credentials out of it.
class GitHubError(RuntimeError):
    pass


def _resource_path(resource: str, parent_number: int | None) -> str:
    if resource == "issue_events" and parent_number is not None:
        return f"/issues/{parent_number}/events"
    if resource == "issue_timeline":
        if parent_number is None:
            raise GitHubError("An issue number is required for timeline events")
        return f"/issues/{parent_number}/timeline"
    if resource == "reviews":
        if parent_number is None:
            raise GitHubError("A pull request number is required for reviews")
        return f"/pulls/{parent_number}/reviews"
    return _RESOURCE_PATHS[resource]


def resource_url(
    repository: str, resource: str, *, parent_number: int | None = None
) -> str:
    return f"{constants.GITHUB_API_URL}/repos/{repository}{_resource_path(resource, parent_number)}"


def _validated_query(
    url: str,
    repository: str,
    repository_id: int | None,
    resource: str,
    parent_number: int | None,
) -> dict[str, list[str]]:
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise GitHubError("Malformed GitHub URL") from None
    suffix = _resource_path(resource, parent_number)
    allowed_paths = {f"/repos/{repository}{suffix}"}
    if repository_id is not None and suffix:
        allowed_paths.add(f"/repositories/{repository_id}{suffix}")
    allowed_params = _RESOURCE_QUERY_KEYS[resource]
    if suffix:
        allowed_params = allowed_params | _PAGINATION_PARAMS
    params = parse_qs(parsed.query, keep_blank_values=True)
    if (
        parsed.scheme != "https"
        or parsed.netloc != constants.GITHUB_API_HOST
        or parsed.path not in allowed_paths
        or parsed.fragment
        or not params.keys() <= allowed_params
    ):
        raise GitHubError("Unexpected GitHub URL; refusing to forward credentials")
    return params


def resource_filters(
    resource: str, page_size: int, since: str | None
) -> dict[str, str | int]:
    if resource == "repository":
        return {}
    if resource in {"issue_events", "issue_timeline", "reviews"}:
        return {"per_page": page_size}

    filters: dict[str, str | int] = {
        "state": "all",
        "sort": "created",
        "direction": "asc",
        "per_page": page_size,
    }
    if resource == "issues" and since is not None:
        filters["since"] = since
    return filters


def next_page(
    link_header: str,
    repository: str,
    repository_id: int,
    filters: dict[str, str | int],
    *,
    resource: str = "issues",
    parent_number: int | None = None,
) -> str | None:
    links = [
        link["url"]
        for link in parse_header_links(link_header)
        if link.get("rel") == "next"
    ]
    if not links:
        return None
    if len(links) != 1:
        raise GitHubError("GitHub returned multiple continuation links")

    url = links[0]
    params = _validated_query(url, repository, repository_id, resource, parent_number)
    actual = {
        key: value for key, value in params.items() if key not in _PAGINATION_PARAMS
    }
    expected = {key: [str(value)] for key, value in filters.items()}
    if actual != expected:
        raise GitHubError("GitHub continuation changed the request filters")
    return url


def fetch(
    task_id,
    repository: str,
    endpoint: str,
    params: dict,
    *,
    resource: str = "issues",
    repository_id: int | None = None,
    parent_number: int | None = None,
    max_attempts: int = 4,
    max_wait: int = 3700,
    cooldown=None,
):
    token = os.environ.get(env.GITHUB_TOKEN)
    if not token:
        raise GitHubError(f"{env.GITHUB_TOKEN} is not configured")
    _validated_query(endpoint, repository, repository_id, resource, parent_number)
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

            unavailable = parent_number is not None and response.status_code in {
                HTTPStatus.NOT_FOUND,
                HTTPStatus.GONE,
            }
            response_id = save_response(
                task_id, repository, endpoint, params, response, pending=unavailable
            )
            if response.status_code == HTTPStatus.OK or unavailable:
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
