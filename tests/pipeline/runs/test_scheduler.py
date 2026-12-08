import io
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock, Thread
from unittest.mock import patch

from app.pipeline.cli.main import main
from app.pipeline.cli.parser import build_parser
from app.pipeline.runs import scheduler


class SchedulerTests(unittest.TestCase):
    def test_run_cli_defaults_and_partial_failure_exit(self):
        args = build_parser().parse_args(["run", "all"])
        self.assertEqual((args.workers, args.timeout), (5, 600))
        with (
            patch("app.pipeline.cli.main.load_environment"),
            patch(
                "app.pipeline.cli.main.run_queue",
                return_value={"results": [{"status": "failed"}]},
            ) as run,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["run", "all"]), 1)
            run.assert_called_once_with(None, None, 5, 600)
        for args in (
            [],
            ["all", "--timeout", "0"],
            ["all", "--ref", "x"],
            ["all", "--workers", "6"],
            ["all", "--repo", "owner/repo"],
        ):
            with (
                self.subTest(args=args),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                main(["run", *args])

    def test_queue_caps_parallelism_and_continues_after_failure(self):
        lock = Lock()
        first_wave = Barrier(5, timeout=5)
        active = peak = 0
        repositories = [f"owner/repo-{i}" for i in range(7)]
        sources = [{"full_name": name, "active": True} for name in repositories]
        sources.append({"full_name": "owner/disabled", "active": False})

        def work(name, ref, timeout):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                if name in repositories[:5]:
                    first_wave.wait()
                return {
                    "status": "failed" if name == repositories[0] else "completed",
                    "stage": "test",
                }
            finally:
                with lock:
                    active -= 1

        with (
            patch.object(scheduler, "list_sources", return_value=sources),
            patch.object(scheduler, "_run_one", side_effect=work),
            redirect_stderr(io.StringIO()),
        ):
            result = scheduler.run_queue(None, None, 5, 600)
        self.assertEqual(peak, 5)
        self.assertEqual([row["repository"] for row in result["results"]], repositories)
        self.assertEqual(
            [row["status"] for row in result["results"]], ["failed"] + ["completed"] * 6
        )

    def test_streams_progress_before_worker_exits(self):
        with TemporaryDirectory() as directory:
            release = Path(directory) / "release"
            script = (
                "import sys, time; from pathlib import Path\n"
                'print(\'{"stage":"ingest_reviews","page":2}\', file=sys.stderr, flush=True)\n'
                "while not Path(sys.argv[1]).exists(): time.sleep(.01)\n"
                'print(\'{"status":"completed"}\')\n'
            )
            logged = Event()
            results = []
            popen = subprocess.Popen

            def log(repository, message):
                if (repository, message) == ("owner/repo", "ingest_reviews page=2"):
                    logged.set()

            with (
                patch.object(
                    scheduler.subprocess,
                    "Popen",
                    side_effect=lambda _, **kw: popen(
                        [sys.executable, "-c", script, str(release)], **kw
                    ),
                ),
                patch.object(scheduler, "_log", side_effect=log),
            ):
                worker = Thread(
                    target=lambda: results.append(
                        scheduler._run_one("owner/repo", None, 5)
                    )
                )
                worker.start()
                try:
                    self.assertTrue(logged.wait(3))
                    self.assertTrue(worker.is_alive())
                finally:
                    release.touch()
                    worker.join()
        self.assertEqual(
            results, [{"stage": "ingest_reviews", "page": 2, "status": "completed"}]
        )

    def test_healthy_worker_can_outlive_retry_budget(self):
        script = 'import time; time.sleep(1.2); print(\'{"status":"completed"}\')'
        result = self._run_script(script)
        self.assertEqual(result["status"], "completed")

    def test_successful_retry_disarms_deadline_without_stage_change(self):
        script = (
            "import json, sys, time; "
            'print(json.dumps(dict(stage="ingest_issues", retry_deadline=time.monotonic()+1, '
            'retry_error="ReadTimeout")), file=sys.stderr, flush=True); '
            'print(\'{"stage":"ingest_issues","retry_deadline":null}\', file=sys.stderr, flush=True); '
            'time.sleep(1.2); print(\'{"status":"completed"}\')'
        )
        result = self._run_script(script)
        self.assertEqual(result["status"], "completed")

    def test_error_starts_deadline_and_stalled_retry_fails(self):
        script = (
            "import json, subprocess, sys, time; time.sleep(1.2); "
            'print(json.dumps(dict(stage="ingest_issues", retry_deadline=time.monotonic()+1, '
            'retry_error="ReadTimeout")), file=sys.stderr, flush=True); '
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); time.sleep(30)"
        )
        start = time.monotonic()
        result = self._run_script(script)
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "retry_budget_exhausted")
        self.assertEqual(result["stage"], "ingest_issues")
        self.assertIn("ReadTimeout", result["error"])

    def _run_script(self, script):
        popen = subprocess.Popen
        with patch.object(
            scheduler.subprocess,
            "Popen",
            side_effect=lambda _, **kw: popen([sys.executable, "-c", script], **kw),
        ) as launch:
            result = scheduler._run_one("owner/repo", None, 1)
        self.assertEqual(launch.call_args.args[0][-2:], ["owner/repo", "1"])
        return result
