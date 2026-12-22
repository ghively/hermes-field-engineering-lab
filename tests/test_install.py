"""install.sh, run with a stand-in `hermes` that only writes down how it was called."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from fieldlab.cli import PROD
from fieldlab.mcp_client import REPO_ROOT

GOOD = ("OPENROUTER_API_KEY=k\nSLACK_BOT_TOKEN=b\nSLACK_APP_TOKEN=a\nSLACK_ALLOWED_USERS=U1\n"
        f"GATEWAY_ALLOW_ALL_USERS=false\nLARKFIELD_STATE_DIR=/tmp/x\nFIELDLAB_ROOT={REPO_ROOT}\n")


@unittest.skipIf(os.name == "nt", "shell script")
class InstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)
        (self.dir / "bin").mkdir()
        self.calls = self.dir / "calls"
        hermes = self.dir / "bin" / "hermes"
        hermes.write_text(f'#!/bin/sh\necho "$@" >> "{self.calls}"\n')
        hermes.chmod(0o755)

    def _install(self, env_text, home="home"):
        target = self.dir / home
        target.mkdir(exist_ok=True)
        if env_text is not None:
            (target / ".env").write_text(env_text)
        env = dict(os.environ, PATH=f"{self.dir / 'bin'}{os.pathsep}{os.environ['PATH']}", PYTHON=sys.executable)
        return subprocess.run(["bash", str(PROD / "install.sh"), home], cwd=self.dir, env=env,
                              capture_output=True, text=True, timeout=120)

    def test_good_env_installs_with_an_absolute_working_directory(self):
        proc = self._install(GOOD, "my home")     # relative, with a space
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("cron create", self.calls.read_text())
        cfg = yaml.safe_load((self.dir / "my home" / "config.yaml").read_text())
        self.assertEqual(cfg["terminal"]["cwd"], str(self.dir / "my home" / "workspace"))

    def test_an_open_bot_is_never_switched_on(self):
        for line in ('GATEWAY_ALLOW_ALL_USERS="true"', "export GATEWAY_ALLOW_ALL_USERS=true", "SLACK_ALLOW_ALL_USERS=true",
                     "SLACK_ALLOWED_USERS= # fill in", "SLACK_ALLOWED_USERS=U0EXAMPLE01"):
            with self.subTest(line):
                proc = self._install(GOOD + line + "\n")
                self.assertEqual(proc.returncode, 1, proc.stdout)
                self.assertFalse(self.calls.exists(), "hermes was run")

    def test_first_run_creates_a_private_env_and_stops(self):
        proc = self._install(None)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual((self.dir / "home" / ".env").stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.calls.exists())


if __name__ == "__main__":
    unittest.main()
