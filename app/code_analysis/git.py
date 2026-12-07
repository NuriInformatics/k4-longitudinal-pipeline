import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

_SHA = re.compile(r"[0-9a-f]{40}")
_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_LOG_FORMAT = "%H%x00%P%x00%an%x00%ae%x00%cn%x00%ce%x00%at%x00%ct%x00%B"
_GIT_ENV = {
    "PATH": os.defpath,
    "LC_ALL": "C",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_GRAFT_FILE": os.devnull,
}


class GitHistoryError(ValueError):
    pass


def open_repository(path: Path, repository: str) -> Path:
    root = path.resolve()
    git_dir = root / ".git" if (root / ".git").is_dir() else root
    if not (git_dir / "HEAD").is_file() or not (git_dir / "objects").is_dir():
        raise GitHistoryError("Use a local Git clone or bare repository")
    if _git(git_dir, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise GitHistoryError("Shallow Git history is not supported")
    _require_origin(git_dir, repository)
    return git_dir


def _require_origin(git_dir: Path, repository: str) -> None:
    urls = _git(
        git_dir, "config", "--local", "--no-includes", "--get-all", "remote.origin.url"
    )
    allowed = {
        f"https://github.com/{repository}",
        f"git@github.com:{repository}",
        f"ssh://git@github.com/{repository}",
    }
    try:
        origin = urls.decode().rstrip("\n").removesuffix(".git")
    except UnicodeError:
        raise GitHistoryError(
            "Git origin does not match the selected study repository"
        ) from None
    if origin.lower() not in {url.lower() for url in allowed}:
        raise GitHistoryError("Git origin does not match the selected study repository")


def resolve_tip(git_dir: Path, ref: str) -> str:
    if ref.startswith("refs/"):
        _git(git_dir, "check-ref-format", ref)
        ref_sha = (
            _git(git_dir, "show-ref", "--verify", "--hash", "--", ref).decode().strip()
        )
    elif _SHA.fullmatch(ref):
        ref_sha = ref
    else:
        raise GitHistoryError("Use a full Git ref (refs/heads/...) or a 40-digit SHA")
    tip = _git(
        git_dir, "rev-parse", "--verify", "--end-of-options", f"{ref_sha}^{{commit}}"
    )
    return _sha(tip.decode().strip())


def require_complete_objects(git_dir: Path, tip: str) -> None:
    _git(git_dir, "rev-list", "--objects", "--missing=error", _sha(tip), discard=True)


def retain_pin(git_dir: Path, tip: str) -> None:
    _git(git_dir, "update-ref", f"refs/pipeline/pins/{_sha(tip)}", tip)


def first_parent_dates(git_dir: Path, tip: str) -> list[tuple[str, datetime]]:
    lines = _git(git_dir, "rev-list", "--first-parent", "--timestamp", _sha(tip))
    try:
        commits = []
        for line in lines.decode("ascii").splitlines():
            timestamp, sha = line.split()
            commits.append((_sha(sha), datetime.fromtimestamp(int(timestamp), UTC)))
    except (ValueError, OSError, OverflowError):
        raise GitHistoryError("Invalid first-parent commit metadata") from None
    return commits


def first_parent_numstat(
    git_dir: Path, sha: str, parent: str | None, pathspecs: list[str]
) -> bytes:
    sha = _sha(sha)
    revisions = ["--root", sha] if parent is None else [_sha(parent), sha]
    return _git(
        git_dir,
        "diff-tree",
        "--no-commit-id",
        "-r",
        "--numstat",
        "-z",
        "--find-renames=50%",
        "-l0",
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=all",
        "--diff-algorithm=myers",
        "--no-indent-heuristic",
        "--no-relative",
        *revisions,
        "--",
        *pathspecs,
        attr_source=sha,
    )


# ls-tree does not support exclude/glob pathspec magic; diff from an empty tree does.
def source_blobs(
    git_dir: Path, sha: str, pathspecs: list[str]
) -> list[tuple[str, str | None]]:
    data = _git(
        git_dir,
        "diff-tree",
        "-r",
        "--no-commit-id",
        "--raw",
        "--no-abbrev",
        "--no-renames",
        "--no-relative",
        "--ignore-submodules=all",
        "-z",
        _EMPTY_TREE,
        _sha(sha),
        "--",
        *pathspecs,
    )
    fields = data.split(b"\0")
    if fields.pop() != b"" or len(fields) % 2:
        raise GitHistoryError("Invalid Git tree diff framing")
    blobs = []
    for header, path in zip(fields[::2], fields[1::2], strict=True):
        parts = header.split()
        if len(parts) != 5 or parts[0] != b":000000" or parts[4] != b"A" or not path:
            raise GitHistoryError("Invalid Git tree diff entry")
        try:
            regular = parts[1] in {b"100644", b"100755"}
            oid = _sha(parts[3].decode("ascii")) if regular else None
            blobs.append((path.decode(), oid))
        except UnicodeError:
            raise GitHistoryError("Invalid Git source entry encoding") from None
    return blobs


def read_blob(git_dir: Path, sha: str) -> bytes:
    return _git(git_dir, "cat-file", "blob", _sha(sha))


def git_version(git_dir: Path) -> str:
    return _git(git_dir, "version").decode("ascii").strip()


def read_commits(git_dir: Path, tip: str, start: datetime, end: datetime) -> list[dict]:
    return _read_commits(git_dir, tip, period=(start, end))


def read_commit(git_dir: Path, sha: str) -> dict:
    records = _read_commits(git_dir, sha, "-1")
    if len(records) != 1 or records[0]["sha"] != sha:
        raise GitHistoryError("Git returned a different commit")
    return records[0]


def _read_commits(
    git_dir: Path,
    tip: str,
    *options: str,
    period: tuple[datetime, datetime] | None = None,
) -> list[dict]:
    data = _git(
        git_dir,
        "log",
        "--no-use-mailmap",
        "--no-show-signature",
        "--no-notes",
        "--no-patch",
        "--no-decorate",
        "--no-color",
        "--encoding=UTF-8",
        "-z",
        f"--format={_LOG_FORMAT}",
        *options,
        _sha(tip),
        "--",
    )
    try:
        fields = data.decode().split("\0")
        if fields.pop() != "" or len(fields) % 9:
            raise GitHistoryError("Unexpected Git history record framing")
        records = []
        for index in range(0, len(fields), 9):
            row = fields[index : index + 9]
            committed_at = datetime.fromtimestamp(int(row[7]), UTC)
            if period is None or period[0] <= committed_at < period[1]:
                records.append(_commit(row, committed_at))
        return records
    except (OverflowError, OSError, ValueError) as error:
        if isinstance(error, GitHistoryError):
            raise
        raise GitHistoryError("Invalid Git commit metadata") from None


def _commit(row: list[str], committed_at: datetime) -> dict:
    return {
        "sha": _sha(row[0]),
        "parents": [_sha(parent) for parent in row[1].split()],
        "author": (row[2], row[3]),
        "committer": (row[4], row[5]),
        "authored_at": datetime.fromtimestamp(int(row[6]), UTC),
        "committed_at": committed_at,
        "message": row[8],
    }


def _sha(value: str) -> str:
    if not _SHA.fullmatch(value):
        raise GitHistoryError("Expected a SHA-1 Git object ID")
    return value


# Never fetch missing objects or include Git stderr, which may contain private paths.
def _git(
    git_dir: Path,
    command: str,
    *args: str,
    attr_source: str | None = None,
    discard: bool = False,
) -> bytes:
    attributes = [] if attr_source is None else [f"--attr-source={attr_source}"]
    try:
        return (
            subprocess.run(
                [
                    "git",
                    "--no-replace-objects",
                    "--no-lazy-fetch",
                    *attributes,
                    f"--git-dir={git_dir}",
                    command,
                    *args,
                ],
                cwd="/",
                env=_GIT_ENV,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL if discard else subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=120,
            ).stdout
            or b""
        )
    except (OSError, subprocess.SubprocessError):
        raise GitHistoryError(
            f"Git {command} failed for the local repository"
        ) from None
