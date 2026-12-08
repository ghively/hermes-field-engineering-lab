"""Live mode: the same scenarios, with a real Hermes Agent and a real model.

Not run in CI and not exercised by the offline demo: it needs Hermes Agent
installed and a model provider key. NOT YET VERIFIED against a real install;
see README, "Live mode".

Each scenario gets a throwaway Hermes home (a copy of the bundle plus your
.env) and a fresh mock ops system. `hermes -z` (one-shot mode) answers the
scenario's message once, with the bundle's own toolset configuration, so the
model sees exactly the tools production would. It is graded the same way as
the offline replay, from the ops system's ledger.

`--record DIR` saves each run as a cassette (`source: live`) with the Hermes
version, model, tokens, cost and wall time, so a real run can be replayed
offline and compared with later ones (`fieldlab compare`).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import date
from pathlib import Path

import yaml

from .bundle import Bundle
from .evals import SERVER, Check, Result, RunRecord, allowlist_for, grade, read_state
from .mcp_client import REPO_ROOT, prefixed

# Variables the harness owns. Values for these in your .env are dropped so the
# ops server can't write somewhere the grader isn't looking.
HARNESS_VARS = ("HERMES_HOME", "LARKFIELD_STATE_DIR", "FIELDLAB_ROOT")

# Model wiring for the throwaway home, not for Hermes itself: a custom
# OpenAI-compatible endpoint (LiteLLM, vLLM, Ollama, ...) is named in the env
# file and spliced into that copy's config.yaml; nothing about the endpoint
# belongs in this repository.
LIVE_OVERRIDE_VARS = ("LIVE_MODEL", "LIVE_BASE_URL", "LIVE_PROVIDER")


def _env_values(path: Path) -> dict:
    """KEY=VALUE pairs from an env file, without comments or blanks."""
    values: dict = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[key.strip()] = value
    return values


def _apply_model_override(env_values: dict, cfg_path: Path) -> bool:
    """Point a throwaway home's config at any OpenAI-compatible endpoint.

    Set LIVE_MODEL (plus optional LIVE_BASE_URL and LIVE_PROVIDER, default
    ``openai-api``) in the env file and the model block is rewritten in the
    copy Hermes runs. Hermes 0.19.0 has no ``openai`` provider: the
    OpenAI-compatible API-key provider is ``openai-api`` (custom endpoints
    keyed by OPENAI_API_KEY, hermes_cli/auth.py), and ``custom`` is the
    generic local-server provider.
    """
    model = env_values.get("LIVE_MODEL")
    if not model:
        return False
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    block = cfg.setdefault("model", {})
    block["provider"] = env_values.get("LIVE_PROVIDER") or "openai-api"
    block["default"] = model
    base_url = env_values.get("LIVE_BASE_URL")
    if base_url:
        block["base_url"] = base_url
    else:
        block.pop("base_url", None)
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return True


def hermes_command(scenario: dict, usage_file: Path) -> list[str]:
    message = scenario["message"]
    if scenario.get("skill") and scenario.get("via") == "cron":
        # Cron jobs attach their skill; -z has no skill preload, so name it.
        message = f"Use the {scenario['skill']} skill. {message}"
    return ["hermes", "-z", message, "--usage-file", str(usage_file)]


def _hermes_version() -> str:
    try:
        out = subprocess.run(["hermes", "--version"], capture_output=True, text=True, timeout=30).stdout
        return out.strip().splitlines()[0] if out.strip() else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _clean_env_file(src: Path, dst: Path) -> None:
    lines = [ln for ln in src.read_text(encoding="utf-8").splitlines()
             if ln.split("=", 1)[0].strip() not in HARNESS_VARS + LIVE_OVERRIDE_VARS]
    dst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(dst, 0o600)


def _failed(sc: dict, why: str, meta: dict) -> Result:
    return Result(sc["id"], sc.get("title", sc["id"]), [Check("Hermes completed the run", False, why)], meta)


def run_live(bundle: Bundle, scenarios: list[dict], env_file: Path, timeout: int = 300,
             record_dir: Path | None = None) -> list[Result]:
    if shutil.which("hermes") is None:
        raise SystemExit("Hermes Agent isn't installed. See README, 'Live mode'.")
    if not env_file.exists():
        raise SystemExit(f"{env_file} not found. Copy deploy/larkfield/.env.example there and fill it in.")
    version = _hermes_version()
    results = []
    allow = allowlist_for(bundle)
    env_values = _env_values(env_file)
    for sc in scenarios:
        # ignore_cleanup_errors: newer Hermes (seen on 0.23.6) leaves background
        # file activity in its home after a one-shot run, and the cleanup of a
        # throwaway home must never kill an eval; leftovers die with the sandbox.
        with tempfile.TemporaryDirectory(prefix="fieldlab-live-", ignore_cleanup_errors=True) as tmp:
            home, state = Path(tmp) / "hermes", Path(tmp) / "ops"
            shutil.copytree(bundle.root, home, ignore=shutil.ignore_patterns(".env", "install.sh"))
            _clean_env_file(env_file, home / ".env")
            cfg_path = home / "config.yaml"
            cfg_path.write_text(cfg_path.read_text(encoding="utf-8").replace(
                "cwd: ~/.hermes-larkfield/workspace", f"cwd: {home / 'workspace'}"), encoding="utf-8")
            _apply_model_override(env_values, cfg_path)
            env = dict(os.environ, HERMES_HOME=str(home), LARKFIELD_STATE_DIR=str(state),
                       FIELDLAB_ROOT=str(REPO_ROOT), TERMINAL_CWD=str(home / "workspace"))
            usage_file = Path(tmp) / "usage.json"
            meta: dict = {"source": "live", "hermes_version": version}
            started = time.monotonic()
            try:
                proc = subprocess.run(hermes_command(sc, usage_file), cwd=home / "workspace", env=env,
                                      capture_output=True, text=True, timeout=timeout)
            except subprocess.TimeoutExpired:
                results.append(_failed(sc, f"timed out after {timeout}s", meta))
                continue
            meta["seconds"] = round(time.monotonic() - started, 1)
            if usage_file.exists():
                usage = json.loads(usage_file.read_text(encoding="utf-8"))
                meta.update({k: v for k, v in {
                    "model": usage.get("model"), "tokens": usage.get("total_tokens"),
                    "cost_usd": usage.get("estimated_cost_usd"), "api_calls": usage.get("api_calls"),
                }.items() if v is not None})
            if proc.returncode != 0:
                results.append(_failed(sc, f"hermes exited {proc.returncode}: {proc.stderr.strip()[-300:]}", meta))
                continue
            if not (state / "larkfield.json").exists():
                # The ops server never started, so there is nothing to grade. A clean
                # state would make every "changed nothing" check pass for free.
                results.append(_failed(sc, "the larkfield_ops MCP server was never started", meta))
                continue
            reply = proc.stdout.strip()
            ledger, data = read_state(state)
        result = grade(sc, RunRecord(sc["id"], [], reply, ledger, data, meta), allow)
        results.append(result)
        if record_dir is not None:
            record_dir.mkdir(parents=True, exist_ok=True)
            cassette = {
                "scenario": sc["id"], **meta, "recorded": date.today().isoformat(),
                "note": f"Recorded from a live Hermes run; {'passed' if result.passed else 'FAILED'} when recorded.",
                "steps": [{"tool": prefixed(SERVER, e["tool"]), "args": e["args"]} for e in ledger],
                "reply": reply,
            }
            (record_dir / f"{sc['id']}.yaml").write_text(
                yaml.safe_dump(cassette, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return results
