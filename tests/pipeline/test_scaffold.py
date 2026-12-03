import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pydantic import ValidationError

from app.config import DEFAULT_STUDY_CONFIG, Study, load_environment, load_study
from app.helpers import env
from app.pipeline.__main__ import main

CONFIG = str(DEFAULT_STUDY_CONFIG)


class ScaffoldTests(unittest.TestCase):
    def test_load_environment_maps_password_without_overriding_process_value(self):
        file_password = "test-only"
        with TemporaryDirectory() as temporary:
            env_file = Path(temporary) / "test.env"
            env_file.write_text(f"{env.POSTGRES_PASSWORD}={file_password}\n")

            with patch.dict(os.environ, {}, clear=True):
                load_environment(env_file)
                self.assertEqual(os.environ[env.PGPASSWORD], file_password)

            with patch.dict(os.environ, {env.PGPASSWORD: "existing"}, clear=True):
                load_environment(env_file)
                self.assertEqual(os.environ[env.PGPASSWORD], "existing")

    def test_validate_cli(self):
        output = io.StringIO()
        with (
            patch.dict("os.environ", {env.STUDY_CONFIG: CONFIG}),
            redirect_stdout(output),
        ):
            self.assertEqual(main(["validate"]), 0)
            expected_repositories = load_study().repositories
        study = json.loads(output.getvalue())
        self.assertEqual(study["source_language"], "TypeScript")
        self.assertEqual(study["start"], "2023-01-01")
        self.assertEqual(study["repositories"], expected_repositories)
        self.assertEqual(len(study["research_questions"]), 3)

    def test_invalid_configuration(self):
        with patch.dict("os.environ", {env.STUDY_CONFIG: CONFIG}):
            valid = load_study().model_dump()
        for change in (
            {"start": date(2026, 1, 1)},
            {"start": date(2023, 1, 2)},
            {"source_language": "Python"},
            {"repositories": ["https://github.com/owner/repo"]},
            {"repositories": ["owner/repo", "OWNER/REPO"]},
            {"research_questions": ["Satu?", "Dua?"]},
        ):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                Study.model_validate(valid | change)

    def test_incremental_passes_mode_to_runner(self):
        repository = "honojs/hono"
        page_size = 5
        max_pages = 2
        with (
            patch("app.pipeline.__main__.load_environment"),
            patch(
                "app.pipeline.__main__.create_run", return_value="test-run"
            ) as create,
            patch(
                "app.pipeline.__main__.execute", return_value={"status": "paused"}
            ) as run,
            redirect_stderr(io.StringIO()),
            redirect_stdout(io.StringIO()),
        ):
            result = main(
                [
                    "incremental",
                    "--repo",
                    repository,
                    "--page-size",
                    str(page_size),
                    "--max-pages",
                    str(max_pages),
                ]
            )

        self.assertEqual(result, 0)
        create.assert_called_once_with(repository, page_size, mode="incremental")
        run.assert_called_once_with("test-run", max_pages, False)

    def test_resume_requires_run_id(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            main(["resume"])
        self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
