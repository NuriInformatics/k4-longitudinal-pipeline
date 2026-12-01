import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import DictRow

from app.config import load_study
from app.database import issue_events as event_repo
from app.database import pipeline as pipeline_repo
from app.database.connection import connect
from app.helpers import constants
from app.ingestion.github import resource_filters, resource_url


class MissingIssueBaseline(ValueError):
    pass


class InvalidIssueSelection(ValueError):
    pass


# Overlap the last completed run's start to tolerate small clock and visibility delays.
def issue_since(db: Connection[DictRow], study_id: UUID, repository: str) -> str:
    started_at = _require_issue_baseline(db, study_id, repository)
    since = started_at.astimezone(UTC) - timedelta(minutes=5)
    return since.strftime("%Y-%m-%dT%H:%M:%SZ")


def _require_issue_baseline(
    db: Connection[DictRow], study_id: UUID, repository: str
) -> datetime:
    started_at = pipeline_repo.latest_completed_issue_run_start(
        db, study_id, repository
    )
    if started_at is None:
        raise MissingIssueBaseline(
            "Selesaikan initial untuk repositori ini sebelum menjalankan sinkronisasi."
        )
    return started_at


def create_run(
    repository: str,
    page_size: int = constants.DEFAULT_ISSUE_PAGE_SIZE,
    mode: str = "initial",
    *,
    issue_numbers: list[int] | None = None,
) -> str:
    study = load_study()
    if repository not in study.repositories:
        raise ValueError("Repository is not configured in the study")
    page_sizes = constants.ISSUE_PAGE_SIZES
    if page_size not in page_sizes:
        raise ValueError(
            f"Page size must be between {page_sizes[0]} and {page_sizes[-1]}"
        )

    definition = study.model_dump(mode="json")
    fingerprint = hashlib.sha256(
        json.dumps(definition, sort_keys=True).encode()
    ).hexdigest()
    run_id = str(uuid4())
    configuration = {
        "repository": repository,
        "page_size": page_size,
        "coverage": "pilot",
    }

    with connect() as db:
        study_id = pipeline_repo.store_study(db, fingerprint, definition)
        resources = ("repository", "issues")
        if mode == "incremental":
            configuration["issues_since"] = issue_since(db, study_id, repository)
        elif mode == "pull-requests":
            resources = ("repository", "pull_requests")
        elif mode == "issue-events":
            _require_issue_baseline(db, study_id, repository)
            resources = ("issue_events",)
        elif mode == "reconcile-issue-events":
            _require_issue_baseline(db, study_id, repository)
            configuration["coverage"] = "selected_issues"

        pipeline_repo.insert_run(db, run_id, study_id, mode, configuration)
        if mode == "reconcile-issue-events":
            _create_issue_event_tasks(db, run_id, configuration, issue_numbers)
        else:
            for resource in resources:
                _create_task(db, run_id, resource, configuration)
    return run_id


def _create_issue_event_tasks(
    db: Connection[DictRow], run_id: str, configuration: dict, numbers: list[int] | None
) -> None:
    if not numbers or any(type(n) is not int or not 0 < n < 2**31 for n in numbers):
        raise InvalidIssueSelection("Masukkan nomor issue positif yang valid.")
    issues = event_repo.list_issues(db, configuration["repository"], numbers)
    missing = sorted(set(numbers) - {issue["number"] for issue in issues})
    if missing:
        raise InvalidIssueSelection(f"Issue belum terintegrasi di repo ini: {missing}")
    for issue in issues:
        _create_task(db, run_id, "issue_events", configuration, issue=issue)


def _create_task(
    db: Connection[DictRow],
    run_id: str,
    resource: str,
    configuration: dict,
    *,
    issue: dict | None = None,
) -> None:
    task_id = str(uuid4())
    repository = configuration["repository"]
    pipeline_repo.insert_task(
        db, task_id, run_id, repository, resource, issue["id"] if issue else None
    )

    url = resource_url(
        repository, resource, issue_number=issue["number"] if issue else None
    )
    params = resource_filters(
        resource, configuration["page_size"], configuration.get("issues_since")
    )
    pipeline_repo.insert_checkpoint(db, task_id, url, params)


def status(run_id: str | UUID) -> dict:
    with connect() as db:
        run = pipeline_repo.get_run(db, run_id)
        if not run:
            raise ValueError("Run not found")
        run["tasks"] = pipeline_repo.list_tasks(db, run_id)
    return run
