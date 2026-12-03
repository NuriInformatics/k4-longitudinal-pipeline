import json
from datetime import datetime
from http import HTTPStatus
from typing import NoReturn

from app.database import raw as raw_repo
from app.database.connection import connect
from app.ingestion import github_fields
from app.ingestion.transport import github
from app.ingestion.transport.rate_limit import GitHubCooldown

_MAX_TAG_OBJECTS = 8


def resolve_tags(
    page: dict, releases: list[dict]
) -> tuple[dict[str, dict], list[dict]]:
    resolutions = {}
    responses: dict[str, dict] = {}
    for release in releases:
        name = release["tag_name"]
        if name not in resolutions:
            resolutions[name] = _resolve_tag(page, name, responses)
    return resolutions, list(responses.values())


def _resolve_tag(page: dict, name: str, responses: dict) -> dict:
    raw = _lookup(page, name, responses, annotated=False)
    if raw["http_status"] != HTTPStatus.OK:
        return _resolution(raw, "unavailable", None, raw["fetched_at"])
    payload = _object_payload(raw)
    if payload.get("ref") != f"refs/tags/{name}":
        _reject(raw, "GitHub returned a different tag reference")

    observed = raw["fetched_at"]
    kind, sha = _target(raw, payload)
    seen = set()
    while kind == "tag":
        if sha in seen or len(seen) >= _MAX_TAG_OBJECTS:
            _reject(raw, "GitHub annotated tag chain exceeds the safety bound")
        seen.add(sha)
        raw = _lookup(page, sha, responses, annotated=True)
        if raw["http_status"] != HTTPStatus.OK:
            return _resolution(raw, "unavailable", None, observed)
        payload = _object_payload(raw)
        if payload.get("sha") != sha:
            _reject(raw, "GitHub returned a different annotated tag object")
        kind, sha = _target(raw, payload)

    if kind == "commit":
        return _resolution(raw, "resolved", sha, observed)
    return _resolution(raw, "not_commit", None, observed)


def _resolution(raw: dict, status: str, sha: str | None, observed: datetime) -> dict:
    return {
        "resolved_commit_sha": sha,
        "tag_resolution_status": status,
        "tag_observed_at": observed,
        "tag_source_response_id": raw["id"],
    }


def _lookup(
    page: dict, ref: str, responses: dict[str, dict], *, annotated: bool
) -> dict:
    builder = github.tag_object_url if annotated else github.tag_reference_url
    endpoint = builder(page["repository"], ref)
    if endpoint in responses:
        return responses[endpoint]
    with connect() as db:
        raw = raw_repo.find_pending_lookup(db, page["id"], endpoint)
    if raw is None:
        response_id, _ = github.fetch_tag(
            page, ref, annotated=annotated, cooldown=GitHubCooldown()
        )
        with connect() as db:
            raw = raw_repo.get_response(db, response_id)
    responses[endpoint] = raw
    return raw


def _object_payload(raw: dict) -> dict:
    try:
        payload = json.loads(raw["response_body"])
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        _reject(raw, "Unexpected GitHub tag response shape")
    return payload


def _target(raw: dict, payload: dict) -> tuple[str, str]:
    target = payload.get("object")
    kind = target.get("type") if isinstance(target, dict) else None
    if kind not in ("commit", "tag", "tree", "blob"):
        _reject(raw, "Unexpected GitHub tag target type")
    try:
        return kind, github_fields.commit_sha(target.get("sha")).lower()
    except ValueError:
        _reject(raw, "Unexpected GitHub tag target SHA")


def _reject(raw: dict, message: str) -> NoReturn:
    with connect() as db:
        raw_repo.set_processing_status(db, raw["id"], "rejected")
    raise github.GitHubError(message)
