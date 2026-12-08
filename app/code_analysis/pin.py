import tomllib
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from app.code_analysis import git
from app.code_analysis.source_scope import load_source_scope
from app.config import ROOT, Study
from app.ingestion.transport import revision


def resolve_pin(
    study: Study,
    repository: str,
    repository_id: int,
    path: Path,
    ref: str | None,
    **request_options,
) -> dict:
    git_dir = git.open_repository(path, repository)
    cutoff = datetime.combine(study.end_exclusive, time.min, UTC)
    configured = _configured_pin(study, repository)
    branch = None
    if configured or ref:
        selected = configured or ref
        tip = git.resolve_tip(git_dir, selected)
        revision.verify_commit(repository, tip, **request_options)
        method = "config" if configured else "explicit"
    else:
        branch = revision.default_branch(repository, repository_id, **request_options)
        selected = f"refs/heads/{branch}"
        head = git.resolve_tip(git_dir, selected)
        tip = next(
            (
                sha
                for sha, stamp in git.first_parent_dates(git_dir, head)
                if stamp < cutoff
            ),
            None,
        )
        if tip is None:
            raise git.GitHistoryError("No first-parent commit before the study cutoff")
        until = (cutoff - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if revision.commit_at(repository, branch, until, **request_options) != tip:
            raise git.GitHistoryError(
                "GitHub and local first-parent candidates differ; review lineage and pin explicitly"
            )
        method = "date"

    _check_pin(repository, git_dir, tip, cutoff)
    git.retain_pin(git_dir, tip)
    return {
        "tip_sha": tip,
        "method": method,
        "ref": selected,
        "branch": branch,
        "resolved_at": datetime.now(UTC).isoformat(),
    }


def _configured_pin(study: Study, repository: str) -> str | None:
    try:
        with (ROOT / "config/study-refs.toml").open("rb") as stream:
            config = tomllib.load(stream)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise git.GitHistoryError("Cannot read config/study-refs.toml") from None
    if (config.get("start"), config.get("end_exclusive")) != (
        study.start,
        study.end_exclusive,
    ):
        return None
    refs = config.get("refs")
    if not isinstance(refs, dict):
        raise git.GitHistoryError("Expected [refs] in config/study-refs.toml")
    value = refs.get(repository.lower())
    if value is not None and (not isinstance(value, str) or not value):
        raise git.GitHistoryError("Invalid configured pin")
    return value


def _check_pin(repository: str, git_dir: Path, tip: str, cutoff: datetime) -> None:
    history = git.first_parent_dates(git_dir, tip)
    if not history or history[0][1] >= cutoff:
        raise git.GitHistoryError("Selected pin has no history before the study cutoff")
    try:
        git.require_complete_objects(git_dir, tip)
    except git.GitHistoryError:
        raise git.GitHistoryError(
            "Mirror has missing or unreadable Git objects"
        ) from None
    pathspecs, _ = load_source_scope(repository)
    if not any(oid is not None for _, oid in git.source_blobs(git_dir, tip, pathspecs)):
        raise git.GitHistoryError("No TypeScript source in scope at the selected pin")
