from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import DictRow

from app.config import Study, load_study
from app.database import pipeline as pipeline_repo
from app.database.connection import connect
from app.database.github import issue_events as event_repo
from app.database.github import pull_requests as pull_repo
from app.helpers import constants
from app.ingestion.transport.github import resource_filters, resource_url
from app.pipeline.sources import require_active_source
from app.pipeline.studies import store_study


class MissingIssueBaseline(ValueError):
    pass


class InvalidSelection(ValueError):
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
    pull_numbers: list[int] | None = None,
    batch_issue_run_id: str | None = None,
) -> str:
    study = load_study()
    page_sizes = constants.ISSUE_PAGE_SIZES
    if page_size not in page_sizes:
        raise ValueError(
            f"Page size must be between {page_sizes[0]} and {page_sizes[-1]}"
        )

    run_id = str(uuid4())
    with connect() as db:
        source = require_active_source(db, repository)
        repository, study = _study_context(study, source["full_name"])
        configuration = {
            "repository": repository,
            "repository_id": source["github_id"],
            "page_size": page_size,
            "coverage": "pilot",
        }
        if batch_issue_run_id is not None:
            configuration["batch_issue_run_id"] = batch_issue_run_id
        study_id = store_study(db, study)
        tasks = _plan_tasks(
            db, study_id, mode, configuration, issue_numbers, pull_numbers
        )
        pipeline_repo.insert_run(db, run_id, study_id, mode, configuration)
        for resource, parent in tasks:
            _create_task(db, run_id, resource, configuration, parent=parent)
    return run_id


def _study_context(study: Study, full_name: str) -> tuple[str, Study]:
    for member in study.repositories:
        if member.lower() == full_name.lower():
            return member, study
    repository = full_name.lower()
    return repository, study.model_copy(update={"repositories": [repository]})


def _plan_tasks(
    db: Connection[DictRow],
    study_id: UUID,
    mode: str,
    configuration: dict,
    issue_numbers: list[int] | None,
    pull_numbers: list[int] | None,
) -> list[tuple[str, dict | None]]:
    repository = configuration["repository"]
    if mode == "incremental":
        configuration["issues_since"] = issue_since(db, study_id, repository)
    if mode in {"issue-events", "reconcile-issue-events"}:
        _require_issue_baseline(db, study_id, repository)
    if mode == "issue-events":
        return [("issue_events", None)]
    if mode in {"pull-requests", "releases"}:
        return [("repository", None), (mode.replace("-", "_"), None)]
    if mode in {"reconcile-issue-events", "link-pr-issues"}:
        configuration["coverage"] = "selected_issues"
        numbers = _valid_numbers(issue_numbers)
        issues = event_repo.list_issues(db, repository, numbers)
        _require_all_selected("Issue", numbers, issues)
        resource = "issue_timeline" if mode == "link-pr-issues" else "issue_events"
        return [(resource, issue) for issue in issues]
    if mode == "reviews":
        configuration["coverage"] = "selected_pull_requests"
        numbers = _valid_numbers(pull_numbers)
        pulls = pull_repo.list_pull_requests(db, repository, numbers)
        _require_all_selected("PR", numbers, pulls)
        return [("reviews", pull) for pull in pulls]
    return [("repository", None), ("issues", None)]


def _valid_numbers(numbers: list[int] | None) -> list[int]:
    if not numbers or any(type(n) is not int or not 0 < n < 2**31 for n in numbers):
        raise InvalidSelection("Masukkan nomor positif yang valid.")
    return numbers


def _require_all_selected(kind: str, numbers: list[int], parents: list[dict]) -> None:
    missing = sorted(set(numbers) - {parent["number"] for parent in parents})
    if missing:
        raise InvalidSelection(f"{kind} belum terintegrasi di repo ini: {missing}")


def _create_task(
    db: Connection[DictRow],
    run_id: str,
    resource: str,
    configuration: dict,
    *,
    parent: dict | None = None,
) -> None:
    task_id = str(uuid4())
    repository = configuration["repository"]
    parent_id = parent["id"] if parent else None
    pipeline_repo.insert_task(
        db,
        task_id,
        run_id,
        repository,
        resource,
        issue_id=parent_id if resource in {"issue_events", "issue_timeline"} else None,
        pull_request_id=parent_id if resource == "reviews" else None,
    )

    url = resource_url(
        repository, resource, parent_number=parent["number"] if parent else None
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
