from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app.database import operational
from app.database import pipeline as pipeline_repo
from app.database import raw as raw_repo
from app.database.connection import connect
from app.helpers import constants
from app.ingestion.github import GitHubError, fetch, next_page, resource_filters
from app.ingestion.loading import load_and_integrate
from app.ingestion.rate_limit import GitHubCooldown
from app.pipeline.runs import status


class InjectedFailure(RuntimeError):
    pass


class WorkerBusy(ValueError):
    pass


def execute(
    run_id: str | UUID,
    max_pages: int = constants.DEFAULT_PILOT_MAX_PAGES,
    fail_after_raw: bool = False,
) -> dict:
    if max_pages < 0:
        raise ValueError("max_pages cannot be negative")
    with connect(autocommit=True) as lock:
        current = status(run_id)
        if current["status"] == "completed":
            return current

        _acquire_locks(lock, current["configuration"]["repository"])
        with connect() as db:
            pipeline_repo.set_run_status(db, run_id, "running")
        try:
            _run_pending_tasks(current, max_pages, fail_after_raw)
            _finish_run(run_id)
        except Exception:
            with connect() as db:
                pipeline_repo.set_run_status(db, run_id, "failed")
            raise
    return status(run_id)


# One repository per worker; two global slots cap concurrent GitHub requests.
def _acquire_locks(lock: Connection[DictRow], repository: str) -> None:
    if not pipeline_repo.try_repository_lock(lock, repository):
        raise WorkerBusy("Repository is in use; resume the same run later")
    if not pipeline_repo.try_worker_slot(lock):
        raise WorkerBusy("Both worker slots are busy; resume the same run later")


def _run_pending_tasks(current: dict, max_pages: int, fail_after_raw: bool) -> None:
    configuration = current["configuration"]
    for task in sorted(
        current["tasks"], key=lambda item: item["resource"] != "repository"
    ):
        if task["status"] == "completed":
            continue
        filters = resource_filters(
            task["resource"],
            configuration["page_size"],
            configuration.get("issues_since"),
        )
        process_task(task, max_pages, fail_after_raw, filters=filters)


def process_task(
    task: dict, max_pages: int, fail_after_raw: bool, *, filters: dict[str, str | int]
) -> None:
    task_id = task["id"]
    with connect() as db:
        pipeline_repo.start_task_attempt(db, task_id)

    try:
        task_status = _process_pages(task, max_pages, fail_after_raw, filters=filters)
        with connect() as db:
            pipeline_repo.set_task_status(db, task_id, task_status)
    except Exception as error:
        with connect() as db:
            pipeline_repo.set_task_status(
                db, task_id, "failed", error=type(error).__name__
            )
        raise


def _process_pages(
    task: dict, max_pages: int, fail_after_raw: bool, *, filters: dict[str, str | int]
) -> str:
    resource = task["resource"]
    repository = task["repository"]
    repository_id = None
    if resource != "repository":
        with connect() as db:
            repository_id = operational.require_repository_id(db, repository)

    count = 0
    while True:
        checkpoint, raw = _read_page_state(task["id"])
        if checkpoint["status"] == "completed":
            return "completed"

        if not raw:
            raw = _fetch_page(task, checkpoint, repository_id, fail_after_raw)

        following = (
            _continuation(raw, task, repository_id, filters)
            if repository_id is not None
            else None
        )
        load_and_integrate(raw, resource, following)
        count += 1
        if following and max_pages and count >= max_pages:
            return "paused"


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
    task: dict, checkpoint: dict, repository_id: int | None, fail_after_raw: bool
) -> dict:
    response_id, _ = fetch(
        task["id"],
        task["repository"],
        checkpoint["next_url"],
        checkpoint["next_params"],
        resource=task["resource"],
        repository_id=repository_id,
        cooldown=GitHubCooldown(),
    )
    if fail_after_raw:
        raise InjectedFailure("Controlled failure after raw persistence")
    with connect() as db:
        return raw_repo.get_response(db, response_id)


def _finish_run(run_id: str | UUID) -> None:
    with connect() as db:
        pending = pipeline_repo.has_unfinished_tasks(db, run_id)
        pipeline_repo.set_run_status(db, run_id, "paused" if pending else "completed")
