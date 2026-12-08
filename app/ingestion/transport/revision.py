from urllib.parse import quote

from app.ingestion.github_fields import commit_sha
from app.ingestion.transport.github import github_session, resource_url
from app.ingestion.transport.github_retry import (
    GitHubError,
    request_timeout,
    request_with_retries,
)


def default_branch(
    repository: str, repository_id: int, *, cooldown=None, retry_seconds=None
) -> str:
    payload = _get(
        resource_url(repository, "repository"),
        cooldown=cooldown,
        retry_seconds=retry_seconds,
    )
    if (
        not isinstance(payload, dict)
        or payload.get("id") != repository_id
        or payload.get("private") is not False
        or not isinstance(payload.get("full_name"), str)
        or payload["full_name"].lower() != repository.lower()
        or not isinstance(payload.get("default_branch"), str)
        or not payload["default_branch"]
    ):
        raise GitHubError("Repository identity or default branch differs from GitHub")
    return payload["default_branch"]


def commit_at(
    repository: str, branch: str, until: str, *, cooldown=None, retry_seconds=None
) -> str:
    payload = _get(
        f"{resource_url(repository, 'repository')}/commits",
        {"sha": branch, "until": until, "per_page": 1},
        cooldown=cooldown,
        retry_seconds=retry_seconds,
    )
    if not isinstance(payload, list) or len(payload) != 1:
        raise GitHubError("GitHub returned no comparable commit before the cutoff")
    return _sha(payload[0])


def verify_commit(
    repository: str, tip: str, *, cooldown=None, retry_seconds=None
) -> None:
    payload = _get(
        f"{resource_url(repository, 'repository')}/commits/{quote(tip, safe='')}",
        cooldown=cooldown,
        retry_seconds=retry_seconds,
    )
    if _sha(payload) != tip:
        raise GitHubError("GitHub returned a different SHA for the selected pin")


def _get(url: str, params: dict | None = None, *, cooldown, retry_seconds) -> object:
    with github_session() as session:
        response = request_with_retries(
            lambda remaining, _: session.get(
                url,
                params=params,
                timeout=request_timeout(30, remaining),
                allow_redirects=False,
            ),
            max_attempts=1,
            max_wait=retry_seconds or 0,
            cooldown=cooldown,
            retry_seconds=retry_seconds,
        )
    try:
        return response.json()
    except ValueError:
        raise GitHubError("GitHub revision lookup returned invalid JSON") from None


def _sha(payload: object) -> str:
    try:
        return commit_sha(
            payload.get("sha") if isinstance(payload, dict) else None
        ).lower()
    except ValueError:
        raise GitHubError("GitHub returned invalid commit metadata") from None
