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
from app.pipeline.cli.main import main
from app.pipeline.cli.parser import build_parser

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
            patch("app.pipeline.cli.main.load_environment"),
            patch(
                "app.pipeline.cli.main.create_run", return_value="test-run"
            ) as create,
            patch(
                "app.pipeline.cli.main.execute", return_value={"status": "paused"}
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

    def test_issue_ingestion_cli_defaults_to_full_runs(self):
        parser = build_parser()
        for command in ("initial", "incremental"):
            with self.subTest(command=command):
                args = parser.parse_args([command, "--repo", "honojs/hono"])
                self.assertEqual(args.page_size, 100)
                self.assertEqual(args.max_pages, 0)
        resume = parser.parse_args(
            ["resume", "--run-id", "00000000-0000-0000-0000-000000000000"]
        )
        self.assertEqual(resume.max_pages, 0)

    def test_add_defaults_to_target_repositories(self):
        study = load_study()
        with (
            patch.dict("os.environ", {env.STUDY_CONFIG: CONFIG}),
            patch("app.pipeline.cli.main.load_environment"),
            patch("app.pipeline.cli.main.sources.add_sources", return_value=[]) as add,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["add"]), 0)
            add.assert_called_once_with(study.repositories)

            add.reset_mock()
            self.assertEqual(main(["add", "--repo", "owner/repo"]), 0)
            add.assert_called_once_with(["owner/repo"])

    def test_add_reads_comma_and_newline_separated_repositories(self):
        with (
            patch("sys.stdin", io.StringIO("owner/one, owner/two\n\nowner/three\n")),
            patch("app.pipeline.cli.main.load_environment"),
            patch("app.pipeline.cli.main.sources.add_sources", return_value=[]) as add,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["add", "--stdin"]), 0)
        add.assert_called_once_with(["owner/one", "owner/two", "owner/three"])

    def test_add_rejects_empty_stdin_without_defaulting_to_target(self):
        output = io.StringIO()
        with (
            patch("sys.stdin", io.StringIO(" ,\n")),
            patch("app.pipeline.cli.main.load_environment"),
            patch("app.pipeline.cli.main.sources.add_sources") as add,
            redirect_stderr(output),
        ):
            self.assertEqual(main(["add", "--stdin"]), 1)
        add.assert_not_called()
        self.assertIn("Daftar repo dari stdin kosong", output.getvalue())

    def test_add_rejects_stdin_combined_with_repo(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            main(["add", "--stdin", "--repo", "owner/repo"])
        self.assertEqual(error.exception.code, 2)

    def test_resume_requires_run_id(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            main(["resume"])
        self.assertEqual(error.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
