from datetime import datetime
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import DictRow


def find_scan(
    db: Connection[DictRow], study_id: UUID, repository_id: int, ref: str, tip: str
) -> dict | None:
    return db.execute(
        """
        SELECT scan.*, count(member.commit_id) AS commit_count
        FROM operational.git_history_scans AS scan
        LEFT JOIN operational.git_history_scan_commits AS member ON member.scan_id = scan.id
        WHERE scan.study_id = %s AND scan.repository_id = %s AND scan.ref = %s AND scan.tip_sha = %s
        GROUP BY scan.id
        """,
        (study_id, repository_id, ref, tip),
    ).fetchone()


def insert_scan(
    db: Connection[DictRow],
    study_id: UUID,
    repository_id: int,
    ref: str,
    tip: str,
    observed_at: datetime,
) -> UUID:
    return db.execute(
        """
        INSERT INTO operational.git_history_scans (id, study_id, repository_id, ref, tip_sha, observed_at)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (uuid4(), study_id, repository_id, ref, tip, observed_at),
    ).fetchone()["id"]


def insert_scan_commits(
    db: Connection[DictRow],
    scan_id: UUID,
    repository_id: int,
    commits: list[dict],
    observed_at: datetime,
) -> None:
    identities = {}
    for commit in commits:
        commit_id = _store_commit(db, repository_id, commit, identities, observed_at)
        db.execute(
            """
            INSERT INTO operational.git_history_scan_commits (scan_id, repository_id, commit_id)
            VALUES (%s, %s, %s)
            """,
            (scan_id, repository_id, commit_id),
        )


def find_commit_id(db: Connection[DictRow], repository_id: int, sha: str) -> int | None:
    row = db.execute(
        "SELECT id FROM operational.commits WHERE repository_id = %s AND sha = %s",
        (repository_id, sha),
    ).fetchone()
    return None if row is None else row["id"]


def store_commit(
    db: Connection[DictRow], repository_id: int, commit: dict, observed_at: datetime
) -> int:
    return _store_commit(db, repository_id, commit, {}, observed_at)


def _store_commit(
    db: Connection[DictRow],
    repository_id: int,
    commit: dict,
    identities: dict,
    observed_at: datetime,
) -> int:
    for identity in (commit["author"], commit["committer"]):
        if identity not in identities:
            identities[identity] = _identity_id(db, identity)
    return _insert_commit(db, repository_id, commit, identities, observed_at)


def _identity_id(db: Connection[DictRow], identity: tuple[str, str]) -> int | None:
    if not any(identity):
        return None
    db.execute(
        """
        INSERT INTO operational.git_identities (git_name, git_email)
        VALUES (%s, %s)
        ON CONFLICT (git_name, git_email) DO NOTHING
        """,
        identity,
    )
    return db.execute(
        "SELECT id FROM operational.git_identities WHERE git_name = %s AND git_email = %s",
        identity,
    ).fetchone()["id"]


def _insert_commit(
    db: Connection[DictRow],
    repository_id: int,
    commit: dict,
    identities: dict,
    observed_at: datetime,
) -> int:
    row = db.execute(
        """
        INSERT INTO operational.commits (
            repository_id, sha, author_identity_id, committer_identity_id,
            authored_at, committed_at, message, observed_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (repository_id, sha) DO NOTHING
        RETURNING id
        """,
        (
            repository_id,
            commit["sha"],
            identities[commit["author"]],
            identities[commit["committer"]],
            commit["authored_at"],
            commit["committed_at"],
            commit["message"],
            observed_at,
        ),
    ).fetchone()
    if row is None:
        return find_commit_id(db, repository_id, commit["sha"])

    with db.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO operational.commit_parents (commit_id, parent_order, parent_sha)
            VALUES (%s, %s, %s)
            """,
            [(row["id"], order, sha) for order, sha in enumerate(commit["parents"], 1)],
        )
    return row["id"]
