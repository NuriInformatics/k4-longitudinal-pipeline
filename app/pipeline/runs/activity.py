from collections.abc import Callable
from functools import partial
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app.config import Study
from app.database import sources as sources_repo
from app.database.github import pull_requests as pull_repo
from app.helpers import constants
from app.pipeline.runs.runner import execute
from app.pipeline.runs.runs import create_run
from app.pipeline.sources import SourceError


def collect_activity(
    db: Connection[DictRow],
    repository: str,
    study: Study,
    issue_run_id: str,
    progress: Callable[..., None],
    retry_seconds: int,
) -> dict:
    runs = {}
    for mode, stage in (
        ("issue-events", "ingest_issue_events"),
        ("pull-requests", "ingest_pull_requests"),
        ("reviews", "ingest_reviews"),
    ):
        progress(stage)
        run_id = sources_repo.find_batch_activity_run(
            db, repository, issue_run_id, mode
        )
        options = {}
        if mode == "reviews" and run_id is None:
            numbers = pull_repo.review_candidates(
                db, runs["pull-requests"]["run_id"], study.start, study.end_exclusive
            )
            if not numbers:
                progress(stage, state="no_candidates")
                runs[mode] = {"run_id": None, "tasks": 0, "unavailable": 0}
                continue
            options["pull_numbers"] = numbers
        if run_id is None:
            run_id = create_run(
                repository,
                constants.ISSUE_PAGE_SIZES[-1],
                mode,
                batch_issue_run_id=issue_run_id,
                **options,
            )
        runs[mode] = _consume(db, run_id, stage, progress, retry_seconds)
    return runs


def _consume(db, run_id: UUID | str, stage: str, progress, retry_seconds: int) -> dict:
    progress(stage, active_run_id=str(run_id))
    result = execute(
        run_id,
        max_pages=0,
        locked_db=db,
        progress=partial(progress, stage),
        retry_seconds=retry_seconds,
    )
    if result["status"] != "completed":
        raise SourceError(f"{stage}: ingestion belum selesai")
    tasks = result["tasks"]
    summary = {
        "run_id": str(run_id),
        "tasks": len(tasks),
        "unavailable": sum(task["status"] == "unavailable" for task in tasks),
    }
    if stage == "ingest_issue_events":
        summary["unmatched_events"] = sum(task["unmatched_events"] for task in tasks)
    progress(stage, state="completed", **summary)
    return summary
