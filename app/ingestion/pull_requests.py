from datetime import datetime
from string import hexdigits


def parse_pull_requests(records: list[dict]) -> list[dict]:
    return [_parse_pull_request(item) for item in records]


def _parse_pull_request(item: dict) -> dict:
    state = item.get("state")
    title = item.get("title")
    if state not in ("open", "closed") or not isinstance(title, str):
        raise ValueError("Unexpected GitHub pull request state or title")
    if "merged_at" not in item or "closed_at" not in item:
        raise ValueError("Missing GitHub pull request lifecycle fields")

    merged_at = _timestamp(item["merged_at"]) if item["merged_at"] is not None else None
    closed_at = _timestamp(item["closed_at"]) if item["closed_at"] is not None else None
    if merged_at is not None and state != "closed":
        raise ValueError("Merged GitHub pull request must be closed")
    merge_sha = item.get("merge_commit_sha") if merged_at is not None else None
    return {
        "id": _positive_id(item.get("id"), 2**63),
        "number": _positive_id(item.get("number"), 2**31),
        "user": _opener(item.get("user")),
        "title": title,
        "current_state": state,
        "created_at": _timestamp(item.get("created_at")),
        "updated_at": _timestamp(item.get("updated_at")),
        "closed_at": closed_at,
        "merged_at": merged_at,
        "base_sha": _ref_sha(item.get("base")),
        "head_sha": _ref_sha(item.get("head")),
        "merge_sha": _sha(merge_sha) if merge_sha is not None else None,
    }


def _opener(user: object) -> dict | None:
    if user is None:
        return None
    if not isinstance(user, dict) or any(
        not isinstance(user.get(key), str) or not user[key].strip()
        for key in ("login", "type")
    ):
        raise ValueError("Unexpected GitHub pull request opener")
    _positive_id(user.get("id"), 2**63)
    return user


def _positive_id(value: object, upper: int) -> int:
    if type(value) is not int or not 0 < value < upper:
        raise ValueError("Unexpected GitHub pull request ID or number")
    return value


def _timestamp(value: object) -> datetime:
    if isinstance(value, str):
        try:
            timestamp = datetime.fromisoformat(value)
        except ValueError:
            pass
        else:
            if timestamp.tzinfo is not None:
                return timestamp
    raise ValueError("Unexpected GitHub pull request timestamp")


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
