import json
import sys
from functools import partial
from uuid import UUID

from app.code_analysis import git, mirror, pin
from app.code_analysis.metrics import MetricsError
from app.code_analysis.snapshots import month_windows
from app.config import BugLabelConfigError, Study, load_bug_report_labels, load_study
from app.database import sources as sources_repo
from app.database.connection import connect
from app.helpers import constants
from app.helpers.output import print_json
from app.helpers.retry import RetryBudgetExhausted
from app.ingestion.transport.github_retry import GitHubError
from app.ingestion.transport.rate_limit import GitHubCooldown
from app.pipeline.code_analysis.git_history import ingest_history
from app.pipeline.code_analysis.snapshot_metrics import store_metrics
from app.pipeline.datasets.issue_coverage import IssueCoverage, IssueCoverageError
from app.pipeline.datasets.monthly_dataset import StudyObservationError
from app.pipeline.datasets.verify_issue_coverage import collect_issue_month
from app.pipeline.runs.activity import collect_activity
from app.pipeline.runs.runner import WorkerBusy, execute, repository_session
from app.pipeline.runs.runs import MissingIssueBaseline, create_run
from app.pipeline.sources import SourceError, require_active_source
from app.pipeline.studies import find_study_id


def run_repository(
    repository: str, ref: str | None, retry_seconds: int = constants.DEFAULT_RUN_TIMEOUT
) -> dict:
    _progress("validate")
    study = load_study()
    repository = _study_repository(study, repository)

    with repository_session(
        repository, worker=True, wait_seconds=retry_seconds, progress=_progress
    ) as db:
        with db.transaction():
            source = require_active_source(db, repository)
        _progress("git_mirror")
        path = mirror.update_mirror(
            repository,
            retry_seconds=retry_seconds,
            progress=_retry_logger("git_mirror"),
        )
        _progress("study_pin")
        selection = pin.resolve_pin(
            study,
            repository,
            source["github_id"],
            path,
            ref,
            cooldown=GitHubCooldown(partial(_progress, "study_pin")),
            retry_seconds=retry_seconds,
        )
        tip = selection["tip_sha"]

        _progress("ingest_issues")
        run_id = _issue_run(repository, study)
        _progress("ingest_issues", issue_run_id=str(run_id))
        ingested = execute(
            run_id,
            max_pages=0,
            locked_db=db,
            progress=partial(_progress, "ingest_issues"),
            retry_seconds=retry_seconds,
        )
        if ingested["status"] != "completed":
            raise SourceError("Ingestion issue belum selesai")

        activity = collect_activity(
            db, repository, study, str(run_id), _progress, retry_seconds
        )
        coverage = _collect_coverage(repository, study, retry_seconds)

        _progress("git_history")
        ingest_history(repository, path, tip, locked_db=db)
        _progress("freeze_dataset")
        version = store_metrics(
            repository,
            path,
            tip,
            versioned=True,
            coverage=coverage,
            pin=selection | {"issue_run_id": str(run_id)},
            activity=activity,
            locked_db=db,
            progress=_progress,
        )
    return {
        "status": "completed",
        "tip_sha": tip,
        "dataset_version_id": version["dataset_version_id"],
        "activity": activity,
        "verified_issue_months": len(coverage),
        "partial_code_months": [
            str(row["month"])
            for row in version["code_features"]
            if row["churn_status"] == "partial" or row["metrics_status"] == "partial"
        ],
        "verified_pairs": sum(
            row["next_month_bug_labeled_issues"] is not None
            for row in version["churn_bug_pairs"]
        ),
    }


def _study_repository(study: Study, repository: str) -> str:
    for name in study.repositories:
        if name.lower() == repository.lower():
            if not load_bug_report_labels(name):
                raise SourceError(
                    "Tambahkan aturan label bug repo di config/bug-report-labels.toml"
                )
            return name
    raise SourceError("Repo aktif belum tercantum di config/target.toml")


def _collect_coverage(
    repository: str, study: Study, retry_seconds: int
) -> tuple[IssueCoverage, ...]:
    coverage = []
    for month, _ in month_windows(study.start, study.end_exclusive):
        progress = partial(_progress, "verify_issue_coverage", month=month.isoformat())
        progress()
        cooldown = GitHubCooldown(progress)
        coverage.append(
            collect_issue_month(
                repository, month, cooldown=cooldown, retry_seconds=retry_seconds
            )
        )
    return tuple(coverage)


def _issue_run(repository: str, study: Study) -> str | UUID:
    with connect() as db:
        study_id = find_study_id(db, study)
        previous = (
            sources_repo.latest_issue_run(db, study_id, repository)
            if study_id
            else None
        )
        if previous and not previous["frozen"]:
            return previous["id"]
    mode = "incremental" if previous else "initial"
    return create_run(repository, page_size=constants.ISSUE_PAGE_SIZES[-1], mode=mode)


def _retry_logger(stage: str):
    def report(state: str, **fields):
        _progress(stage, state=state, **fields)

    return report


def _progress(stage: str, **fields) -> None:
    print(json.dumps({"stage": stage, **fields}), file=sys.stderr, flush=True)


def main() -> None:
    try:
        repository, retry_seconds, *refs = sys.argv[1:]
        result = run_repository(
            repository, refs[0] if refs else None, int(retry_seconds)
        )
    except RetryBudgetExhausted as error:
        result = {
            "status": "failed",
            "reason": "retry_budget_exhausted",
            "error": str(error),
        }
    except (
        BugLabelConfigError,
        git.GitHistoryError,
        GitHubError,
        IssueCoverageError,
        MetricsError,
        MissingIssueBaseline,
        SourceError,
        StudyObservationError,
        WorkerBusy,
    ) as error:
        result = {"status": "failed", "error": str(error)}
    except Exception as error:  # noqa: BLE001
        result = {"status": "failed", "error": type(error).__name__}
    print_json(result)


if __name__ == "__main__":
    main()
