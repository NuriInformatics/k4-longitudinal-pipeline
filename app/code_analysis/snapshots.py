from datetime import UTC, date, datetime, time
from pathlib import Path

from app.code_analysis import git
from app.config import load_study


def plan_snapshots(repository: str, path: Path, ref: str) -> dict:
    study = load_study()
    if repository not in study.repositories:
        raise git.GitHistoryError("Repository is not configured in the study")
    git_dir = git.open_repository(path, repository)
    tip = git.resolve_tip(git_dir, ref)
    history = git.first_parent_dates(git_dir, tip)
    return {
        "repository": repository,
        "ref": ref,
        "tip_sha": tip,
        "snapshots": select_month_ends(history, study.start, study.end_exclusive),
    }


def select_month_ends(
    history: list[tuple[str, datetime]], start: date, end_exclusive: date
) -> list[dict]:
    snapshots = []
    month = start
    while month < end_exclusive:
        next_month = (
            date(month.year + 1, 1, 1)
            if month.month == 12
            else date(month.year, month.month + 1, 1)
        )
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
        month = next_month
    return snapshots
