from datetime import date
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class IssueAuditError(ValueError):
    pass


class IssueClassification(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_response_id: UUID
    classification: Literal["bug", "not_bug"]
    rationale: str = Field(min_length=1)


class IssueAudit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    repository: str
    month: date
    coverage_complete: Literal[True]
    evidence: str = Field(min_length=1)
    classifications: dict[str, IssueClassification]


def read_issue_audits(paths: list[Path], repository: str) -> tuple[IssueAudit, ...]:
    if paths and repository != "elysiajs/elysia":
        raise IssueAuditError("The issue coverage audit is limited to the Elysia pilot")
    return tuple(_read_issue_audit(path, repository) for path in paths)


def _read_issue_audit(path: Path, repository: str) -> IssueAudit:
    try:
        audit = IssueAudit.model_validate_json(path.read_bytes())
    except (OSError, ValidationError):
        raise IssueAuditError(f"Invalid issue audit file: {path.name}") from None
    if audit.repository != repository or audit.month.day != 1:
        raise IssueAuditError(
            f"Issue audit {path.name} must match the repository and start of a month"
        )
    return audit


def verify_issue_audit(audit: IssueAudit, observed: dict, coverage: str) -> None:
    reviewed = {
        issue_id: str(review.source_response_id)
        for issue_id, review in audit.classifications.items()
    }
    if coverage != "unverified" or reviewed != observed:
        raise IssueAuditError(
            f"Issue audit {audit.month} does not match the frozen issue IDs and raw responses"
        )
