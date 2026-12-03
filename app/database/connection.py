import re
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from app.config import ROOT


@contextmanager
def connect(*, autocommit: bool = False):
    with psycopg.connect(
        connect_timeout=10, row_factory=dict_row, autocommit=autocommit
    ) as connection:
        yield connection


def _migration_paths(directory: Path) -> list[Path]:
    paths = {}
    for path in directory.rglob("*.sql"):
        match = re.fullmatch(r"([0-9]+)_.+\.sql", path.name)
        if not match:
            raise ValueError(f"Invalid migration filename: {path.name}")
        number = int(match[1])
        if number in paths:
            raise ValueError(f"Duplicate migration number: {number}")
        paths[number] = path
    if not paths:
        raise ValueError(f"No SQL migrations found in {directory}")
    return [paths[number] for number in sorted(paths)]


# Serialize migrations and reject changes to migration files already applied.
def migrate(directory: Path | None = None) -> list[str]:
    paths = _migration_paths(directory or ROOT / "sql/migrations")
    applied = []

    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(289112023)")
        db.execute("CREATE SCHEMA IF NOT EXISTS pipeline")
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS pipeline.migrations (
                name text PRIMARY KEY,
                checksum text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )

        for path in paths:
            content = path.read_bytes()
            checksum = sha256(content).hexdigest()
            previous = db.execute(
                "SELECT checksum FROM pipeline.migrations WHERE name = %s",
                (path.name,),
            ).fetchone()

            if previous:
                if previous["checksum"] != checksum:
                    raise ValueError(f"Applied migration changed: {path.name}")
                continue

            db.execute(content.decode("utf-8"))
            db.execute(
                """
                INSERT INTO pipeline.migrations (name, checksum)
                VALUES (%s, %s)
                """,
                (path.name, checksum),
            )
            applied.append(path.name)

    return applied
