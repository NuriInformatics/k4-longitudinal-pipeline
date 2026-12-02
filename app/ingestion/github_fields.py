from datetime import datetime
from string import hexdigits


def positive_id(value: object, upper: int = 2**63) -> int:
    if type(value) is not int or not 0 < value < upper:
        raise ValueError("Unexpected GitHub ID or number")
    return value


def timestamp(value: object) -> datetime:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            pass
        else:
            if parsed.tzinfo is not None:
                return parsed
    raise ValueError("Unexpected GitHub timestamp")


def optional_timestamp(value: object) -> datetime | None:
    return None if value is None else timestamp(value)


def tag_name(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value.endswith(".")
        or ".." in value
        or "@{" in value
        or any(c in " ~^:?*[\\\\" or ord(c) < 32 or ord(c) == 127 for c in value)
        or any(
            not part or part.startswith(".") or part.endswith(".lock")
            for part in value.split("/")
        )
    ):
        raise ValueError("Unexpected GitHub tag name")
    return value


def commit_sha(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 40
        or any(c not in hexdigits for c in value)
    ):
        raise ValueError("Unexpected GitHub commit SHA")
    return value


def account(user: object) -> dict | None:
    if user is None:
        return None
    if not isinstance(user, dict) or any(
        not isinstance(user.get(key), str) or not user[key].strip()
        for key in ("login", "type")
    ):
        raise ValueError("Unexpected GitHub account")
    positive_id(user.get("id"))
    return user
