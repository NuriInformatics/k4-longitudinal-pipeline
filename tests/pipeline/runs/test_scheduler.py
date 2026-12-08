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
                return_value={"results": [{"status": "timeout"}]},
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

    def test_timeout_kills_process_group_and_reports_last_stage(self):
        run_id = "00000000-0000-0000-0000-000000000001"
        script = (
            "import sys, time, subprocess; "
            f'print(\'{{"stage":"ingest_issues","issue_run_id":"{run_id}"}}\', file=sys.stderr, flush=True); '
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); time.sleep(30)"
        )
        popen = subprocess.Popen
        with (
            patch.object(
                scheduler.subprocess,
                "Popen",
                side_effect=lambda _, **kw: popen([sys.executable, "-c", script], **kw),
            ),
            patch.object(scheduler, "_record_timeout", return_value=None) as record,
        ):
            started = time.monotonic()
            result = scheduler._run_one("owner/repo", None, 1)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["stage"], "ingest_issues")
        record.assert_called_once_with("owner/repo", run_id)
