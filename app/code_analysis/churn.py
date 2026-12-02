from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from app.code_analysis import git
from app.code_analysis.snapshots import open_study_revision, select_month_ends
from app.code_analysis.source_scope import load_source_scope
from app.config import load_study


@dataclass
class Churn:
    additions: int = 0
    deletions: int = 0
    binary_changes: int = 0
    failed_diffs: int = 0
    commits: int = 0

    def summary(self, available: bool) -> dict:
        status = "complete"
        if not available:
            status = "no_eligible_commit"
        elif self.binary_changes or self.failed_diffs:
            status = "partial"
        complete = status == "complete"
        return {
            "status": status,
            "first_parent_commits": self.commits,
            "additions": self.additions if complete else None,
            "deletions": self.deletions if complete else None,
            "churn": self.additions + self.deletions if complete else None,
            "binary_changes": self.binary_changes,
            "failed_diffs": self.failed_diffs,
        }


def measure_churn(repository: str, path: Path, ref: str) -> dict:
    study = load_study()
    git_dir, tip = open_study_revision(study, repository, path, ref)
    pathspecs, scope = load_source_scope(repository)
    history = git.first_parent_dates(git_dir, tip)
    months = _monthly_churn(
        git_dir, history, study.start, study.end_exclusive, pathspecs
    )
    return {
        "repository": repository,
        "ref": ref,
        "tip_sha": tip,
        "git_version": git.git_version(git_dir),
        **scope,
        "months": months,
    }


def _monthly_churn(
    git_dir: Path,
    history: list[tuple[str, datetime]],
    start: date,
    end: date,
    pathspecs: list[str],
) -> list[dict]:
    snapshots = select_month_ends(history, start, end)
    totals = {row["month"]: Churn() for row in snapshots}
    for index, (sha, stamp) in enumerate(history):
        month = stamp.date().replace(day=1).isoformat()
        if month in totals:
            parent = history[index + 1][0] if index + 1 < len(history) else None
            _add_diff(totals[month], git_dir, sha, parent, pathspecs)
    return [
        {
            "month": row["month"],
            **totals[row["month"]].summary(row["commit_sha"] is not None),
        }
        for row in snapshots
    ]


def _add_diff(
    total: Churn, git_dir: Path, sha: str, parent: str | None, pathspecs: list[str]
) -> None:
    total.commits += 1
    try:
        stats = parse_numstat(git.first_parent_numstat(git_dir, sha, parent, pathspecs))
    except git.GitHistoryError:
        total.failed_diffs += 1
        return
    total.additions += stats.additions
    total.deletions += stats.deletions
    total.binary_changes += stats.binary_changes


def parse_numstat(data: bytes) -> Churn:
    total = Churn()
    if not data:
        return total
    records = data.split(b"\0")
    if records.pop() != b"":
        raise git.GitHistoryError("Incomplete Git numstat record")
    fields = iter(records)
    try:
        for record in fields:
            added, deleted, path = record.split(b"\t", 2)
            if not path and not all((next(fields), next(fields))):
                raise ValueError("Missing Git rename path")
            if (added, deleted) == (b"-", b"-"):
                total.binary_changes += 1
            else:
                if not added.isdigit() or not deleted.isdigit():
                    raise ValueError("Invalid Git line count")
                total.additions += int(added)
                total.deletions += int(deleted)
    except (ValueError, StopIteration):
        raise git.GitHistoryError("Invalid Git numstat data") from None
    return total
