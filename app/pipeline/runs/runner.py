from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from http import HTTPStatus
from time import sleep
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app.database import pipeline as pipeline_repo
from app.database import raw as raw_repo
from app.database.connection import connect
from app.database.github import operational
from app.helpers import constants
from app.helpers.retry import RetryWindow
from app.ingestion.loading import load_and_integrate
from app.ingestion.transport.github import (
    GitHubError,
    fetch,
    next_page,
    resource_filters,
)
from app.ingestion.transport.rate_limit import GitHubCooldown
from app.pipeline.runs.runs import status


class InjectedFailure(RuntimeError):
    pass


class WorkerBusy(ValueError):
    def __init__(self, message: str, *, resource: str):
        super().__init__(message)
        self.resource = resource


def execute(
    run_id: str | UUID,
    max_pages: int = constants.DEFAULT_PILOT_MAX_PAGES,
    fail_after_raw: bool = False,
    *,
    locked_db: Connection[DictRow] | None = None,
    progress: Callable[..., None] | None = None,
    retry_seconds: int | None = None,
) -> dict:
    if max_pages < 0:
        raise ValueError("max_pages cannot be negative")
    current = status(run_id)
    if current["status"] == "completed":
        return current
    with repository_session(
        current["configuration"]["repository"], locked_db, worker=True
    ):
        current = status(run_id)
        if current["status"] == "completed":
            return current
        with connect() as db:
            pipeline_repo.set_run_status(db, run_id, "running")
        try:
            _run_pending_tasks(
                current, max_pages, fail_after_raw, progress, retry_seconds
            )
            _finish_run(run_id)
        except Exception:
            with connect() as db:
                pipeline_repo.set_run_status(db, run_id, "failed")
            raise
    return status(run_id)


@contextmanager
def repository_session(
    repository: str,
    locked_db: Connection[DictRow] | None = None,
    *,
    worker=False,
    wait_seconds: int | None = None,
    progress: Callable[..., None] | None = None,
):
    if locked_db is not None:
        yield locked_db
        return
    window = RetryWindow(wait_seconds)
    waiting_for = None
    with ExitStack() as stack:
        while True:
            window.remaining()
            try:
                db = stack.enter_context(_acquire_repository(repository, worker))
            except WorkerBusy as error:
                if wait_seconds is None:
                    raise
                window.fail(str(error))
                if progress and waiting_for != error.resource:
                    progress(constants.WORKER_WAIT_STAGE, resource=error.resource)
                waiting_for = error.resource
                sleep(min(window.remaining(), constants.WORKER_LOCK_POLL_SECONDS))
            else:
                break
        yield db


@contextmanager
def _acquire_repository(repository: str, worker: bool):
    with connect(autocommit=True) as db:
        if not pipeline_repo.try_repository_lock(db, repository):
            raise WorkerBusy("Lock repositori masih sibuk", resource="repository")
        if worker and not pipeline_repo.try_worker_slot(db):
            raise WorkerBusy("Semua slot worker masih sibuk", resource="slot")
        yield db


def _run_pending_tasks(
    current, max_pages, fail_after_raw, progress, retry_seconds
) -> None:
    configuration = current["configuration"]
    remaining = max_pages
    for task in sorted(
        current["tasks"], key=lambda item: item["resource"] != "repository"
    ):
        if task["status"] in {"completed", "unavailable"}:
            continue
        is_paged = task["resource"] != "repository"
        if is_paged and max_pages and remaining == 0:
            break
        filters = resource_filters(
            task["resource"],
            configuration["page_size"],
            configuration.get("issues_since"),
        )
        used = process_task(
            task,
            remaining,
            fail_after_raw,
            filters=filters,
            expected_repository_id=configuration.get("repository_id"),
            progress=progress,
            retry_seconds=retry_seconds,
        )
        if is_paged and max_pages:
            remaining -= used


def process_task(
    task: dict,
    max_pages: int,
    fail_after_raw: bool,
    *,
    filters: dict[str, str | int],
    expected_repository_id: int | None = None,
    progress: Callable[..., None] | None = None,
    retry_seconds: int | None = None,
) -> int:
    task_id = task["id"]
    with connect() as db:
        pipeline_repo.start_task_attempt(db, task_id)

    try:
        task_status, used = _process_pages(
            task,
            max_pages,
            fail_after_raw,
            filters,
            expected_repository_id,
            progress,
            retry_seconds,
        )
        if task_status != "unavailable":
            with connect() as db:
                pipeline_repo.set_task_status(db, task_id, task_status)
        return used
    except Exception as error:
        with connect() as db:
            pipeline_repo.set_task_status(
                db, task_id, "failed", error=type(error).__name__
            )
        raise


