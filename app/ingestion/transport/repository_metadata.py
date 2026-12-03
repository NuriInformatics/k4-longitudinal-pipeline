from http import HTTPStatus

import requests

from app.ingestion.github_fields import positive_id
from app.ingestion.transport.github import resource_url
from app.ingestion.transport.github_retry import GitHubError


def fetch_public_repository(
    session: requests.Session, repository: str
) -> tuple[int, str]:
    try:
        response = session.get(
            resource_url(repository, "repository"),
            timeout=(10, 30),
            allow_redirects=False,
        )
        if response.status_code != HTTPStatus.OK:
            raise GitHubError(f"{repository}: GitHub HTTP {response.status_code}")
        payload = response.json()
    except (requests.RequestException, ValueError):
        raise GitHubError(f"{repository}: lookup GitHub gagal") from None

    if not isinstance(payload, dict) or payload.get("private") is not False:
        raise GitHubError(f"{repository}: metadata repo publik tidak valid")
    full_name = payload.get("full_name")
    if not isinstance(full_name, str) or full_name.lower() != repository.lower():
        raise GitHubError(f"{repository}: nama repo GitHub tidak cocok")
    try:
        return positive_id(payload.get("id")), full_name
    except ValueError:
        raise GitHubError(f"{repository}: ID repo GitHub tidak valid") from None
