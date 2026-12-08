import os
import time
from http import HTTPStatus
from urllib.parse import parse_qs, quote, urlsplit

import requests
from requests.utils import parse_header_links

from app.helpers import constants, env
from app.ingestion import github_fields
from app.ingestion.raw import save_response
from app.ingestion.transport.github_retry import (
    GitHubError,
    backoff,
    response_retry_delay,
)

_MAX_ATTEMPTS = 4
_MAX_WAIT_SECONDS = 3700
_PAGINATION_PARAMS = {"page", "after", "before"}
_RESOURCE_PATHS = {
    "repository": "",
    "issues": "/issues",
    "issue_events": "/issues/events",
    "pull_requests": "/pulls",
    "releases": "/releases",
}
_RESOURCE_QUERY_KEYS = {
    "repository": set(),
    "issues": {"per_page", "state", "sort", "direction", "since"},
    "issue_events": {"per_page"},
    "issue_timeline": {"per_page"},
    "pull_requests": {"per_page", "state", "sort", "direction"},
    "reviews": {"per_page"},
    "releases": {"per_page"},
}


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


def tag_reference_url(repository: str, tag: str) -> str:
    github_fields.tag_name(tag)
    return f"{resource_url(repository, 'repository')}/git/ref/tags/{quote(tag)}"


def tag_object_url(repository: str, sha: str) -> str:
    github_fields.commit_sha(sha)
    return f"{resource_url(repository, 'repository')}/git/tags/{sha.lower()}"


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
    if resource in {"issue_events", "issue_timeline", "reviews", "releases"}:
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
    max_attempts: int = _MAX_ATTEMPTS,
    max_wait: int = _MAX_WAIT_SECONDS,
    cooldown=None,
):
    _validated_query(endpoint, repository, repository_id, resource, parent_number)
    return _fetch(
        task_id,
        repository,
        endpoint,
        params,
        max_attempts,
        max_wait,
        cooldown,
        scoped=parent_number is not None,
    )


def fetch_tag(page: dict, ref: str, *, annotated: bool, cooldown):
    repository = page["repository"]
    endpoint = (
        tag_object_url(repository, ref)
        if annotated
        else tag_reference_url(repository, ref)
    )
    return _fetch(
        page["task_id"],
        repository,
        endpoint,
        {},
        _MAX_ATTEMPTS,
        _MAX_WAIT_SECONDS,
        cooldown,
        scoped=True,
        parent_response_id=page["id"],
    )


def _fetch(
    task_id,
    repository,
    endpoint,
    params,
    max_attempts,
    max_wait,
    cooldown,
    *,
    scoped,
    parent_response_id=None,
):
    if cooldown is not None and not cooldown.wait(max_wait):
        raise GitHubError("Shared rate-limit cooldown exceeds the safety bound")

    with github_session() as session:
        for attempt in range(max_attempts):
            try:
                response = session.get(
                    endpoint, params=params, timeout=(10, 60), allow_redirects=False
                )
            except requests.RequestException as error:
                error_type = type(error).__name__
                if attempt + 1 == max_attempts:
                    raise GitHubError(
                        f"GitHub network request failed after bounded retries ({error_type})"
                    ) from None
                delay = backoff(attempt)
                if cooldown is not None:
                    cooldown.report(
                        "github_network_retry",
                        network_error=error_type,
                        attempt=attempt + 1,
                        wait_seconds=round(delay, 1),
                    )
                time.sleep(delay)
                continue

            unavailable = scoped and response.status_code in {
                HTTPStatus.NOT_FOUND,
                HTTPStatus.GONE,
            }
            response_id = save_response(
                task_id,
                repository,
                endpoint,
                params,
                response,
                pending=unavailable,
                parent_response_id=parent_response_id,
            )
            if response.status_code == HTTPStatus.OK or unavailable:
                return response_id, response

            delay = response_retry_delay(
                response, attempt, max_attempts, max_wait, cooldown
            )
            time.sleep(delay)

    raise GitHubError("GitHub request did not complete")


def github_session() -> requests.Session:
    token = os.environ.get(env.GITHUB_TOKEN)
    if not token:
        raise GitHubError(f"{env.GITHUB_TOKEN} is not configured")
    session = requests.Session()
    session.trust_env = False
    session.headers.update(
        {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "longitudinal-data-client",
        }
    )
    return session
