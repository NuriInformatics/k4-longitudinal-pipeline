import re
from datetime import date

from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import BadRequest

from app.config import validate_repository_name

_DEFAULT_LIMIT = 50
_MAX_LIMIT = 100
_MAX_OFFSET = 10_000
_PAGINATION_KEYS = {"limit", "offset"}


def version_filters(args: MultiDict) -> dict:
    check_keys(args, _PAGINATION_KEYS | {"repo"})
    return {"repository": repository_filter(args), **_pagination(args)}


def repository_filter(args: MultiDict) -> str | None:
    repository = args.get("repo")
    if repository is not None:
        try:
            validate_repository_name(repository)
        except ValueError as error:
            raise BadRequest(str(error)) from None
    return repository


def series_filters(args: MultiDict) -> dict:
    check_keys(args, _PAGINATION_KEYS | {"from", "to"})
    return {**month_range(args), **_pagination(args)}


def month_range(args: MultiDict) -> dict:
    start = _month(args, "from")
    end = _month(args, "to")
    if start is not None and end is not None and start > end:
        raise BadRequest("from tidak boleh sesudah to")
    return {"start": start, "end": end}


def check_keys(args: MultiDict, allowed: set[str]) -> None:
    if set(args) - allowed or any(len(values) != 1 for _, values in args.lists()):
        raise BadRequest("Parameter query tidak dikenal atau berulang")


def log_kinds(args: MultiDict, allowed: set[str], kinds: dict[str, str]) -> list[str]:
    args = args.copy()
    selected = args.poplist("kind")
    check_keys(args, allowed)
    if len(selected) != len(set(selected)) or set(selected) - kinds.keys():
        raise BadRequest("Kategori log tidak valid.")
    return selected


def _pagination(args: MultiDict) -> dict:
    return {
        "limit": _integer(args, "limit", _DEFAULT_LIMIT, 1, _MAX_LIMIT),
        "offset": _integer(args, "offset", 0, 0, _MAX_OFFSET),
    }


def _integer(
    args: MultiDict, key: str, default: int, minimum: int, maximum: int
) -> int:
    value = args.get(key)
    if value is None:
        return default
    if re.fullmatch(r"[0-9]{1,5}", value) and minimum <= int(value) <= maximum:
        return int(value)
    raise BadRequest(f"{key} harus bilangan bulat {minimum}–{maximum}")


def _month(args: MultiDict, key: str) -> date | None:
    value = args.get(key)
    if value is None:
        return None
    if re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", value):
        try:
            return date.fromisoformat(f"{value}-01")
        except ValueError:
            pass
    raise BadRequest(f"{key} harus berformat YYYY-MM")
