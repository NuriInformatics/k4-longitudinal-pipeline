from datetime import datetime

_EVENT_TYPES = {"labeled", "unlabeled", "closed", "reopened"}


def parse_issue_events(
    records: list[dict], *, issue_id: int | None = None
) -> list[dict]:
    events = []
    for item in records:
        kind = item.get("event")
        if not isinstance(kind, str) or not kind:
            raise ValueError("Unexpected GitHub issue event type")
        if kind not in _EVENT_TYPES:
            continue

        issue = item.get("issue")
        if isinstance(issue, dict) and issue.get("pull_request") is not None:
            if issue_id is not None:
                raise ValueError("Unexpected pull request in issue event response")
            continue
        event = _parse_event(item, issue)
        if issue_id is not None:
            if event["issue_id"] not in (None, issue_id):
                raise ValueError("GitHub event belongs to a different issue")
            event["issue_id"] = issue_id
        events.append(event)
    return events


def _parse_event(item: dict, issue: dict | None) -> dict:
    actor = item.get("actor")
    if actor is not None and (
        not isinstance(actor, dict)
        or not _positive_id(actor.get("id"))
        or not _nonblank(actor.get("login"))
        or not _nonblank(actor.get("type"))
    ):
        raise ValueError("Unexpected GitHub issue event actor")
    if not _positive_id(item.get("id")) or (
        issue is not None
        and (not isinstance(issue, dict) or not _positive_id(issue.get("id")))
    ):
        raise ValueError("Unexpected GitHub issue event ID")

    kind = item["event"]
    return {
        "id": item["id"],
        "issue_id": issue["id"] if issue is not None else None,
        "actor": actor,
        "event_type": kind,
        "label_name_at_event": _label_name(item)
        if kind in {"labeled", "unlabeled"}
        else None,
        "occurred_at": _occurred_at(item.get("created_at")),
    }


def _label_name(item: dict) -> str | None:
    label = item.get("label")
    if label is None:
        return None
    if not isinstance(label, dict) or (
        label.get("name") is not None and not _nonblank(label["name"])
    ):
        raise ValueError("Unexpected GitHub issue event label")
    return label.get("name")


def _occurred_at(value: object) -> datetime:
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is not None:
            return timestamp
    except (ValueError, TypeError):
        pass
    raise ValueError("Unexpected GitHub issue event timestamp")


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _positive_id(value: object) -> bool:
    return type(value) is int and 0 < value < 2**63
