from datetime import UTC, date, datetime

from app.config import load_study
from app.database.connection import connect
from app.database.datasets import dataset_months
from app.database.github import operational, study_observations
from app.ingestion.issues.issue_search import search_issue_ids
from app.pipeline.datasets.issue_coverage import IssueCoverage, IssueCoverageError
from app.pipeline.studies import find_study_id


def verify_issue_month(repository: str, month: date) -> dict:
    study = load_study()
    if (
        repository not in study.repositories
        or month.day != 1
        or not study.start <= month < study.end_exclusive
    ):
        raise IssueCoverageError(
            "Repository or first day of month is outside the study"
        )
    with connect() as db:
        study_id = find_study_id(db, study)
        if (
            study_id is None
            or dataset_months.input_manifest(db, study_id, repository, "issues")[
                "coverage"
            ]
            == "unavailable"
        ):
            raise IssueCoverageError(
                "No processed REST issue pages for this repository and study"
            )
        if not study_observations.all_pages_recorded(db, study_id, repository):
            raise IssueCoverageError(
                "Legacy pages lack study observations; cannot verify issue IDs"
            )
        repository_id = operational.require_repository_id(db, repository)
        observed = dataset_months.study_issue_ids(db, study_id, repository, month)

    found = search_issue_ids(repository, month, repository_id)
    if found != observed:
        raise IssueCoverageError(
            f"Issue ID mismatch for {repository} {month}: "
            f"REST={len(observed)}, Search={len(found)}, "
            f"REST-only={len(observed - found)}, Search-only={len(found - observed)}"
        )
    timestamp = datetime.now(UTC).isoformat()
    result = IssueCoverage(
        repository=repository,
        month=month,
        evidence=f"Matched stored REST IDs against GitHub Search (is:issue, created UTC month, all states) at {timestamp}; study {study_id}. Not a historical census.",
        issue_ids=sorted(found),
    )
    return result.model_dump(mode="json")
