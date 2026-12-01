import json
import sys


def print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def print_error(message: str) -> None:
    print(message, file=sys.stderr)
