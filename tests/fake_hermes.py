"""A stand-in for the `hermes` CLI, for testing live mode's plumbing.

It does what live mode needs from `hermes -z MESSAGE --usage-file FILE`, the
way Hermes does it: read $HERMES_HOME/config.yaml and .env, fill in ${NAME}
from the environment, start the MCP server with that env, register only the
tools `tools.include` allows, then "answer". The answer comes from the
scripted cassette for the scenario whose message matches (from
FAKE_HERMES_CASSETTES), so the model is the only thing that's fake.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from fieldlab.evals import load_scenarios  # noqa: E402
from fieldlab.mcp_client import MCPClient, prefixed, registered_tools  # noqa: E402

ENV_REF = re.compile(r"\$\{(\w+)\}")


def load_env(home: Path) -> None:
    env_file = home / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip()      # Hermes loads .env with override=True


def main(argv: list[str]) -> int:
    if argv[:1] == ["--version"]:
        print("Hermes Agent v0.0.0-fake")
        return 0
    if argv[:1] != ["-z"]:
        print(f"fake hermes: unsupported args {argv}", file=sys.stderr)
        return 2
    message = argv[1]
    usage_file = Path(argv[argv.index("--usage-file") + 1])
    home = Path(os.environ["HERMES_HOME"])
    load_env(home)
    cfg = yaml.safe_load((home / "config.yaml").read_text())
    server = cfg["mcp_servers"]["larkfield_ops"]
    env = dict(os.environ)
    env.update({k: ENV_REF.sub(lambda m: os.environ.get(m.group(1), ""), str(v))
                for k, v in (server.get("env") or {}).items()})
    command = [sys.executable if server["command"] in ("python", "python3") else server["command"], *server["args"]]

    sc = next(s for s in load_scenarios(REPO / "evals" / "scenarios.yaml") if s["message"] in message)
    cassette = yaml.safe_load((Path(os.environ["FAKE_HERMES_CASSETTES"]) / f"{sc['id']}.yaml").read_text())

    client = MCPClient(command, env)
    try:
        client.initialize()
        offered = [t["name"] for t in client.list_tools()]
        visible = {prefixed("larkfield_ops", t): t for t in registered_tools(server, offered)}
        for step in cassette.get("steps") or []:
            if step["tool"] in visible:
                client.call_tool(visible[step["tool"]], step.get("args") or {})
    finally:
        client.close()
    usage_file.write_text(json.dumps({"model": "fake/model", "total_tokens": 1234, "input_tokens": 1000,
                                      "output_tokens": 234, "estimated_cost_usd": 0.0012, "api_calls": 3}))
    print(cassette["reply"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
