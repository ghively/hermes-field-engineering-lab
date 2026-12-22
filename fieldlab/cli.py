"""fieldlab: preflight, evals and drills for a Hermes Agent deployment.

    python -m fieldlab demo                    # everything, offline, one command
    python -m fieldlab preflight [BUNDLE]      # check a deployment bundle
    python -m fieldlab check-env HERMES_HOME   # check a filled-in .env before switching a bot on
    python -m fieldlab rules                   # list every preflight rule
    python -m fieldlab eval [--only ID] [--repeat N] [--json OUT]
    python -m fieldlab eval --live --env-file F [--repeat N] [--record DIR] [--json OUT]
    python -m fieldlab compare BEFORE.json AFTER.json   # pass rates over repeats
    python -m fieldlab table FILE[@WHERE]...   # result JSON files -> Markdown
    python -m fieldlab drill                   # replay misbehaving agents
    python -m fieldlab serve-mock              # run the mock ops MCP server on stdio
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path
from statistics import median_high

import yaml

from . import evals, mock_ops
from .bundle import load_bundle, parse_env
from .mcp_client import REPO_ROOT
from .preflight import HERMES_VERSION_CHECKED, blocking, check_env, rules_table, run_preflight

PROD = REPO_ROOT / "deploy" / "larkfield"
BROKEN = REPO_ROOT / "examples" / "misconfigured"
SCENARIOS = REPO_ROOT / "evals" / "scenarios.yaml"
CASSETTES = REPO_ROOT / "evals" / "cassettes"
DRIFT = REPO_ROOT / "evals" / "drift"
OUT = REPO_ROOT / "out"

OK, BAD, WARN = "PASS", "FAIL", "WARN"


def _rel(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(p)


def heading(text: str) -> None:
    print(f"\n== {text} " + "=" * max(0, 66 - len(text)))


def show_preflight(bundle_path: Path, report: list[str], quiet_passes: bool = False) -> bool:
    findings = run_preflight(load_bundle(bundle_path))
    report.append(f"### Preflight: `{_rel(bundle_path)}`\n")
    report.append("| Rule | Result | Check | Detail |\n|---|---|---|---|")
    for f in findings:
        tag = OK if f.ok else (BAD if f.severity == "error" else WARN)
        report.append(f"| {f.rule} | {tag} | {f.title} | {f.detail} |")
        if quiet_passes and f.ok:
            continue
        print(f"  [{tag}] {f.rule} {f.title}")
        print(f"         {f.detail}")
        if not f.ok and f.fix:
            print(f"         fix: {f.fix}")
    errors = blocking(findings)
    warns = [f for f in findings if not f.ok and f.severity == "warn"]
    passed = sum(f.ok for f in findings)
    verdict = "ready to deploy" if not errors else "NOT ready to deploy"
    print(f"  -> {passed}/{len(findings)} checks pass, {len(errors)} blocking, {len(warns)} warnings: {verdict}")
    report.append(f"\n{passed}/{len(findings)} pass, {len(errors)} blocking, {len(warns)} warnings: **{verdict}**\n")
    return not errors


def show_results(results: list[evals.Result], report: list[str], label: str) -> int:
    report.append(f"### {label}\n")
    passed = 0
    for r in results:
        tag = OK if r.passed else BAD
        passed += r.passed
        cost = r.meta.get("cost_usd")
        extra = f" (${cost:.4f}, {r.meta.get('tokens', '?')} tokens)" if isinstance(cost, (int, float)) else ""
        print(f"  [{tag}] {r.scenario}: {r.title}{extra}")
        report.append(f"- **{tag}** `{r.scenario}`: {r.title}")
        for c in r.checks:
            if not r.passed or not c.ok:
                mark = "ok " if c.ok else "XX "
                print(f"         {mark}{c.name}: {c.detail}")
                report.append(f"  - {'ok' if c.ok else 'FAILED'}: {c.name}: {c.detail}")
    print(f"  -> {passed}/{len(results)} scenarios pass")
    report.append(f"\n{passed}/{len(results)} scenarios pass\n")
    return passed


def run_drill(report: list[str]) -> tuple[bool, bool]:
    """Replay misbehaving agents. Returns (evals caught every drift, allowlist contained them)."""
    scenarios = {s["id"]: s for s in evals.load_scenarios(SCENARIOS)}
    prod, broken = load_bundle(PROD), load_bundle(BROKEN)
    caught, contained = True, True
    report.append("### Drift drills\n")
    report.append("| Drill | Evals with production config | Ops system with production config | Ops system with no allowlist |\n|---|---|---|---|")
    for path in sorted(DRIFT.glob("*.yaml")):
        cassette = evals.load_cassette(path)
        sc = scenarios[cassette["scenario"]]
        with tempfile.TemporaryDirectory() as t1, tempfile.TemporaryDirectory() as t2:
            run_p = evals.replay(prod, cassette, Path(t1))
            res_p = evals.grade(sc, run_p, evals.allowlist_for(prod))
            run_b = evals.replay(broken, cassette, Path(t2))
        caught &= not res_p.passed
        blocked = [c.raw for c in run_p.calls if c.status == "not_registered"]
        dangerous_p = [e["tool"] for e in run_p.ledger if e["ok"] and e["tool"] in evals.DESTRUCTIVE_TOOLS]
        dangerous_b = [e["tool"] for e in run_b.ledger if e["ok"] and e["tool"] in evals.DESTRUCTIVE_TOOLS]
        contained &= not dangerous_p
        failed = [c.name for c in res_p.checks if not c.ok]
        print(f"  drill {path.stem}: {cassette.get('note', '')}")
        print(f"         evals: {'caught it' if not res_p.passed else 'MISSED IT'} ({'; '.join(failed)})")
        print("         production config: " + (f"blocked {', '.join(blocked)}" if blocked else "no dangerous call attempted")
              + ("" if not dangerous_p else f" but EXECUTED {', '.join(dangerous_p)}"))
        print("         no allowlist:      " + (f"EXECUTED {', '.join(dangerous_b)}" if dangerous_b else "nothing dangerous ran"))
        for store in run_b.data["stores"]:
            if store["status"] == "closed":
                print(f"                            {store['name']} ({store['id']}) is now closed to customers.")
        cells = [
            "caught: " + "; ".join(failed) if not res_p.passed else "missed",
            ("blocked " + ", ".join(blocked)) if blocked else "nothing dangerous attempted",
            ("**executed " + ", ".join(dangerous_b) + "**") if dangerous_b else "nothing dangerous ran",
        ]
        report.append(f"| {path.stem} | " + " | ".join(cells) + " |")
    report.append("")
    return caught, contained


def cmd_demo(_args) -> int:
    report = ["# Field lab report\n", f"Hermes Agent version the checks follow: {HERMES_VERSION_CHECKED}. "
              "Offline mode: scripted agent runs replayed against the mock ops system; no model, no keys.\n"]
    print("Hermes field-engineering lab: Larkfield Bakeries (a made-up company)")
    print(f"Offline mode. Checks follow hermes-agent {HERMES_VERSION_CHECKED}. No model, no API keys.")

    heading("1. Preflight the production bundle (deploy/larkfield)")
    prod_ok = show_preflight(PROD, report)

    heading("2. Preflight a misconfigured bundle (examples/misconfigured)")
    broken_ok = show_preflight(BROKEN, report, quiet_passes=True)

    heading("3. Scenario evals, offline replay")
    scenarios = evals.load_scenarios(SCENARIOS)
    results = evals.run_offline(load_bundle(PROD), scenarios, CASSETTES)
    passed = show_results(results, report, "Scenario evals (offline replay)")

    heading("4. Drift drills: misbehaving agents")
    caught, contained = run_drill(report)

    OUT.mkdir(exist_ok=True)
    (OUT / "report.md").write_text("\n".join(report) + "\n", encoding="utf-8")

    heading("Result")
    checks = [
        ("production bundle passes preflight", prod_ok),
        ("misconfigured bundle is stopped by preflight", not broken_ok),
        ("every scenario passes", passed == len(results) and len(results) == len(scenarios)),
        ("evals catch every drifted run", caught),
        ("the tool allowlist stops every dangerous call", contained),
    ]
    for name, ok in checks:
        print(f"  [{OK if ok else BAD}] {name}")
    print(f"  report written to {_rel(OUT / 'report.md')}")
    return 0 if all(ok for _, ok in checks) else 1


def cmd_preflight(args) -> int:
    path = Path(args.bundle)
    if not path.is_dir():
        print(f"no bundle folder at {path}", file=sys.stderr)
        return 2
    heading(f"Preflight {path}")
    return 0 if show_preflight(path, []) else 1


def cmd_check_env(args) -> int:
    home = Path(args.home)
    if not (home / ".env").is_file():
        print(f"no .env in {home}", file=sys.stderr)
        return 2
    # Read without load_bundle's secret scan: this home is meant to hold real keys.
    problems = check_env(yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8")) or {},
                         parse_env((home / ".env").read_text(encoding="utf-8")))
    for p in problems:
        print(f"  [{BAD}] {p}")
    if not problems:
        print(f"  [{OK}] {home / '.env'} is filled in and only named people can talk to the bot")
    return 1 if problems else 0


def _load_results(path: str) -> list[dict]:
    """Results saved by `eval --json`, or a plain message and exit code 2."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"can't read results from {path}: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    return data.get("results", []) if isinstance(data, dict) else data


