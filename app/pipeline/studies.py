import hashlib
import json
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app.config import Study
from app.database import pipeline as pipeline_repo


def store_study(db: Connection[DictRow], study: Study) -> UUID:
    definition = study.model_dump(mode="json")
    fingerprint = hashlib.sha256(
        json.dumps(definition, sort_keys=True).encode()
    ).hexdigest()
    return pipeline_repo.store_study(db, fingerprint, definition)
