import os
import re
import tomllib
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.helpers import env

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STUDY_CONFIG = ROOT / "config" / "target.toml"
BUG_REPORT_LABEL_CONFIG = ROOT / "config" / "bug-report-labels.toml"


class BugLabelConfigError(ValueError):
    pass


def validate_repository_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", value):
        raise ValueError("Repositori harus berformat owner/repo, bukan URL atau path")
    if value.split("/")[1] in {".", ".."}:
        raise ValueError("Nama repositori tidak valid")
    return value


class Study(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    source_language: Literal["TypeScript"] = "TypeScript"
    timezone: Literal["UTC"] = "UTC"
    start: date
    end_exclusive: date
    repositories: list[str] = Field(default_factory=list)
    research_questions: list[str] = Field(min_length=3)

    @field_validator("repositories")
    @classmethod
    def validate_repositories(cls, values: list[str]) -> list[str]:
        for value in values:
            validate_repository_name(value)
        if len({value.lower() for value in values}) != len(values):
            raise ValueError("Repositori duplikat")
        return values

    @field_validator("research_questions")
    @classmethod
    def validate_questions(cls, values: list[str]) -> list[str]:
        values = [value.strip() for value in values]
        if any(not value for value in values) or len(set(values)) != len(values):
            raise ValueError("Research question harus terisi dan berbeda")
        return values

    @model_validator(mode="after")
    def validate_period(self) -> "Study":
        if self.start >= self.end_exclusive:
            raise ValueError("Batas akhir harus sesudah tanggal awal")
        if self.start.day != 1 or self.end_exclusive.day != 1:
            raise ValueError("Periode harus mencakup bulan kalender penuh")
        return self


# Process environment values take priority; the file is never evaluated as shell code.
def load_environment(path: Path | None = None) -> None:
    env_path = path or ROOT / ".env"
    if not env_path.exists():
        return

    lines = env_path.read_text().splitlines()

    for line_number, line in enumerate(lines, start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue

        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"Invalid environment declaration at line {line_number}")

        value = value.strip()
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                raise ValueError(
                    f"Invalid quoted environment value at line {line_number}"
                )
            value = value[1:-1]

        os.environ.setdefault(key, value)

    postgres_password = os.environ.get(env.POSTGRES_PASSWORD)
    if postgres_password:
        os.environ.setdefault(env.PGPASSWORD, postgres_password)


def load_study() -> Study:
    path = Path(os.environ.get(env.STUDY_CONFIG, str(DEFAULT_STUDY_CONFIG)))
    with path.open("rb") as stream:
        return Study.model_validate(tomllib.load(stream))


def load_bug_report_labels(repository: str) -> tuple[str, ...]:
    try:
        with BUG_REPORT_LABEL_CONFIG.open("rb") as stream:
            config = tomllib.load(stream)
    except (OSError, ValueError) as error:
        raise BugLabelConfigError(
            "Cannot read config/bug-report-labels.toml"
        ) from error

    rules = config.get("bug_report_labels")
    if set(config) != {"bug_report_labels"} or not isinstance(rules, dict):
        raise BugLabelConfigError("Expected one [bug_report_labels] table")
    for repo, labels in rules.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*/[a-z0-9_.-]+", repo) or repo.split(
            "/"
        )[1] in {".", ".."}:
            raise BugLabelConfigError(f"Invalid repository in label rules: {repo!r}")
        if (
            not isinstance(labels, list)
            or not labels
            or any(
                not isinstance(label, str) or not label.strip() or "\x00" in label
                for label in labels
            )
            or len(set(labels)) != len(labels)
        ):
            raise BugLabelConfigError(f"Invalid bug-report labels for {repo}")
    return tuple(sorted(rules.get(repository.lower(), ())))
