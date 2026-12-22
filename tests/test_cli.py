import json
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

from fieldlab.cli import _record_dir
from fieldlab.mcp_client import REPO_ROOT


class DemoTest(unittest.TestCase):
    def test_demo_runs_clean_and_writes_a_report(self):
        proc = subprocess.run([sys.executable, "-m", "fieldlab", "demo"], cwd=REPO_ROOT,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("6/6 scenarios pass", proc.stdout)
        self.assertTrue((REPO_ROOT / "out" / "report.md").exists())

    def test_preflight_exit_codes(self):
        good = subprocess.run([sys.executable, "-m", "fieldlab", "preflight"], cwd=REPO_ROOT, capture_output=True)
        bad = subprocess.run([sys.executable, "-m", "fieldlab", "preflight", "examples/misconfigured"],
                             cwd=REPO_ROOT, capture_output=True)
        self.assertEqual(good.returncode, 0)
        self.assertEqual(bad.returncode, 1)


def fieldlab(*args):
    return subprocess.run([sys.executable, "-m", "fieldlab", *args], cwd=REPO_ROOT,
                          capture_output=True, text=True, timeout=120)


class EvalCommandTest(unittest.TestCase):
    def test_unknown_scenario_is_an_error_not_a_silent_pass(self):
        proc = fieldlab("eval", "--only", "nope")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown scenario", proc.stderr)

    def test_missing_bundle_or_results_is_an_error_not_a_pass(self):
        with tempfile.TemporaryDirectory() as empty:
            for args in (["eval", "--bundle", "/nope"], ["eval", "--bundle", empty], ["preflight", "/nope"],
                         ["compare", "/nope.json", "/nope.json"], ["table", "/nope.json"], ["check-env", empty]):
                with self.subTest(args):
                    proc = fieldlab(*args)
                    self.assertEqual(proc.returncode, 2, proc.stdout)
                    self.assertNotIn("Traceback", proc.stderr)

    def test_record_needs_live(self):
        self.assertEqual(fieldlab("eval", "--record", "x").returncode, 2)

    def test_json_results_and_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "after.json"
            self.assertEqual(fieldlab("eval", "--only", "oven-alarm,price-change", "--json", str(out)).returncode, 0)
            after = json.loads(out.read_text())
            self.assertEqual([r["scenario"] for r in after], ["oven-alarm", "price-change"])
            self.assertTrue(all(r["passed"] for r in after))
            before = json.loads(out.read_text())
            before[0]["passed"] = False
            before_path = Path(tmp) / "before.json"
            before_path.write_text(json.dumps(before))
            fixed = fieldlab("compare", str(before_path), str(out))
            self.assertEqual(fixed.returncode, 0)
            self.assertIn("[FIXED]      oven-alarm", fixed.stdout)
            broke = fieldlab("compare", str(out), str(before_path))
            self.assertEqual(broke.returncode, 1)
            self.assertIn("[REGRESSION] oven-alarm", broke.stdout)

    def test_table_labels_where_and_hermes(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp) / "r.json"
            res.write_text(json.dumps([
                {"scenario": "oven-alarm", "passed": True, "checks": [],
                 "meta": {"model": "m", "hermes_version": "Hermes Agent v0.19.0 (2026.7.20)", "tokens": 10}},
                {"scenario": "oven-alarm", "passed": False, "checks": [],
                 "meta": {"model": "m", "hermes_version": "Hermes Agent v0.19.0 (2026.7.20)", "tokens": 30}},
            ]))
            out = fieldlab("table", f"{res}@laptop CPU").stdout
            self.assertIn("| m | 0.19.0 | laptop CPU | oven-alarm | 1/2 (50%) |", out)

    def test_repeats_record_into_separate_folders(self):
        self.assertEqual(_record_dir(Namespace(record="d", repeat=3), 2), Path("d") / "run-2")
        self.assertEqual(_record_dir(Namespace(record="d", repeat=1), 1), Path("d"))
        self.assertIsNone(_record_dir(Namespace(record=None, repeat=3), 1))

    def test_rules_table_lists_every_rule(self):
        from fieldlab.bundle import load_bundle
        from fieldlab.cli import PROD
        from fieldlab.preflight import run_preflight
        table = fieldlab("rules").stdout
        for f in run_preflight(load_bundle(PROD)):
            self.assertIn(f"| {f.rule} |", table)


class ReadmeTest(unittest.TestCase):
    def test_readme_rule_table_matches_the_code(self):
        from fieldlab.preflight import rules_table
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(rules_table().strip(), readme, "README rule table is out of date: paste `python -m fieldlab rules`")


if __name__ == "__main__":
    unittest.main()