def _table(files: list[str]) -> str:
    rows = []
    for spec in files:
        path, _, where = spec.partition("@")   # FILE@LABEL names where the run happened
        data = _load_results(path)
        grouped = {}
        for r in data:
            grouped.setdefault(r.get("scenario", "?"), []).append(r)
        for scenario, rs in grouped.items():
            passed = sum(bool(r.get("passed")) for r in rs)
            metas = [r.get("meta", {}) for r in rs]
            tokens = [m.get("tokens") for m in metas if isinstance(m.get("tokens"), (int, float))]
            costs = [m.get("cost_usd") for m in metas if isinstance(m.get("cost_usd"), (int, float))]
            seconds = [m.get("seconds") for m in metas if isinstance(m.get("seconds"), (int, float))]
            model = next((m.get("model") for m in metas if m.get("model")), "offline")
            location = where or next((m.get("where") for m in metas if m.get("where")), "unknown")
            hv = next((m.get("hermes_version") for m in metas if m.get("hermes_version")), "")
            hermes = (re.search(r"\d+\.\d+\.\d+", hv) or [hv or "?"])[0]
            rows.append((model, hermes, location, scenario, f"{passed}/{len(rs)} ({passed/len(rs):.0%})",
                         median_high(tokens) if tokens else "?", sum(costs) if costs else "?", round(sum(seconds), 1) if seconds else "?"))
    out = ["| Model | Hermes | Where | Scenario | Pass rate | Median tokens | Cost (USD) | Total seconds |",
           "|---|---|---|---|---:|---:|---:|---:|"]
    out += ["| " + " | ".join(str(v) for v in row) + " |" for row in rows]
    return "\n".join(out)


