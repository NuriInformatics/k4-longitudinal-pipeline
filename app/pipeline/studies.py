import hashlib
import json
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app.config import Study
from app.database import pipeline as pipeline_repo


def store_study(db: Connection[DictRow], study: Study) -> UUID:
    definition = study.model_dump(mode="json")
    return pipeline_repo.store_study(db, _fingerprint(definition), definition)


def find_study_id(db: Connection[DictRow], study: Study) -> UUID | None:
    return pipeline_repo.find_study_id(db, _fingerprint(study.model_dump(mode="json")))


def _fingerprint(definition: dict) -> str:
    return hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()
