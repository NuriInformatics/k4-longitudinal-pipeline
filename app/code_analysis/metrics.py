import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from app.code_analysis import git
from app.code_analysis.snapshots import monthly_snapshots, open_study_revision
from app.code_analysis.source_scope import load_source_scope
from app.config import ROOT, Study, load_study

_ANALYZER = ROOT / "tools" / "typescript-metrics" / "analyze.mjs"


class MetricsError(ValueError):
    pass


def measure_metrics(repository: str, path: Path, ref: str) -> dict:
    git_dir, pathspecs, plan = prepare_metrics(load_study(), repository, path, ref)
    plan["snapshot_metrics"] = {
        sha: measure_snapshot(git_dir, sha, pathspecs, plan["tool_version"])
        for sha in snapshot_shas(plan["snapshots"])
    }
    return plan


def prepare_metrics(
    study: Study, repository: str, path: Path, ref: str
) -> tuple[Path, list[str], dict]:
    git_dir, tip = open_study_revision(study, repository, path, ref)
    pathspecs, scope = load_source_scope(repository)
    version = json.loads(_ANALYZER.with_name("package.json").read_bytes())[
        "dependencies"
    ]["typescript"]
    return (
        git_dir,
        pathspecs,
        {
            "repository": repository,
            "ref": ref,
            "tip_sha": tip,
            "git_version": git.git_version(git_dir),
            **scope,
            "tool": "typescript",
            "tool_version": version,
            "analyzer_sha256": hashlib.sha256(_ANALYZER.read_bytes()).hexdigest(),
            "snapshots": monthly_snapshots(study, git_dir, tip),
        },
    )


def snapshot_shas(snapshots: list[dict]) -> list[str]:
    return list(
        dict.fromkeys(row["commit_sha"] for row in snapshots if row["commit_sha"])
    )


def measure_snapshot(
    git_dir: Path, sha: str, pathspecs: list[str], version: str
) -> dict:
    inputs = []
    skipped = []
    for path, oid in git.source_blobs(git_dir, sha, pathspecs):
        source, status = _read_source(git_dir, oid)
        if source is None:
            skipped.append(
                {"path": path, "status": status, "loc": None, "functions": None}
            )
        else:
            inputs.append({"path": path, "source": source})

    files = sorted(_analyze(inputs, version) + skipped, key=lambda row: row["path"])
    if any(row["status"] != "complete" for row in files):
        status, loc = "partial", None
    else:
        status = "complete" if files else "empty"
        loc = sum(row["loc"] for row in files)
    return {"status": status, "total_loc": loc, "files": files}


def _read_source(git_dir: Path, oid: str | None) -> tuple[str | None, str]:
    if oid is None:
        return None, "unsupported"
    try:
        data = git.read_blob(git_dir, oid)
        if b"\0" in data:
            return None, "unsupported"
        return data.decode(), "complete"
    except UnicodeError:
        return None, "unsupported"
    except git.GitHistoryError:
        return None, "read_error"


def _analyze(inputs: list[dict], version: str) -> list[dict]:
    node = shutil.which("node")
    if node is None or not Path(node).is_absolute():
        raise MetricsError("Node.js is required for TypeScript metrics")
    try:
        process = subprocess.run(
            [node, str(_ANALYZER)],
            cwd=ROOT,
            env={},
            input=json.dumps(inputs).encode(),
            capture_output=True,
            check=True,
            timeout=120,
        )
        result = json.loads(process.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise MetricsError(
            "TypeScript analyzer failed; check local tool installation"
        ) from None
    if result.get("tool") != "typescript" or result.get("tool_version") != version:
        raise MetricsError("TypeScript analyzer version does not match package.json")
    files = result["files"]
    if [row["path"] for row in files] != [item["path"] for item in inputs]:
        raise MetricsError("TypeScript analyzer returned different source paths")
    return files