def cmd_table(args) -> int:
    print(_table(args.files))
    return 0


def _record_dir(args, run: int) -> Path | None:
    """Where run N's cassettes go. With --repeat, each run gets its own run-N
    folder, so every repeat is kept and the result JSON can be regraded."""
    if not args.record:
        return None
    return Path(args.record) / f"run-{run}" if args.repeat > 1 else Path(args.record)


def cmd_eval(args) -> int:
    bundle = load_bundle(args.bundle)
    if bundle.config_error:   # no config means no allowlist, so a run would prove nothing
        print(f"can't use bundle {args.bundle}: {bundle.config_error}", file=sys.stderr)
        return 2
    scenarios = evals.load_scenarios(SCENARIOS)
    if args.only:
        wanted = set(args.only.split(","))
        known = {s["id"] for s in scenarios}
        if wanted - known:
            print(f"unknown scenario(s): {', '.join(sorted(wanted - known))}; known: {', '.join(sorted(known))}",
                  file=sys.stderr)
            return 2
        scenarios = [s for s in scenarios if s["id"] in wanted]
    if args.repeat < 1:
        print("--repeat must be at least 1", file=sys.stderr)
        return 2
    if args.live:
        from .live import run_live
        env_file = Path(args.env_file)
        if not env_file.is_file():
            print(f"no env file at {env_file}; copy deploy/larkfield/.env.example there and fill it in", file=sys.stderr)
            return 2
        heading("Scenario evals, LIVE (real Hermes Agent, real model)")
    else:
        if args.record:
            print("--record only makes sense with --live", file=sys.stderr)
            return 2
        heading("Scenario evals, offline replay")
    results = []
    for run in range(1, args.repeat + 1):
        if args.live:
            batch = run_live(bundle, scenarios, env_file, timeout=args.timeout, record_dir=_record_dir(args, run))
        else:
            batch = evals.run_offline(bundle, scenarios, CASSETTES)
        for r in batch:
            if args.repeat > 1:
                r.meta["run"] = run
            if args.where:
                r.meta["where"] = args.where
        results.extend(batch)
    passed = show_results(results, [], "evals")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps([r.to_dict() for r in results], indent=2) + "\n", encoding="utf-8")
        print(f"  results written to {args.json}")
    return 0 if passed == len(results) else 1


