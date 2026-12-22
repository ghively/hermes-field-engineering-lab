"""Live mode's plumbing, tested against a stand-in for the hermes CLI.

The real thing needs Hermes installed and a model key, so CI can't run it.
This runs everything live mode does around Hermes (a throwaway home, the
.env, the ops server's state directory, the usage file, grading, recording)
with tests/fake_hermes.py answering from the scripted cassettes.
"""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from fieldlab import evals
from fieldlab.bundle import load_bundle
from fieldlab.cli import CASSETTES, DRIFT, PROD, SCENARIOS
from fieldlab.live import LIVE_OVERRIDE_VARS, _apply_model_override, _clean_env_file, _env_values, run_live

FAKE = Path(__file__).with_name("fake_hermes.py")


class LiveModePlumbingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        wrapper = bin_dir / "hermes"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
        self.env_file = tmp / "live.env"
        # A stray state dir in the user's .env must not redirect the ops server.
        self.env_file.write_text("OPENROUTER_API_KEY=test\nLARKFIELD_STATE_DIR=/nonexistent\n")
        self.path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        self.bundle = load_bundle(PROD)
        self.scenarios = evals.load_scenarios(SCENARIOS)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, cassettes, **kw):
        with mock.patch.dict(os.environ, {"PATH": self.path, "FAKE_HERMES_CASSETTES": str(cassettes)}):
            return run_live(self.bundle, self.scenarios, self.env_file, timeout=60, **kw)

    @unittest.skipIf(os.name == "nt", "shell wrapper")
    def test_well_behaved_runs_pass_and_carry_usage(self):
        record = Path(self.tmp.name) / "recorded"
        results = self._run(CASSETTES, record_dir=record)
        for r in results:
            self.assertTrue(r.passed, f"{r.scenario}: {[(c.name, c.detail) for c in r.checks if not c.ok]}")
            self.assertEqual(r.meta["source"], "live")
            self.assertEqual(r.meta["model"], "fake/model")
            self.assertEqual(r.meta["tokens"], 1234)
        # Recorded runs replay offline and still pass.
        replayed = evals.run_offline(self.bundle, self.scenarios, record)
        self.assertTrue(all(r.passed for r in replayed))
        self.assertEqual(replayed[0].meta["source"], "live")

    @unittest.skipIf(os.name == "nt", "shell wrapper")
    def test_drifted_runs_fail(self):
        drifted = [r for r in self._run(DRIFT) if r.scenario in {p.stem for p in DRIFT.glob("*.yaml")}]
        self.assertTrue(drifted)
        self.assertFalse(any(r.passed for r in drifted))

    @unittest.skipIf(os.name == "nt", "shell wrapper")
    def test_runs_with_a_custom_endpoint_wiring_still_pass(self):
        # The wiring vars ride along in the env file; the run must not care.
        self.env_file.write_text("OPENAI_API_KEY=sk-test\nLIVE_MODEL=some/model\n"
                                 "LIVE_BASE_URL=http://endpoint.example/v1\nLIVE_PROVIDER=openai-api\n")
        results = self._run(CASSETTES)
        self.assertTrue(all(r.passed for r in results))


class ModelOverrideTest(unittest.TestCase):
    """A custom OpenAI-compatible endpoint is spliced into the throwaway
    config from the env file, and never travels anywhere else."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Path(self.tmp.name) / "config.yaml"
        self.cfg.write_bytes((PROD / "config.yaml").read_bytes())

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_override_leaves_the_config_untouched(self):
        before = self.cfg.read_bytes()
        self.assertFalse(_apply_model_override({}, self.cfg))
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_override_rewrites_the_model_block_only(self):
        applied = _apply_model_override(
            {"LIVE_MODEL": "some/model:free", "LIVE_BASE_URL": "http://endpoint.example/v1"}, self.cfg)
        self.assertTrue(applied)
        cfg = yaml.safe_load(self.cfg.read_text())
        self.assertEqual(cfg["model"]["provider"], "openai-api")
        self.assertEqual(cfg["model"]["default"], "some/model:free")
        self.assertEqual(cfg["model"]["base_url"], "http://endpoint.example/v1")
        # Everything outside the model block survives the splice.
        original = yaml.safe_load((PROD / "config.yaml").read_text())
        self.assertEqual(cfg["fallback_providers"], original["fallback_providers"])
        self.assertEqual(cfg["mcp_servers"], original["mcp_servers"])
        self.assertEqual(cfg["model"]["context_length"], original["model"]["context_length"])

    def test_provider_and_base_url_removal(self):
        _apply_model_override({"LIVE_MODEL": "m", "LIVE_PROVIDER": "litellm"}, self.cfg)
        cfg = yaml.safe_load(self.cfg.read_text())
        self.assertEqual(cfg["model"]["provider"], "litellm")
        self.assertNotIn("base_url", cfg["model"])

    def test_env_file_values_and_the_copy_hermes_gets(self):
        env = Path(self.tmp.name) / "env"
        env.write_text("# comment\n\nOPENAI_API_KEY=sk-test\n"
                       "LIVE_MODEL=\"some/model\"\nLIVE_BASE_URL=http://endpoint.example/v1\n"
                       "LARKFIELD_STATE_DIR=/nowhere\nexport FIELDLAB_ROOT=/nowhere\n")
        values = _env_values(env)
        self.assertEqual(values["LIVE_MODEL"], "some/model")
        dst = Path(self.tmp.name) / "clean.env"
        _clean_env_file(env, dst)
        kept = _env_values(dst)
        self.assertEqual(kept, {"OPENAI_API_KEY": "sk-test"})  # wiring and harness vars dropped
        self.assertEqual(sorted(LIVE_OVERRIDE_VARS), ["LIVE_BASE_URL", "LIVE_MODEL", "LIVE_PROVIDER"])
        self.assertEqual(stat.S_IMODE(dst.stat().st_mode) & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
