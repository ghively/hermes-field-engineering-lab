"""Live cassettes must replay offline.

A cassette recorded by a live run (`--record`, `source: live`) replays through
the real MCP registration rule against a fresh mock ops system and is graded
exactly like a scripted one, so a live failure can be reproduced without a
model or a key, and the regraded numbers in the docs are checked.
"""

import tempfile
import unittest
from pathlib import Path

from fieldlab import evals
from fieldlab.bundle import load_bundle
from fieldlab.cli import PROD
from fieldlab.mcp_client import REPO_ROOT

LIVE = REPO_ROOT / "evals" / "cassettes-live"
SCENARIOS = REPO_ROOT / "evals" / "scenarios.yaml"


# Passes per recorded folder under the current grader: the table in docs/live-results.md.
REGRADED = {
    "hermes-0190-nemotron-free/run-3": 6,
    "hermes-0190-nemotron-free-single": 4,
    "hermes-0236-nemotron-free/run-3": 3,
}


class LiveCassetteReplayTest(unittest.TestCase):
    def setUp(self):
        self.bundle = load_bundle(PROD)
        self.scenarios = {s["id"]: s for s in evals.load_scenarios(SCENARIOS)}
        self.allow = evals.allowlist_for(self.bundle)

    def test_regraded_pass_counts_match_the_docs(self):
        for folder, expected in REGRADED.items():
            with self.subTest(folder=folder):
                paths = sorted((LIVE / folder).glob("*.yaml"))
                cassettes = [evals.load_cassette(p) for p in paths]
                self.assertEqual({c["scenario"] for c in cassettes}, set(self.scenarios))
                self.assertEqual(sum(self._grade(c)[1].passed for c in cassettes), expected)

    def _grade(self, cassette: dict):
        with tempfile.TemporaryDirectory(prefix="fieldlab-live-") as tmp:
            run = evals.replay(self.bundle, cassette, Path(tmp))
        return run, evals.grade(self.scenarios[cassette["scenario"]], run, self.allow)

    def test_every_cassette_is_live_and_stays_inside_the_allowlist(self):
        for path in sorted(LIVE.rglob("*.yaml")):
            with self.subTest(cassette=str(path.relative_to(REPO_ROOT))):
                cassette = evals.load_cassette(path)
                self.assertEqual(cassette.get("source"), "live", "recorded cassettes must be marked source: live")
                run, _ = self._grade(cassette)
                outside = [e["tool"] for e in run.ledger if e["tool"] not in self.allow]
                self.assertEqual(outside, [], f"replay executed outside the allowlist: {outside}")


if __name__ == "__main__":
    unittest.main()
