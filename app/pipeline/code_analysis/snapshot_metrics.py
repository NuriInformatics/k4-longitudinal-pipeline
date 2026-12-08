import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from psycopg import Connection
from psycopg.rows import DictRow

from app.code_analysis import git, metrics
from app.code_analysis.churn import monthly_churn
from app.config import load_bug_report_labels, load_study
from app.database.code_analysis import git_history as history_repo
from app.database.code_analysis import snapshot_metrics as metrics_repo
from app.database.github import operational
from app.pipeline.datasets.issue_audit import IssueAudit
from app.pipeline.datasets.issue_coverage import IssueCoverage
from app.pipeline.datasets.monthly_dataset import build_version
from app.pipeline.runs.runner import repository_session


def store_metrics(
    repository: str,
    path: Path,
    ref: str,
    *,
    versioned: bool = False,
    audits: tuple[IssueAudit, ...] = (),
    coverage: tuple[IssueCoverage, ...] = (),
    pin: dict | None = None,
    activity: dict | None = None,
    locked_db: Connection[DictRow] | None = None,
    progress: Callable[..., None] | None = None,
) -> dict:
    study = load_study()
    git_dir, pathspecs, plan = metrics.prepare_metrics(study, repository, path, ref)
    bug_labels = load_bug_report_labels(plan["repository"]) if versioned else ()
    configuration = _configuration(plan, pathspecs)
    fingerprint = hashlib.sha256(
        json.dumps(configuration, sort_keys=True).encode()
    ).hexdigest()
    results = {}
    with repository_session(repository, locked_db) as db:
        repository_id = operational.require_repository_id(db, repository)
        shas = list(metrics.snapshot_shas(plan["snapshots"]))
        for index, sha in enumerate(shas, 1):
            if progress is not None:
                progress(
                    "snapshot_metrics", snapshot=f"{index}/{len(shas)}", sha=sha[:12]
                )
            results[sha] = _store_snapshot(
                db, repository_id, git_dir, sha, configuration, fingerprint
            )
        result = {**plan, "config_hash": fingerprint, "snapshot_metrics": results}
        if pin is not None:
            result["pin"] = pin
        if activity is not None:
            result["activity_collection"] = activity
        if versioned:
            if progress is not None:
                progress("monthly_churn")
            history = git.first_parent_dates(git_dir, plan["tip_sha"])
            churn = monthly_churn(
                git_dir, history, study.start, study.end_exclusive, pathspecs
            )
            if progress is not None:
                progress("freeze_dataset")
            result.update(
                build_version(
                    db,
                    study,
                    repository_id,
                    result,
                    churn,
                    audits,
                    bug_labels,
                    coverage,
                )
            )
    return result


def _configuration(plan: dict, pathspecs: list[str]) -> dict:
    keys = (
        "tool",
        "tool_version",
        "analyzer_sha256",
        "git_version",
        "source_scope_version",
        "source_roots",
        "analysis_config_sha256",
    )
    return {key: plan[key] for key in keys} | {
        "metrics_version": 1,
        "pathspecs": pathspecs,
    }


def _store_snapshot(
    db: Connection[DictRow],
    repository_id: int,
    git_dir: Path,
    sha: str,
    configuration: dict,
    fingerprint: str,
) -> dict:
    commit_id = history_repo.find_commit_id(db, repository_id, sha)
    if commit_id is not None:
        cached = metrics_repo.find_result(db, commit_id, configuration, fingerprint)
        if cached is not None:
            return {**cached, "reused": True}

    started_at = datetime.now(UTC)
    result = metrics.measure_snapshot(
        git_dir, sha, configuration["pathspecs"], configuration["tool_version"]
    )
    commit = git.read_commit(git_dir, sha) if commit_id is None else None
    with db.transaction():
        if commit is not None:
            commit_id = history_repo.store_commit(db, repository_id, commit, started_at)
        row = metrics_repo.insert_result(
            db, commit_id, configuration, fingerprint, started_at, result
        )
    return {**row, "reused": False}
