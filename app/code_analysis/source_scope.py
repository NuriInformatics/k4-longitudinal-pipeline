import hashlib
import tomllib

from app.config import ROOT


def load_source_scope(repository: str) -> tuple[list[str], dict]:
    raw = (ROOT / "config" / "analysis.toml").read_bytes()
    config = tomllib.loads(raw.decode())
    key = repository.lower()
    roots = config["source_roots"].get(key, [])
    extra_exclusions = config.get("source_exclude_patterns", {}).get(key, [])
    filters = config | {
        "exclude_patterns": config["exclude_patterns"] + extra_exclusions
    }
    return source_pathspecs(filters, roots), {
        "source_scope_version": config["source_scope_version"],
        "source_roots": roots,
        "analysis_config_sha256": hashlib.sha256(raw).hexdigest(),
    }


# Apply the same Git pathspecs to diffs and snapshot trees.
def source_pathspecs(config: dict, roots: list[str]) -> list[str]:
    prefixes = [f"{root}/" for root in roots] or [""]
    includes = [
        f":(glob){prefix}**/*{ext}"
        for prefix in prefixes
        for ext in config["include_extensions"]
    ]
    if not includes:
        raise ValueError("At least one source extension is required")
    directories = [
        f":(exclude,glob)**/{name}/**" for name in config["exclude_directories"]
    ]
    files = [f":(exclude,glob)**/{pattern}" for pattern in config["exclude_patterns"]]
    return includes + directories + files
