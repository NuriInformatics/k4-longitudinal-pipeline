import json
from http import HTTPStatus

from psycopg import Connection
from psycopg.rows import DictRow

from app.database import pipeline as pipeline_repo
from app.database import raw as raw_repo
from app.database.connection import connect
from app.database.github import issue_events as event_repo
from app.database.github import operational
from app.database.github import pull_request_issue_links as link_repo
from app.database.github import pull_requests as pull_repo
from app.database.github import releases as release_repo
from app.database.github import reviews as review_repo
from app.database.github import study_observations as observations_repo
from app.ingestion.issues.issue_events import parse_issue_events
from app.ingestion.issues.issue_timeline import parse_link_evidence
from app.ingestion.pulls.pull_requests import parse_pull_requests
from app.ingestion.pulls.reviews import parse_reviews
from app.ingestion.releases.release_tags import resolve_tags
from app.ingestion.releases.releases import parse_releases
from app.ingestion.transport.github_retry import GitHubError


def load_and_integrate(
    raw: dict,
    resource: str,
    following: str | None,
    *,
    issue_id: int | None = None,
    pull_request_id: int | None = None,
    expected_repository_id: int | None = None,
) -> None:
    payload = json.loads(raw["response_body"])
    records = [payload] if resource == "repository" else payload
    if not isinstance(records, list) or any(
        not isinstance(item, dict) for item in records
    ):
        raise ValueError("Unexpected GitHub response shape")
    if resource == "repository" and expected_repository_id is not None:
        _check_repository(raw, records[0], expected_repository_id)
    elif resource == "issues":
        records = [item for item in records if "pull_request" not in item]
        _validate_issue_labels(records)
    elif resource == "issue_events":
        records = parse_issue_events(records, issue_id=issue_id)
    elif resource == "pull_requests":
        records = parse_pull_requests(records)
    elif resource == "reviews":
        records = parse_reviews(records)
    elif resource == "issue_timeline":
        records = parse_link_evidence(records, raw["repository"])

    if resource == "releases":
        _integrate_release_page(raw, parse_releases(records), following)
        return
    with connect() as db:
        _integrate_records(db, raw, resource, records, issue_id, pull_request_id)
        if resource in {"issues", "issue_events", "pull_requests", "reviews"}:
            observations_repo.mark_recorded(db, raw["id"])
        _finish_page(db, raw, following)


def _check_repository(raw: dict, item: dict, expected_id: int) -> None:
    name = item.get("full_name")
    if (
        type(item.get("id")) is int
        and item["id"] == expected_id
        and isinstance(name, str)
        and name.lower() == raw["repository"].lower()
        and item.get("private") is not True
    ):
        return
    with connect() as db:
        raw_repo.set_processing_status(db, raw["id"], "rejected")
    raise GitHubError("Repository metadata differs from the registered public source")


def _integrate_release_page(
    raw: dict, releases: list[dict], following: str | None
) -> None:
    resolutions, lookups = resolve_tags(raw, releases)
    records = [release | resolutions[release["tag_name"]] for release in releases]
    with connect() as db:
        release_repo.upsert_releases(db, records, raw)
        for lookup in lookups:
            status = (
                "processed" if lookup["http_status"] == HTTPStatus.OK else "http_error"
            )
            raw_repo.set_processing_status(db, lookup["id"], status)
        _finish_page(db, raw, following)


def _finish_page(db: Connection[DictRow], raw: dict, following: str | None) -> None:
    raw_repo.set_processing_status(db, raw["id"], "processed")
    pipeline_repo.advance_checkpoint(db, raw["task_id"], raw["id"], following)


def _integrate_records(
    db: Connection[DictRow],
    raw: dict,
    resource: str,
    records: list[dict],
    issue_id: int | None,
    pull_request_id: int | None,
) -> None:
    if resource == "repository":
        operational.upsert_repository(db, records[0], raw)
    elif resource == "issues":
        operational.upsert_issues(db, records, raw)
    elif resource == "pull_requests":
        pull_repo.upsert_pull_requests(db, records, raw)
    elif resource == "issue_events":
        _integrate_issue_events(db, records, raw, issue_id)
    elif resource == "reviews" and pull_request_id is not None:
        review_repo.upsert_reviews(db, records, raw, pull_request_id)
        if records:
            pipeline_repo.add_observed_reviews(db, raw["task_id"], len(records))
    elif resource == "issue_timeline" and issue_id is not None:
        if records:
            unmatched = link_repo.insert_links(db, records, raw, issue_id)
            pipeline_repo.add_link_event_counts(
                db, raw["task_id"], len(records) - unmatched, unmatched
            )
    else:
        raise ValueError("Unexpected GitHub resource or missing scope")


def _integrate_issue_events(
    db: Connection[DictRow], records: list[dict], raw: dict, issue_id: int | None
) -> None:
    unmatched = event_repo.insert_issue_events(db, records, raw)
    if issue_id is not None:
        if unmatched:
            raise ValueError("Reconciliation issue no longer matches the repository")
        if records:
            pipeline_repo.add_observed_events(db, raw["task_id"], len(records))
    elif unmatched:
        pipeline_repo.add_unmatched_events(db, raw["task_id"], unmatched)


def _validate_issue_labels(records: list[dict]) -> None:
    for item in records:
        labels = item.get("labels")
        if not isinstance(labels, list) or any(
            not isinstance(label, dict)
            or type(label.get("id")) is not int
            or not 0 < label["id"] < 2**63
            or not isinstance(label.get("name"), str)
            or not label["name"].strip()
            for label in labels
        ):
            raise ValueError("Unexpected GitHub issue labels")
