from app.ingestion import github_fields
from app.ingestion.transport.github import resource_url


def parse_link_evidence(records: list[dict], repository: str) -> list[dict]:
    pull_url = resource_url(repository, "pull_requests")
    repo_url = resource_url(repository, "repository")
    evidence = []
    for event in records:
        kind = event.get("event")
        if kind == "cross-referenced":
            candidate = _reference(event, pull_url)
        elif kind == "closed":
            candidate = _closing_commit(event, repo_url)
        else:
            continue
        if candidate is not None:
            evidence.append(candidate)
    return evidence


# Timeline sources use issue IDs, not the IDs returned by /pulls.
def _reference(event: dict, pull_url: str) -> dict | None:
    source = event.get("source")
    if not isinstance(source, dict) or source.get("type") != "issue":
        return None
    issue = source.get("issue")
    pull = issue.get("pull_request") if isinstance(issue, dict) else None
    if not isinstance(pull, dict):
        return None
    number = github_fields.positive_id(issue.get("number"), 2**31)
    url = f"{pull_url}/{number}"
    if not _same_url(pull.get("url"), url):
        return None
    return {"relation_type": "references", "number": number, "evidence_url": url}


def _closing_commit(event: dict, repo_url: str) -> dict | None:
    if event.get("commit_id") is None:
        return None
    sha = github_fields.commit_sha(event["commit_id"]).lower()
    if not _same_url(event.get("commit_url"), f"{repo_url}/commits/{sha}"):
        return None
    event_id = github_fields.positive_id(event.get("id"))
    return {
        "relation_type": "closing_commit_match",
        "merge_sha": sha,
        "occurred_at": github_fields.timestamp(event.get("created_at")),
        "evidence_url": f"{repo_url}/issues/events/{event_id}",
    }


def _same_url(value: object, expected: str) -> bool:
    return isinstance(value, str) and value.lower() == expected.lower()
