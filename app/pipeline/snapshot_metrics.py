import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from psycopg import Connection
from psycopg.rows import DictRow

from app.code_analysis import git, metrics
from app.code_analysis.churn import monthly_churn
from app.config import Study, load_study
from app.database import dataset_months as months_repo
from app.database import dataset_snapshots as dataset_repo
from app.database import git_history as history_repo
from app.database import operational
from app.database import pipeline as pipeline_repo
from app.database import snapshot_metrics as metrics_repo
from app.database.connection import connect
from app.pipeline.runner import WorkerBusy
from app.pipeline.studies import store_study

_TRANSFORM_VERSION = "pilot-month-v2"
_SELECTION_RULE = "first-parent-before-next-month-utc-v1"


def store_metrics(
    repository: str, path: Path, ref: str, *, versioned: bool = False
) -> dict:
    study = load_study()
    git_dir, pathspecs, plan = metrics.prepare_metrics(study, repository, path, ref)
    configuration = _configuration(plan, pathspecs)
    fingerprint = hashlib.sha256(
        json.dumps(configuration, sort_keys=True).encode()
    ).hexdigest()
    results = {}
    with connect(autocommit=True) as db:
        if not pipeline_repo.try_repository_lock(db, repository):
            raise WorkerBusy("Repository is in use; retry snapshot metrics later")
        repository_id = operational.require_repository_id(db, repository)
        for sha in metrics.snapshot_shas(plan["snapshots"]):
            results[sha] = _store_snapshot(
                db, repository_id, git_dir, sha, configuration, fingerprint
            )
        result = {**plan, "config_hash": fingerprint, "snapshot_metrics": results}
        if versioned:
            history = git.first_parent_dates(git_dir, plan["tip_sha"])
            churn = monthly_churn(
                git_dir, history, study.start, study.end_exclusive, pathspecs
            )
            result.update(_build_version(db, study, repository_id, result, churn))
    return result


def _build_version(
    db: Connection[DictRow],
    study: Study,
    repository_id: int,
    plan: dict,
    churn: list[dict],
) -> dict:
    manifest = {
        key: plan[key]
        for key in (
            "repository",
            "ref",
            "tip_sha",
            "config_hash",
            "analysis_config_sha256",
            "git_version",
            "source_scope_version",
            "source_roots",
        )
    }
    manifest["churn_rule"] = "first-parent-numstat-v1"
    repository = plan["repository"]
    bug_label = "bug" if repository.lower() == "elysiajs/elysia" else None
    with db.transaction():
        study_id = store_study(db, study)
        issue_input = months_repo.issue_input_manifest(db, study_id, repository)
        if bug_label is not None:
            issue_input["bug_label_rule"] = {
                "version": 1,
                "name": bug_label,
                "basis": "exact-name-in-frozen-issue-observation",
            }
        manifest["issue_input"] = issue_input
        version_id = dataset_repo.insert_version(
            db, study_id, _TRANSFORM_VERSION, manifest
        )
        dataset_repo.insert_snapshots(
            db,
            version_id,
            repository_id,
            _SELECTION_RULE,
            plan["snapshots"],
            plan["snapshot_metrics"],
        )
        months_repo.insert_churn(db, version_id, repository_id, churn)
        months_repo.freeze_issue_inputs(db, version_id, study_id, repository, bug_label)
        features = months_repo.read_months(db, version_id)
    return {
        "dataset_version_id": version_id,
        "input_manifest": manifest,
        "code_features": features,
    }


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
