import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.code_analysis import metrics
from app.config import load_study
from app.helpers import env
from app.pipeline.runs.runner import execute
from app.pipeline.runs.runs import create_run
from tests.code_analysis import support as git_fixture
from tests.pipeline.support import DUMMY_TOKEN, register_fixture, response

REPOSITORY = "elysiajs/elysia"
REF = "refs/heads/main"


def prepare_repository(test):
    path = Path(test.enterContext(tempfile.TemporaryDirectory()))
    git_fixture.git_command(path, "init", "-b", "main")
    git_fixture.git_command(
        path, "remote", "add", "origin", f"https://github.com/{REPOSITORY}"
    )
    (path / "README.md").write_text("No TypeScript\n")
    git_fixture.commit(path, "Root", "2023-01-01")

    study = load_study().model_copy(
        update={"repositories": [REPOSITORY], "title": test.id()}
    )
    for module in (
        "runs.runs",
        "code_analysis.git_history",
        "code_analysis.snapshot_metrics",
        "datasets.verify_issue_coverage",
    ):
        test.enterContext(
            patch(f"app.pipeline.{module}.load_study", return_value=study)
        )
    test.enterContext(patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}))
    test.enterContext(patch.object(metrics, "_analyze", return_value=[]))
    return path


def metadata():
    return {
        "id": 43,
        "full_name": REPOSITORY,
        "owner": {"login": "elysiajs"},
        "name": "elysia",
        "default_branch": "main",
        "created_at": "2022-01-01T00:00:00Z",
    }


def ingest(mode, issues):
    return execute_fixture(mode, [response(metadata()), response(issues)])


def execute_fixture(mode, pages, **scope):
    register_fixture(metadata()["id"], REPOSITORY)
    with patch("requests.Session.get", side_effect=pages):
        run = create_run(REPOSITORY, mode=mode, **scope)
        assert execute(run)["status"] == "completed"
        return run


def issue(number, timestamp):
    return {
        "id": 890000 + number,
        "number": 890000 + number,
        "state": "open",
        "title": "Fixture",
        "created_at": timestamp,
        "updated_at": timestamp,
        "labels": [],
    }
