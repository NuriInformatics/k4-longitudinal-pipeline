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


# Serialize migrations and reject changes to migration files already applied.
def migrate(directory: Path | None = None) -> list[str]:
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

        migration_directory = directory or ROOT / "sql/migrations"
        for path in sorted(migration_directory.glob("*.sql")):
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
