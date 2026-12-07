import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from app.config import ROOT


class LauncherTests(unittest.TestCase):
    def test_add_file_streams_host_paths_from_the_callers_directory(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            compose = root / "podman-compose"
            compose.write_text('#!/bin/sh\nprintf "%s\\n" "$PWD" "$*"\ncat\n')
            compose.chmod(0o700)
            launcher = root / "pipeline"
            launcher.symlink_to(ROOT / "pipeline")
            repos = root / "repo list.txt"
            content = "owner/one, owner/two\n"
            repos.write_text(content, encoding="utf-8")
            env = os.environ | {"PATH": f"{root}:{os.defpath}"}

            for path in (repos, Path(repos.name)):
                with self.subTest(path=path):
                    result = subprocess.run(
                        ["pipeline", "add", "--file", str(path)],
                        cwd=root,
                        env=env,
                        check=True,
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    self.assertEqual(
                        result.stdout,
                        f"{ROOT}\n-p longitudinal run --rm -T --no-deps worker add --stdin\n"
                        + content,
                    )
