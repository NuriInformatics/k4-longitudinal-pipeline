import hashlib
import json
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app.config import Study
from app.database.code_analysis import git_history as history_repo
from app.database.datasets import dataset_activity as activity_repo
from app.database.datasets import dataset_months as months_repo
from app.database.datasets import dataset_snapshots as snapshots_repo
from app.database.github import study_observations
from app.pipeline.datasets.issue_audit import (
    IssueAudit,
    IssueAuditError,
    verify_issue_audit,
)
from app.pipeline.datasets.issue_coverage import (
    IssueCoverage,
    coverage_by_month,
    verify_coverage,
)
from app.pipeline.studies import store_study

_TRANSFORM_VERSION = "pilot-month-v6"
_SELECTION_RULE = "first-parent-before-next-month-utc-v1"


class StudyObservationError(ValueError):
    pass


def build_version(
    db: Connection[DictRow],
    study: Study,
    repository_id: int,
    plan: dict,
    churn: list[dict],
    audits: tuple[IssueAudit, ...],
    bug_labels: tuple[str, ...],
    coverage: tuple[IssueCoverage, ...],
) -> dict:
    audit_months = _audit_months(plan, audits)
    coverage_months = coverage_by_month(plan, coverage)
    with db.transaction():
        study_id = store_study(db, study)
        if not study_observations.all_pages_recorded(db, study_id, plan["repository"]):
            raise StudyObservationError(
                "Data studi lama belum memiliki provenance per halaman; gunakan studi baru "
                "dan ambil ulang data atau pulihkan observasi lama sebelum membangun dataset."
            )
        scan = history_repo.find_scan(
            db, study_id, repository_id, plan["ref"], plan["tip_sha"]
        )
        scan_id = None if scan is None else scan["id"]
        manifest = _manifest(db, study_id, plan, bug_labels, scan_id)
        if audit_months:
            manifest["issue_input"]["audited_months"] = sorted(audit_months)
        if coverage_months:
            manifest["issue_input"]["issue_ids_verified_months"] = sorted(
                coverage_months
            )
        version_id = snapshots_repo.insert_version(
            db, study_id, _TRANSFORM_VERSION, manifest, scan_id
        )
        _freeze_inputs(db, version_id, study_id, repository_id, plan, churn, bug_labels)
        for month, entry in coverage_months.items():
            observed = activity_repo.issue_response_ids(db, version_id, month)
            row = verify_coverage(entry, observed, manifest["issue_input"]["coverage"])
            activity_repo.insert_issue_coverage(
                db, version_id, repository_id, month, row
            )
        for month, audit in audit_months.items():
            _store_audit(
                db,
                version_id,
                repository_id,
                month,
                audit,
                manifest["issue_input"]["coverage"],
            )
        _publish_version(db, version_id)
        features = months_repo.read_months(db, version_id)
        pairs = activity_repo.read_pairs(db, version_id)
    return {
        "dataset_version_id": version_id,
        "input_manifest": manifest,
        "code_features": features,
        "churn_bug_pairs": pairs,
    }


# Historical cutoffs must follow the order versions become visible.
def _publish_version(db, version_id):
    activity_repo.lock_publication(db)
    snapshots_repo.mark_built(db, version_id)
    activity_repo.refresh_features(db)


def _freeze_inputs(db, version_id, study_id, repository_id, plan, churn, bug_labels):
    repository = plan["repository"]
    snapshots_repo.insert_snapshots(
        db,
        version_id,
        repository_id,
        _SELECTION_RULE,
        plan["snapshots"],
        plan["snapshot_metrics"],
    )
    months_repo.insert_churn(db, version_id, repository_id, churn)
    months_repo.freeze_issue_inputs(db, version_id, study_id, repository, bug_labels)
    activity_repo.freeze_issue_closes(db, version_id, study_id, repository)
    activity_repo.freeze_pulls(db, version_id, study_id, repository_id, repository)


def _manifest(db, study_id, plan, bug_labels, scan_id):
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
    if "pin" in plan:
        manifest["pin"] = plan["pin"]
    if "activity_collection" in plan:
        manifest["activity_collection"] = plan["activity_collection"]
    manifest["churn_rule"] = "first-parent-numstat-v1"
    manifest["git_scan_id"] = None if scan_id is None else str(scan_id)
    for key, resource in (
        ("issue_input", "issues"),
        ("issue_event_input", "issue_events"),
        ("pull_input", "pull_requests"),
        ("review_input", "reviews"),
    ):
        manifest[key] = months_repo.input_manifest(
            db, study_id, plan["repository"], resource
        )
    if bug_labels:
        rule = {
            "version": 2,
            "names": list(bug_labels),
            "basis": "any-exact-name-in-frozen-issue-observation",
        }
        manifest["issue_input"]["bug_label_rule"] = rule | {
            "sha256": hashlib.sha256(
                json.dumps(rule, sort_keys=True).encode()
            ).hexdigest()
        }
    return manifest


def _audit_months(plan: dict, audits: tuple[IssueAudit, ...]) -> dict[str, IssueAudit]:
    calendar = {row["month"] for row in plan["snapshots"]}
    by_month = {}
    for audit in audits:
        month = audit.month.isoformat()
        if audit.repository != plan["repository"] or month not in calendar:
            raise IssueAuditError(
                f"Issue audit {month} is outside the selected repository or calendar"
            )
        if month in by_month:
            raise IssueAuditError(f"Duplicate issue audit month: {month}")
        by_month[month] = audit
    return by_month


def _store_audit(db, version_id: UUID, repository_id: int, month, audit, coverage):
    observed = activity_repo.issue_response_ids(db, version_id, month)
    verify_issue_audit(audit, observed, coverage)
    activity_repo.insert_audit(
        db, version_id, repository_id, audit.model_dump(mode="json")
    )
