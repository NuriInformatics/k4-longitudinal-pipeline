from psycopg import Connection
from psycopg.errors import UniqueViolation
from psycopg.rows import DictRow

from app.config import validate_repository_name
from app.database import batches, sources
from app.database.connection import connect
from app.ingestion.transport.github import github_session
from app.ingestion.transport.repository_metadata import fetch_public_repository


class SourceError(ValueError):
    pass


def add_sources(repositories: list[str]) -> list[dict]:
    if not repositories:
        raise SourceError("Masukkan minimal satu repositori")
    names = sorted({_validated_name(name).lower() for name in repositories})
    with github_session() as session:
        identities = [fetch_public_repository(session, name) for name in names]
    if len({github_id for github_id, _ in identities}) != len(identities):
        raise SourceError("Dua nama repo memiliki ID GitHub yang sama")

    with connect() as db:
        return [
            _activate(db, github_id, name) for github_id, name in sorted(identities)
        ]


def _activate(db: Connection[DictRow], github_id: int, name: str) -> dict:
    if sources.conflicting_repository(db, github_id, name):
        raise SourceError(f"{name}: identitas GitHub bentrok dengan histori ingestion")
    try:
        source = sources.activate_source(db, github_id, name)
    except UniqueViolation:
        source = None
    if source is None:
        raise SourceError(
            f"{name}: nama atau ID GitHub bentrok dengan sumber tersimpan"
        )
    return source


def remove_source(repository: str) -> dict:
    repository = _validated_name(repository)
    with connect() as db:
        source = sources.source_by_name(db, repository)
        if source is None:
            raise SourceError(f"{repository}: sumber belum terdaftar")
        if job := batches.open_job(db, repository):
            raise SourceError(
                f"{repository}: batch {job['batch_id']} ({job['status']}) masih terbuka"
            )
        run = sources.blocking_run(db, repository)
        if run is not None:
            raise SourceError(
                f"{repository}: run {run['id']} ({run['status']}) masih terbuka"
            )
        return sources.deactivate_source(db, source["github_id"])


def require_active_source(db: Connection[DictRow], repository: str) -> dict:
    source = sources.source_by_name(db, _validated_name(repository))
    if source is None or not source["active"]:
        raise SourceError(
            f"{repository}: sumber tidak aktif. Daftarkan lewat add --repo."
        )
    if sources.conflicting_repository(db, source["github_id"], source["full_name"]):
        raise SourceError(
            f"{repository}: identitas sumber bentrok dengan histori ingestion"
        )
    return source


def list_sources() -> list[dict]:
    with connect() as db:
        return sources.list_sources(db)


def list_runs(repository: str) -> list[dict]:
    repository = _validated_name(repository)
    with connect() as db:
        return sources.list_runs(db, repository)


def _validated_name(repository: str) -> str:
    try:
        return validate_repository_name(repository)
    except ValueError as error:
        raise SourceError(str(error)) from None
