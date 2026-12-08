import time
from calendar import monthrange
from datetime import UTC, date, datetime
from http import HTTPStatus

import requests

from app.helpers import constants
from app.ingestion.github_fields import positive_id, timestamp
from app.ingestion.transport.github import github_session
from app.ingestion.transport.github_retry import (
    GitHubError,
    backoff,
    response_retry_delay,
)
from app.ingestion.transport.rate_limit import GitHubCooldown

_PAGE_SIZE = 100
_MAX_RESULTS = 1000


def search_issue_ids(
    repository: str,
    month: date,
    repository_id: int,
    *,
    cooldown: GitHubCooldown | None = None,
) -> set[int]:
    last_day = month.replace(day=monthrange(month.year, month.month)[1])
    query = f"repo:{repository} is:issue created:{month}..{last_day}"
    found = set()
    expected = None
    with github_session() as session:
        for page in range(1, _MAX_RESULTS // _PAGE_SIZE + 1):
            payload = _search_page(session, query, page, cooldown)
            total = payload.get("total_count")
            items = payload.get("items")
            if (
                type(total) is not int
                or total < 0
                or payload.get("incomplete_results") is not False
                or not isinstance(items, list)
            ):
                raise GitHubError("GitHub Search did not return complete issue results")
            if total > _MAX_RESULTS:
                raise GitHubError("GitHub Search month exceeds the 1,000-result limit")
            if expected is None:
                expected = total
            if total != expected or len(items) != min(
                _PAGE_SIZE, expected - len(found)
            ):
                raise GitHubError(
                    "GitHub Search issue results changed during pagination"
                )
            for item in items:
                issue_id = _issue_id(item, repository, repository_id, month)
                if issue_id in found:
                    raise GitHubError("GitHub Search returned a duplicate issue ID")
                found.add(issue_id)
            if len(found) == expected:
                return found
    raise GitHubError("GitHub Search issue pagination did not finish")


def _search_page(
    session: requests.Session, query: str, page: int, cooldown: GitHubCooldown | None
) -> dict:
    attempts = 4 if cooldown else 1
    for attempt in range(attempts):
        if cooldown and not cooldown.wait(constants.DEFAULT_RUN_TIMEOUT):
            raise GitHubError("GitHub cooldown exceeds the search budget")
        if cooldown is not None:
            cooldown.report("github_search", page=page, attempt=attempt + 1)
        try:
            response = _request_search(session, query, page)
        except requests.RequestException as error:
            error_type = type(error).__name__
            if attempt + 1 == attempts:
                raise GitHubError(
                    f"GitHub Search network failure ({error_type})"
                ) from None
            delay = backoff(attempt)
            cooldown.report(
                "github_network_retry",
                network_error=error_type,
                attempt=attempt + 1,
                wait_seconds=round(delay, 1),
            )
            time.sleep(delay)
            continue
        if response.status_code == HTTPStatus.OK:
            return _search_payload(response)
        if cooldown is None:
            raise GitHubError(f"GitHub Search HTTP {response.status_code}")
        delay = response_retry_delay(
            response,
            attempt,
            attempts,
            constants.DEFAULT_RUN_TIMEOUT,
            cooldown,
            raw_recorded=False,
        )
        time.sleep(delay)
    raise GitHubError("GitHub Search did not complete")


def _request_search(
    session: requests.Session, query: str, page: int
) -> requests.Response:
    return session.get(
        f"{constants.GITHUB_API_URL}/search/issues",
        params={
            "q": query,
            "sort": "created",
            "order": "asc",
            "per_page": _PAGE_SIZE,
            "page": page,
        },
        timeout=(10, 30),
        allow_redirects=False,
    )


def _search_payload(response: requests.Response) -> dict:
    try:
        payload = response.json()
    except ValueError:
        raise GitHubError("GitHub Search JSON decoding failed") from None
    if not isinstance(payload, dict):
        raise GitHubError("Unexpected GitHub Search response shape")
    return payload


def _issue_id(item: dict, repository: str, repository_id: int, month: date) -> int:
    base = constants.GITHUB_API_URL.lower()
    allowed = {
        f"{base}/repos/{repository.lower()}",
        f"{base}/repositories/{repository_id}",
    }
    if (
        not isinstance(item, dict)
        or "pull_request" in item
        or not isinstance(item.get("repository_url"), str)
        or item["repository_url"].lower() not in allowed
    ):
        raise GitHubError(
            "GitHub Search returned an issue outside the repository scope"
        )
    try:
        created: datetime = timestamp(item.get("created_at"))
        issue_id = positive_id(item.get("id"))
    except ValueError:
        raise GitHubError(
            "GitHub Search returned an invalid issue ID or timestamp"
        ) from None
    if created.astimezone(UTC).date().replace(day=1) != month:
        raise GitHubError(
            "GitHub Search returned an issue outside the requested UTC month"
        )
    return issue_id
