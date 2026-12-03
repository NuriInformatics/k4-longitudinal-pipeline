from app.ingestion import github_fields


def parse_reviews(records: list[dict]) -> list[dict]:
    return [_parse_review(item) for item in records]


def _parse_review(item: dict) -> dict:
    state = item.get("state")
    if not isinstance(state, str) or not state.strip():
        raise ValueError("Unexpected GitHub review state")
    return {
        "id": github_fields.positive_id(item.get("id")),
        "user": github_fields.account(item.get("user")),
        "state": state,
        "submitted_at": github_fields.optional_timestamp(item.get("submitted_at")),
    }
