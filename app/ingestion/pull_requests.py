from string import hexdigits

from app.ingestion import github_fields


def parse_pull_requests(records: list[dict]) -> list[dict]:
    return [_parse_pull_request(item) for item in records]


def _parse_pull_request(item: dict) -> dict:
    state = item.get("state")
    title = item.get("title")
    if state not in ("open", "closed") or not isinstance(title, str):
        raise ValueError("Unexpected GitHub pull request state or title")
    if "merged_at" not in item or "closed_at" not in item:
        raise ValueError("Missing GitHub pull request lifecycle fields")

    merged_at = github_fields.optional_timestamp(item["merged_at"])
    closed_at = github_fields.optional_timestamp(item["closed_at"])
    if merged_at is not None and state != "closed":
        raise ValueError("Merged GitHub pull request must be closed")
    merge_sha = item.get("merge_commit_sha") if merged_at is not None else None
    return {
        "id": github_fields.positive_id(item.get("id")),
        "number": github_fields.positive_id(item.get("number"), 2**31),
        "user": github_fields.account(item.get("user")),
        "title": title,
        "current_state": state,
        "created_at": github_fields.timestamp(item.get("created_at")),
        "updated_at": github_fields.timestamp(item.get("updated_at")),
        "closed_at": closed_at,
        "merged_at": merged_at,
        "base_sha": _ref_sha(item.get("base")),
        "head_sha": _ref_sha(item.get("head")),
        "merge_sha": _sha(merge_sha) if merge_sha is not None else None,
    }


def _ref_sha(ref: object) -> str:
    return _sha(ref.get("sha") if isinstance(ref, dict) else None)


def _sha(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 40
        or any(c not in hexdigits for c in value)
    ):
        raise ValueError("Unexpected GitHub pull request commit SHA")
    return value
