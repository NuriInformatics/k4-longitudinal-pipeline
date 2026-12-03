from datetime import UTC, datetime, time
from pathlib import Path

from app.code_analysis import git
from app.config import load_study
from app.database import pipeline as pipeline_repo
from app.database.code_analysis import git_history as history_repo
from app.database.connection import connect
from app.database.github import operational
from app.pipeline.runs.runner import WorkerBusy
from app.pipeline.studies import store_study


def ingest_history(repository: str, path: Path, ref: str) -> dict:
    study = load_study()
    if repository not in study.repositories:
        raise git.GitHistoryError("Repository is not configured in the study")
    git_dir = git.open_repository(path, repository)
    tip = git.resolve_tip(git_dir, ref)
    observed_at = datetime.now(UTC)

    with connect(autocommit=True) as db:
        if not pipeline_repo.try_repository_lock(db, repository):
            raise WorkerBusy("Repository is in use; retry the Git history scan later")
        with db.transaction():
            repository_id = operational.require_repository_id(db, repository)
            study_id = store_study(db, study)
            previous = history_repo.find_scan(db, study_id, repository_id, ref, tip)
        if previous is not None:
            return {**previous, "repository": repository, "reused": True}

        start = datetime.combine(study.start, time.min, UTC)
        end = datetime.combine(study.end_exclusive, time.min, UTC)
        commits = git.read_commits(git_dir, tip, start, end)
        with db.transaction():
            scan_id = history_repo.insert_scan(
                db, study_id, repository_id, ref, tip, observed_at
            )
            history_repo.insert_scan_commits(
                db, scan_id, repository_id, commits, observed_at
            )
    return {
        "id": scan_id,
        "study_id": study_id,
        "repository_id": repository_id,
        "repository": repository,
        "ref": ref,
        "tip_sha": tip,
        "observed_at": observed_at,
        "commit_count": len(commits),
        "reused": False,
    }