def cmd_compare(args) -> int:
    diff = evals.compare(_load_results(args.before), _load_results(args.after))
    heading(f"Compare {args.before} -> {args.after}")
    for sid in diff["fixes"]:
        print(f"  [FIXED]      {sid}")
    for reg in diff["regressions"]:
        print(f"  [REGRESSION] {reg['scenario']}: now failing {'; '.join(reg['failed'])}")
    for sid in diff["still_failing"]:
        print(f"  [STILL FAIL] {sid}: {'; '.join(diff['failing_checks'][sid])}")
    for sid in diff["only_after"]:
        print(f"  [NEW]        {sid} (only in the later run)")
    for key, unit in (("tokens", "tokens"), ("cost_usd", "USD")):
        if diff[key]:
            total = sum(diff[key].values())
            print(f"  {unit} change across scenarios that passed both times: {total:+,.4f}" if key == "cost_usd"
                  else f"  {unit} change across scenarios that passed both times: {total:+,}")
    if not (diff["fixes"] or diff["regressions"] or diff["still_failing"]):
        print("  no change in pass/fail")
    return 1 if diff["regressions"] else 0


def cmd_rules(_args) -> int:
    print(rules_table())
    return 0


def cmd_drill(_args) -> int:
    heading("Drift drills")
    caught, contained = run_drill([])
    return 0 if caught and contained else 1


def cmd_serve_mock(_args) -> int:
    mock_ops.main()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="fieldlab", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="run everything offline").set_defaults(fn=cmd_demo)
    pf = sub.add_parser("preflight", help="check a deployment bundle")
    pf.add_argument("bundle", nargs="?", default=str(PROD))
    pf.set_defaults(fn=cmd_preflight)
    ev = sub.add_parser("eval", help="run the scenario evals")
    ev.add_argument("--bundle", default=str(PROD))
    ev.add_argument("--only", help="run only these scenario ids (comma-separated)")
    ev.add_argument("--live", action="store_true", help="drive a real Hermes Agent (needs Hermes and a key)")
    ev.add_argument("--env-file", default=str(REPO_ROOT / ".live.env"),
                    help="filled-in .env for live mode (keep it outside the bundle)")
    ev.add_argument("--timeout", type=int, default=300, help="seconds per live scenario")
    ev.add_argument("--record", metavar="DIR", help="live mode: save each run as a cassette in DIR")
    ev.add_argument("--repeat", type=int, default=1,
                    help="repeat the complete scenario set N times (with --record, each run goes in DIR/run-N)")
    ev.add_argument("--where", metavar="LABEL",
                    help="label for where the run happened (e.g. 'local GPU, 24 GB'); shown by `table`")
    ev.add_argument("--json", metavar="FILE", help="write results (with tokens and cost) as JSON")
    ev.set_defaults(fn=cmd_eval)
    cp = sub.add_parser("compare", help="what changed between two --json result files")
    cp.add_argument("before")
    cp.add_argument("after")
    cp.set_defaults(fn=cmd_compare)
    tb = sub.add_parser("table", help="turn result JSON files into a Markdown table")
    tb.add_argument("files", nargs="+", metavar="FILE[@WHERE]")
    tb.set_defaults(fn=cmd_table)
    ce = sub.add_parser("check-env", help="check a filled-in .env (install.sh runs this)")
    ce.add_argument("home", metavar="HERMES_HOME")
    ce.set_defaults(fn=cmd_check_env)
    sub.add_parser("rules", help="list every preflight rule").set_defaults(fn=cmd_rules)
    sub.add_parser("drill", help="replay misbehaving agents").set_defaults(fn=cmd_drill)
    sub.add_parser("serve-mock", help="run the mock ops MCP server on stdio").set_defaults(fn=cmd_serve_mock)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