def _process_pages(
    task: dict,
    max_pages: int,
    fail_after_raw: bool,
    filters: dict[str, str | int],
    expected_repository_id: int | None,
    progress: Callable[..., None] | None,
    retry_seconds: int | None,
) -> tuple[str, int]:
    resource = task["resource"]
    repository = task["repository"]
    repository_id = None
    if resource != "repository":
        with connect() as db:
            repository_id = operational.require_repository_id(db, repository)
        if (
            expected_repository_id is not None
            and repository_id != expected_repository_id
        ):
            raise GitHubError("Stored repository ID differs from registered source")

    count = 0
    while True:
        checkpoint, raw = _read_page_state(task["id"])
        if checkpoint["status"] == "completed":
            return "completed", count

        if progress is not None:
            progress(
                resource=resource,
                page=count + 1,
                state="replay" if raw else "fetch",
                parent=_parent_number(task),
            )
        if not raw:
            raw = _fetch_page(
                task, checkpoint, repository_id, fail_after_raw, progress, retry_seconds
            )

        if _parent_number(task) is not None and raw["http_status"] in {
            HTTPStatus.NOT_FOUND,
            HTTPStatus.GONE,
        }:
            _mark_unavailable(raw)
            return "unavailable", count + 1

        following = (
            _continuation(raw, task, repository_id, filters)
            if repository_id is not None
            else None
        )
        load_and_integrate(
            raw,
            resource,
            following,
            issue_id=task["issue_id"],
            pull_request_id=task["pull_request_id"],
            expected_repository_id=expected_repository_id,
        )
        count += 1
        if following and max_pages and count >= max_pages:
            return "paused", count


def _parent_number(task: dict) -> int | None:
    return task["issue_number"] or task["pull_request_number"]


def _mark_unavailable(raw: dict) -> None:
    with connect() as db:
        raw_repo.set_processing_status(db, raw["id"], "http_error")
        pipeline_repo.advance_checkpoint(db, raw["task_id"], raw["id"], None)
        pipeline_repo.set_task_status(
            db, raw["task_id"], "unavailable", error=f"HTTP {raw['http_status']}"
        )


def _continuation(
    raw: dict, task: dict, repository_id: int, filters: dict[str, str | int]
) -> str | None:
    try:
        following = next_page(
            raw["response_headers"].get("link", ""),
            task["repository"],
            repository_id,
            filters,
            resource=task["resource"],
            parent_number=_parent_number(task),
        )
        if following == raw["endpoint"]:
            raise GitHubError("GitHub returned a repeated pagination URL")
        return following
    except GitHubError:
        with connect() as db:
            raw_repo.set_processing_status(db, raw["id"], "rejected")
        raise


def _read_page_state(task_id: UUID) -> tuple[dict, dict | None]:
    with connect() as db:
        checkpoint = pipeline_repo.get_checkpoint(db, task_id)
        raw = raw_repo.find_pending_response(db, task_id)
    return checkpoint, raw


def _fetch_page(
    task: dict,
    checkpoint: dict,
    repository_id: int | None,
    fail_after_raw: bool,
    progress: Callable[..., None] | None,
    retry_seconds: int | None,
) -> dict:
    response_id, _ = fetch(
        task["id"],
        task["repository"],
        checkpoint["next_url"],
        checkpoint["next_params"],
        resource=task["resource"],
        repository_id=repository_id,
        parent_number=_parent_number(task),
        cooldown=GitHubCooldown(progress),
        retry_seconds=retry_seconds,
    )
    if fail_after_raw:
        raise InjectedFailure("Controlled failure after raw persistence")
    with connect() as db:
        return raw_repo.get_response(db, response_id)


def _finish_run(run_id: str | UUID) -> None:
    with connect() as db:
        pending = pipeline_repo.has_unfinished_tasks(db, run_id)
        pipeline_repo.set_run_status(db, run_id, "paused" if pending else "completed")
