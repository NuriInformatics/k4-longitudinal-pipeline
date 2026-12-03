import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.code_analysis import metrics
from app.code_analysis.churn import measure_churn
from app.pipeline.cli import main as cli
from tests.code_analysis import support


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repository = "elysiajs/elysia"
        self.ref = "refs/heads/main"
        support.git_command(self.path, "init", "-b", "main")
        support.git_command(
            self.path,
            "remote",
            "add",
            "origin",
            f"https://github.com/{self.repository}",
        )

    def test_churn_and_metrics_share_scope_and_reuse_snapshot(self):
        self._write("src/real.ts", "const value = 1;\n")
        self._write("src/nested/view.tsx", "const view = <div />;\n")
        self._write("src/hidden.d.ts", "declare const x: number;\n")
        self._write("src/nested/tests/test.ts", "const test = 1;\n")
        self._write("src/real.test.ts", "const test = 1;\n")
        self._write("example/moved.ts", "const moved = 1;\n")
        self._write("build.ts", "const build = 1;\n")
        support.commit(self.path, "Initial files", "2023-02-01")
        support.git_command(self.path, "mv", "example/moved.ts", "src/moved.ts")
        support.commit(self.path, "Enter scope", "2023-04-01")

        churn = measure_churn(self.repository, self.path, self.ref)
        with patch.object(metrics, "_analyze", side_effect=_fixture_analyze) as analyze:
            result = metrics.measure_metrics(self.repository, self.path, self.ref)
        self.assertEqual(analyze.call_count, 2)
        self.assertEqual(result["source_roots"], ["src"])
        for key in ("source_roots", "source_scope_version", "analysis_config_sha256"):
            self.assertEqual(churn[key], result[key])

        jan, feb, mar, apr = result["snapshots"][:4]
        self.assertIsNone(jan["commit_sha"])
        self.assertEqual(feb["commit_sha"], mar["commit_sha"])
        self.assertEqual([r["churn"] for r in churn["months"][:4]], [None, 2, 0, 1])
        files = result["snapshot_metrics"][apr["commit_sha"]]["files"]
        self.assertEqual(
            [row["path"] for row in files],
            ["src/moved.ts", "src/nested/view.tsx", "src/real.ts"],
        )

    def test_second_repository_uses_configured_package_scope(self):
        repository = "remix-run/react-router"
        support.git_command(
            self.path, "remote", "set-url", "origin", f"https://github.com/{repository}"
        )
        expected = [
            "packages/react-router/lib/router.ts",
            "packages/react-router/lib/routes-test-stub.tsx",
            "packages/router/router.ts",
        ]
        for path in expected + [
            "examples/demo.ts",
            "integration/runner.ts",
            "playground/app.tsx",
            "packages/react-router/__tests__/runner.ts",
            "packages/react-router-dev/vite/combine-urls-test.ts",
            "packages/react-router/tsup.config.rsc.ts",
            "packages/create-react-router/copy-template.ts",
        ]:
            self._write(path, "const value = 1;\n")
        support.commit(self.path, "Package sources and test fixture", "2023-01-01")
        churn = measure_churn(repository, self.path, self.ref)
        with patch.object(metrics, "_analyze", side_effect=_fixture_analyze):
            result = metrics.measure_metrics(repository, self.path, self.ref)
        self.assertEqual(churn["source_roots"], ["packages"])
        self.assertEqual(churn["months"][0]["churn"], len(expected))
        self.assertEqual(
            result["analysis_config_sha256"], churn["analysis_config_sha256"]
        )
        files = result["snapshot_metrics"][result["tip_sha"]]["files"]
        self.assertEqual([row["path"] for row in files], expected)

    def test_prisma_scope_keeps_shipped_helpers_not_repository_tooling(self):
        repository = "prisma/orm"
        support.git_command(
            self.path, "remote", "set-url", "origin", f"https://github.com/{repository}"
        )
        expected = [
            "packages/client/src/scripts/default-index.ts",
            "packages/engines/src/scripts/postinstall.ts",
            "packages/pg-worker/helpers/buffer.ts",
        ]
        for path in expected + [
            "helpers/repository.ts",
            "packages/bundle-size/calculate.ts",
            "packages/client/fixtures/blog/main.ts",
            "packages/client/helpers/build.ts",
            "packages/client/helpers/functional-test/run-tests.ts",
            "packages/client-engine-runtime/bench/interpreter.bench.ts",
            "packages/integration-tests/src/index.ts",
            "packages/query-plan-executor/examples/server.ts",
            "packages/type-benchmark-tests/basic/client-options.bench.ts",
        ]:
            self._write(path, "const value = 1;\n")
        support.commit(
            self.path, "Package and repository tooling fixture", "2023-01-01"
        )
        churn = measure_churn(repository, self.path, self.ref)
        with patch.object(metrics, "_analyze", side_effect=_fixture_analyze):
            result = metrics.measure_metrics(repository, self.path, self.ref)
        files = result["snapshot_metrics"][result["tip_sha"]]["files"]
        self.assertEqual([row["path"] for row in files], expected)
        self.assertEqual(churn["months"][0]["churn"], len(expected))

    def test_empty_zero_and_partial_are_distinct(self):
        self._write("example/excluded.ts", "const demo = 1;\n")
        support.commit(self.path, "Outside scope", "2023-01-01")
        self._write("src/empty.ts", "")
        support.commit(self.path, "Empty file", "2023-02-01")
        (self.path / "src/binary.ts").write_bytes(b"\0\xff")
        (self.path / "src/link.ts").symlink_to("../example/excluded.ts")
        self._write("src/broken.ts", "const broken = ;\n")
        support.commit(self.path, "Unanalyzable files", "2023-03-01")

        with patch.object(metrics, "_analyze", side_effect=_fixture_analyze):
            result = metrics.measure_metrics(self.repository, self.path, self.ref)
        snapshots = result["snapshot_metrics"]
        jan, feb, mar = [
            snapshots[row["commit_sha"]] for row in result["snapshots"][:3]
        ]
        self.assertEqual(jan, {"status": "empty", "total_loc": 0, "files": []})
        self.assertEqual((feb["status"], feb["total_loc"]), ("complete", 0))
        self.assertEqual((mar["status"], mar["total_loc"]), ("partial", None))
        self.assertEqual(
            {row["path"]: row["status"] for row in mar["files"]},
            {
                "src/binary.ts": "unsupported",
                "src/broken.ts": "parse_error",
                "src/empty.ts": "complete",
                "src/link.ts": "unsupported",
            },
        )

    def test_cli_metrics_does_not_load_environment(self):
        with (
            patch.object(cli, "measure_metrics", return_value={"snapshots": []}),
            patch.object(cli, "print_json") as output,
            patch.object(cli, "load_environment") as load_environment,
        ):
            self.assertEqual(
                cli.main(
                    [
                        "metrics",
                        "--repo",
                        self.repository,
                        "--path",
                        ".",
                        "--ref",
                        self.ref,
                    ]
                ),
                0,
            )
        output.assert_called_once_with({"snapshots": []})
        load_environment.assert_not_called()

    def test_analyzer_rejects_version_mismatch(self):
        response = {"tool": "typescript", "tool_version": "0.0.0", "files": []}
        with (
            patch.object(metrics.shutil, "which", return_value="/usr/bin/node"),
            patch.object(metrics.subprocess, "run") as run,
        ):
            run.return_value.stdout = json.dumps(response).encode()
            with self.assertRaisesRegex(metrics.MetricsError, "version"):
                metrics._analyze([], "5.9.3")
            self.assertEqual(run.call_args.kwargs["env"], {})

    def _write(self, path, text):
        file = self.path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)


def _fixture_analyze(inputs, _version):
    files = []
    for item in inputs:
        broken = item["path"] == "src/broken.ts"
        files.append(
            {
                "path": item["path"],
                "status": "parse_error" if broken else "complete",
                "loc": None if broken else len(item["source"].splitlines()),
                "functions": None if broken else [],
            }
        )
    return files
