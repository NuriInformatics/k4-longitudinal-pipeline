from datetime import date
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class IssueCoverageError(ValueError):
    pass


class IssueCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    repository: str
    month: date
    evidence: str = Field(min_length=1)
    issue_ids: list[Annotated[int, Field(strict=True, gt=0, lt=2**63)]]


def read_issue_coverage(paths: list[Path]) -> tuple[IssueCoverage, ...]:
    declarations = []
    for path in paths:
        try:
            declarations.append(IssueCoverage.model_validate_json(path.read_bytes()))
        except (OSError, ValidationError):
            raise IssueCoverageError(
                f"Invalid issue coverage file: {path.name}"
            ) from None
    return tuple(declarations)


def coverage_by_month(
    plan: dict, declarations: tuple[IssueCoverage, ...]
) -> dict[str, IssueCoverage]:
    calendar = {row["month"] for row in plan["snapshots"]}
    by_month = {}
    for entry in declarations:
        month = entry.month.isoformat()
        if entry.repository != plan["repository"] or month not in calendar:
            raise IssueCoverageError(
                f"Issue coverage {month} is outside the repository or calendar"
            )
        if month in by_month or len(set(entry.issue_ids)) != len(entry.issue_ids):
            raise IssueCoverageError(
                f"Duplicate month or issue ID in issue coverage {month}"
            )
        by_month[month] = entry
    return by_month


def verify_coverage(entry: IssueCoverage, observed: dict, coverage: str) -> dict:
    if (
        coverage != "unverified"
        or {str(issue_id) for issue_id in entry.issue_ids} != observed.keys()
    ):
        raise IssueCoverageError(
            f"Issue coverage {entry.month} does not match frozen issue IDs"
        )
    return {"evidence": entry.evidence, "issue_count": len(entry.issue_ids)}
