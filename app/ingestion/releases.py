from app.ingestion import github_fields


def parse_releases(records: list[dict]) -> list[dict]:
    return [_parse_release(item) for item in records]


def _parse_release(item: dict) -> dict:
    target = item.get("target_commitish")
    if not isinstance(target, str) or any(
        type(item.get(field)) is not bool for field in ("draft", "prerelease")
    ):
        raise ValueError("Unexpected GitHub release metadata")
    if "published_at" not in item:
        raise ValueError("Missing GitHub release publication field")
    return {
        "id": github_fields.positive_id(item.get("id")),
        "tag_name": github_fields.tag_name(item.get("tag_name")),
        "target_commitish": target,
        "draft": item["draft"],
        "prerelease": item["prerelease"],
        "published_at": github_fields.optional_timestamp(item["published_at"]),
    }
