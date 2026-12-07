from datetime import UTC, date, datetime, time
from pathlib import Path

from app.code_analysis import git
from app.config import Study, load_study


def plan_snapshots(repository: str, path: Path, ref: str) -> dict:
    study = load_study()
    git_dir, tip = open_study_revision(study, repository, path, ref)
    return {
        "repository": repository,
        "ref": ref,
        "tip_sha": tip,
        "snapshots": monthly_snapshots(study, git_dir, tip),
    }


def open_study_revision(
    study: Study, repository: str, path: Path, ref: str
) -> tuple[Path, str]:
    if repository not in study.repositories:
        raise git.GitHistoryError("Repository is not configured in the study")
    git_dir = git.open_repository(path, repository)
    return git_dir, git.resolve_tip(git_dir, ref)


def monthly_snapshots(study: Study, git_dir: Path, tip: str) -> list[dict]:
    history = git.first_parent_dates(git_dir, tip)
    return select_month_ends(history, study.start, study.end_exclusive)


def select_month_ends(
    history: list[tuple[str, datetime]], start: date, end_exclusive: date
) -> list[dict]:
    snapshots = []
    for month, next_month in month_windows(start, end_exclusive):
        cutoff = datetime.combine(next_month, time.min, UTC)
        sha, committed_at = next(
            ((sha, stamp) for sha, stamp in history if stamp < cutoff),
            (None, None),
        )
        snapshots.append(
            {
                "month": month.isoformat(),
                "commit_sha": sha,
                "committed_at": committed_at,
                "status": "selected" if sha else "no_eligible_commit",
            }
        )
    return snapshots


def month_windows(start: date, end_exclusive: date):
    month = start
    while month < end_exclusive:
        following = (
            date(month.year + 1, 1, 1)
            if month.month == 12
            else date(month.year, month.month + 1, 1)
        )
        yield month, following
        month = following
