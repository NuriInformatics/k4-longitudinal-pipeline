import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from app.code_analysis import git
from app.config import load_study
from app.database.code_analysis import git_history as history_repo
from app.database.connection import connect
from app.helpers import env
from app.pipeline.cli.main import main
from app.pipeline.code_analysis.git_history import ingest_history
from app.pipeline.runs.runner import WorkerBusy, execute
from app.pipeline.runs.runs import create_run
from tests.pipeline.support import (
    DUMMY_TOKEN,
    prepare_test_database,
    register_fixture,
    requires_postgres,
    response,
)

REPOSITORY = "owner/git-history-test"
REF = "refs/heads/main"


class LocalGitFixture(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self._git("init", "--bare", "--object-format=sha1")
        self._git("config", "remote.origin.url", f"https://github.com/{REPOSITORY}.git")
        self.tree = self._git("mktree", input_text="")
        self.base = self._commit("2022-12-31T23:59:59Z", "Before study")
        self.first = self._commit("2024-02-08T00:00:00Z", "Main", self.base)
        self.second = self._commit("2023-01-01T00:00:00Z", "Side", self.base)
        self.merge = self._commit(
            "2025-11-05T00:00:00Z", "Merge\n\nBody", self.first, self.second
        )
        self.tip = self._commit(
            "2026-01-01T00:00:00Z", "Exclusive endpoint", self.merge
        )
        self._git("update-ref", REF, self.tip)

    def _commit(self, date, message, *parents):
        args = [value for sha in parents for value in ("-p", sha)]
        return self._git("commit-tree", self.tree, *args, input_text=message, date=date)

    def _git(self, *args, input_text=None, date="2023-01-01T00:00:00Z"):
        env = os.environ | {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Fixture Author",
            "GIT_AUTHOR_EMAIL": "author@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture Committer",
            "GIT_COMMITTER_EMAIL": "committer@example.invalid",
            "GIT_AUTHOR_DATE": date,
            "GIT_COMMITTER_DATE": date,
        }
        return subprocess.run(
            ["git", "-C", str(self.path), *args],
            env=env,
            text=True,
            input=input_text,
            capture_output=True,
            check=True,
            timeout=15,
        ).stdout.strip()


class GitHistoryParsingTests(LocalGitFixture):
    def test_full_ref_resolves_and_window_does_not_drop_side_commits(self):
        git_dir = git.open_repository(self.path, REPOSITORY)
        self.assertEqual(git.resolve_tip(git_dir, REF), self.tip)
        records = git.read_commits(
            git_dir,
            self.tip,
            datetime(2023, 1, 1, tzinfo=UTC),
            datetime(2026, 1, 1, tzinfo=UTC),
        )
        by_sha = {row["sha"]: row for row in records}
        self.assertEqual(set(by_sha), {self.first, self.second, self.merge})
        self.assertEqual(by_sha[self.merge]["parents"], [self.first, self.second])
        self.assertEqual(by_sha[self.first]["parents"], [self.base])
        self.assertEqual(by_sha[self.merge]["message"].rstrip(), "Merge\n\nBody")
        self.assertNotEqual(
            by_sha[self.merge]["author"], by_sha[self.merge]["committer"]
        )

    def test_wrong_origin_unqualified_ref_and_shallow_clone_are_rejected(self):
        with self.assertRaisesRegex(git.GitHistoryError, "origin"):
            git.open_repository(self.path, "owner/different")
        for ref in ("main", "--all", REF + "~1"):
            with self.subTest(ref=ref), self.assertRaises(git.GitHistoryError):
                git.resolve_tip(self.path, ref)
        (self.path / "shallow").write_text(self.first + "\n")
        with self.assertRaisesRegex(git.GitHistoryError, "Shallow"):
            git.open_repository(self.path, REPOSITORY)


@requires_postgres
class GitHistoryIngestionTests(LocalGitFixture):
    @classmethod
    def setUpClass(cls):
        prepare_test_database()
        register_fixture(12345671, REPOSITORY)

    def setUp(self):
        super().setUp()
        study = load_study().model_copy(update={"repositories": [REPOSITORY]})
        self.enterContext(
            patch(
                "app.pipeline.code_analysis.git_history.load_study", return_value=study
            )
        )
        metadata = {
            "id": 12345671,
            "full_name": REPOSITORY,
            "owner": {"login": "owner"},
            "name": "git-history-test",
            "default_branch": "main",
            "created_at": "2022-01-01T00:00:00Z",
        }
        with (
            patch("app.pipeline.runs.runs.load_study", return_value=study),
            patch.dict(os.environ, {env.GITHUB_TOKEN: DUMMY_TOKEN}),
            patch(
                "requests.Session.get", side_effect=[response(metadata), response([])]
            ),
        ):
            execute(create_run(REPOSITORY))

    def test_history_rolls_back_and_reuses_only_same_ref_and_tip(self):
        self._assert_rollback()
        scan = self._run_cli()
        self.assertFalse(scan["reused"])
        self.assertEqual(scan["tip_sha"], self.tip)
        self.assertEqual(scan["commit_count"], 3)
        with patch.object(
            git, "read_commits", side_effect=AssertionError("Scan already exists")
        ):
            again = ingest_history(REPOSITORY, self.path, REF)
        self.assertEqual(str(again["id"]), scan["id"])
        self.assertTrue(again["reused"])

        self._git("update-ref", REF, self.first)
        moved = ingest_history(REPOSITORY, self.path, REF)
        self.assertNotEqual(str(moved["id"]), scan["id"])
        self.assertEqual(moved["commit_count"], 1)
        self._assert_stored_history()

    def _assert_rollback(self):
        original = history_repo.insert_scan_commits
        with connect() as db:
            before = _history_counts(db)

        def fail_after_write(*args):
            original(*args)
            raise RuntimeError("Injected write failure")

        with (
            patch.object(
                history_repo, "insert_scan_commits", side_effect=fail_after_write
            ),
            self.assertRaisesRegex(RuntimeError, "Injected"),
        ):
            ingest_history(REPOSITORY, self.path, REF)
        with connect(autocommit=True) as db:
            self.assertEqual(_history_counts(db), before)
            db.execute(
                "SELECT pg_advisory_lock(289112025, hashtext(lower(%s)))", (REPOSITORY,)
            )
            with self.assertRaises(WorkerBusy):
                ingest_history(REPOSITORY, self.path, REF)

    def _run_cli(self):
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch("app.pipeline.cli.main.load_environment"),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            result = main(
                [
                    "git-history",
                    "--repo",
                    REPOSITORY,
                    "--path",
                    str(self.path),
                    "--ref",
                    REF,
                ]
            )
        self.assertEqual(result, 0, errors.getvalue())
        return json.loads(output.getvalue())

    def _assert_stored_history(self):
        with connect() as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*) AS n FROM operational.commits WHERE repository_id = %s",
                    (12345671,),
                ).fetchone()["n"],
                3,
            )
            parents = db.execute(
                """
                SELECT parent_order, parent_sha
                FROM operational.commit_parents AS parent
                JOIN operational.commits AS commit ON commit.id = parent.commit_id
                WHERE commit.sha = %s
                ORDER BY parent_order
                """,
                (self.merge,),
            ).fetchall()
            self.assertEqual(
                parents,
                [
                    {"parent_order": 1, "parent_sha": self.first},
                    {"parent_order": 2, "parent_sha": self.second},
                ],
            )
            identities = db.execute(
                """
                SELECT mapping_status, account_id FROM operational.git_identities
                WHERE git_email IN ('author@example.invalid', 'committer@example.invalid')
                """
            ).fetchall()
            self.assertEqual(
                identities, [{"mapping_status": "unresolved", "account_id": None}] * 2
            )


def _history_counts(db):
    return db.execute(
        """
        SELECT (SELECT count(*) FROM operational.git_history_scans) AS scans,
               (SELECT count(*) FROM operational.commits) AS commits,
               (SELECT count(*) FROM operational.git_identities) AS identities,
               (SELECT count(*) FROM operational.commit_parents) AS parents
        """
    ).fetchone()
