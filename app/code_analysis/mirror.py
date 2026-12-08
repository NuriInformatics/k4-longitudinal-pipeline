import os
import re
import subprocess
from collections.abc import Callable
from itertools import count
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory

from app.code_analysis import git
from app.config import ROOT, validate_repository_name
from app.helpers import env
from app.helpers.retry import RetryWindow
from app.ingestion.transport.github_retry import backoff


class GitTransferError(git.GitHistoryError):
    pass


def update_mirror(
    repository: str,
    *,
    retry_seconds: int | None = None,
    progress: Callable[..., None] | None = None,
) -> Path:
    owner, name = validate_repository_name(repository).lower().split("/")
    root = Path(os.environ.get(env.PIPELINE_DATA) or ROOT / "data").resolve()
    path = root / "repositories" / owner / f"{name}.git"
    url = f"https://github.com/{repository}.git"
    refspecs = ("+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*")
    if path.exists():
        git.open_repository(path, repository)
        _fetch(path, url, refspecs, retry_seconds, progress)
        return path

    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=f".{name}-", dir=path.parent) as directory:
        incoming = Path(directory) / "mirror.git"
        _remote_git("init", "--bare", "--template=", str(incoming))
        _remote_git(f"--git-dir={incoming}", "remote", "add", "origin", url)
        _fetch(incoming, url, refspecs, retry_seconds, progress)
        incoming.rename(path)
    return path


def _fetch(path, url, refspecs, retry_seconds, progress) -> None:
    window = RetryWindow(retry_seconds)
    for attempt in count():
        remaining = window.remaining()
        try:
            _remote_git(
                f"--git-dir={path}",
                "fetch",
                "--atomic",
                "--prune",
                "--no-tags",
                "--no-auto-maintenance",
                url,
                *refspecs,
                stall_seconds=120 if remaining is None else min(120, ceil(remaining)),
            )
            window.recovered(progress)
            return
        except GitTransferError as error:
            if retry_seconds is None:
                raise
            reason = str(error)
            window.fail(reason)
            delay = backoff(attempt)
            if progress is not None:
                progress(
                    "git_retry",
                    attempt=attempt + 1,
                    wait_seconds=round(delay, 1),
                    retry_deadline=window.deadline,
                    retry_error=reason,
                )
            window.pause(delay)


def _remote_git(*args: str, stall_seconds: int = 120) -> None:
    try:
        subprocess.run(
            [
                "git",
                "--no-lazy-fetch",
                "--no-replace-objects",
                "-c",
                "http.followRedirects=false",
                "-c",
                "http.lowSpeedLimit=1",
                "-c",
                f"http.lowSpeedTime={stall_seconds}",
                *args,
            ],
            env={
                "PATH": os.defpath,
                "LC_ALL": "C",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_ALLOW_PROTOCOL": "https",
            },
            cwd="/",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        operation = next((arg for arg in args[:2] if not arg.startswith("--")), "git")
        reason = _git_failure(error.stderr)
        kind = (
            GitTransferError
            if operation == "fetch"
            and reason
            in {
                "DNS lookup failed",
                "HTTPS connection failed",
                "Git transfer ended early",
                "HTTPS transfer stalled",
                "HTTPS 408",
                "HTTPS 429",
                "HTTPS 500",
                "HTTPS 502",
                "HTTPS 503",
                "HTTPS 504",
            }
            else git.GitHistoryError
        )
        raise kind(
            f"Git {operation} failed (exit {error.returncode}): {reason}"
        ) from None
    except OSError as error:
        raise git.GitHistoryError(
            f"Could not start Git: {type(error).__name__}"
        ) from None


def _git_failure(stderr: bytes) -> str:
    if code := re.search(rb"returned error: ([45][0-9]{2})\b", stderr):
        return f"HTTPS {code[1].decode('ascii')}"
    for marker, reason in (
        (b"redirect", "HTTPS redirect refused"),
        (b"no space left on device", "storage full"),
        (b"could not resolve host", "DNS lookup failed"),
        (b"failed to connect", "HTTPS connection failed"),
        (b"certificate", "TLS certificate check failed"),
        (b"operation too slow", "HTTPS transfer stalled"),
        (b"early eof", "Git transfer ended early"),
        (b"connection reset", "Git transfer ended early"),
        (b"http/2 stream", "Git transfer ended early"),
        (b"could not read username", "remote requires authentication"),
        (b"repository not found", "remote repository not found"),
    ):
        if marker in stderr.lower():
            return reason
    return "remote or local Git error"
