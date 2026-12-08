import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from app.code_analysis import git
from app.config import ROOT, validate_repository_name
from app.helpers import env


def update_mirror(repository: str) -> Path:
    owner, name = validate_repository_name(repository).lower().split("/")
    root = Path(os.environ.get(env.PIPELINE_DATA) or ROOT / "data").resolve()
    path = root / "repositories" / owner / f"{name}.git"
    url = f"https://github.com/{repository}.git"
    refspecs = ("+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*")
    if path.exists():
        git.open_repository(path, repository)
        _fetch(path, url, refspecs)
        return path

    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=f".{name}-", dir=path.parent) as directory:
        incoming = Path(directory) / "mirror.git"
        _remote_git("init", "--bare", "--template=", str(incoming))
        _remote_git(f"--git-dir={incoming}", "remote", "add", "origin", url)
        _fetch(incoming, url, refspecs)
        incoming.rename(path)
    return path


def _fetch(path: Path, url: str, refspecs: tuple[str, ...]) -> None:
    _remote_git(
        f"--git-dir={path}",
        "fetch",
        "--atomic",
        "--prune",
        "--no-tags",
        "--no-auto-maintenance",
        url,
        *refspecs,
    )


def _remote_git(*args: str) -> None:
    try:
        subprocess.run(
            [
                "git",
                "--no-lazy-fetch",
                "--no-replace-objects",
                "-c",
                "http.followRedirects=false",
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
        raise git.GitHistoryError(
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
        (b"early eof", "Git transfer ended early"),
        (b"could not read username", "remote requires authentication"),
        (b"repository not found", "remote repository not found"),
    ):
        if marker in stderr.lower():
            return reason
    return "remote or local Git error"
