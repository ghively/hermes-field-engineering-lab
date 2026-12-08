"""A minimal MCP stdio client, plus the tool filtering Hermes applies on registration."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class MCPClient:
    """Spawn an MCP server over stdio and talk JSON-RPC to it, one line per message."""

    def __init__(self, command: list[str], env: dict[str, str]):
        self.proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            cwd=REPO_ROOT,
        )
        self._next = 0

    def request(self, method: str, params: dict | None = None) -> dict:
        self._next += 1
        msg = {"jsonrpc": "2.0", "id": self._next, "method": method, "params": params or {}}
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError(f"MCP server exited: {self.proc.stderr.read()}")
        reply = json.loads(line)
        if "error" in reply:
            raise RuntimeError(reply["error"]["message"])
        return reply["result"]

    def notify(self, method: str) -> None:
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.proc.stdin.flush()

    def initialize(self) -> dict:
        info = self.request("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "fieldlab", "version": "0.1.0"},
        })
        self.notify("notifications/initialized")
        return info

    def list_tools(self) -> list[dict]:
        return self.request("tools/list")["tools"]

    def call_tool(self, name: str, arguments: dict) -> dict:
        return self.request("tools/call", {"name": name, "arguments": arguments})

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        for stream in (self.proc.stdout, self.proc.stderr):
            if stream:
                stream.close()


def mock_ops_client(state_dir: Path) -> MCPClient:
    """Start the bundled Larkfield ops server with a private state directory."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(REPO_ROOT),
        "LARKFIELD_STATE_DIR": str(state_dir),
    }
    if "SYSTEMROOT" in os.environ:  # Windows needs it to start Python
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    client = MCPClient([sys.executable, "-m", "fieldlab.mock_ops"], env)
    client.initialize()
    return client


def prefixed(server: str, tool: str) -> str:
    """Hermes names MCP tools mcp__<server>__<tool> (tools/mcp_tool.py)."""
    clean = lambda s: "".join(c if c.isalnum() or c == "_" else "_" for c in s)
    return f"mcp__{clean(server)}__{clean(tool)}"


def registered_tools(server_cfg: dict, offered: list[str]) -> list[str]:
    """Which offered tools Hermes would register, following its include/exclude rule.

    Mirrors tools/mcp_tool.py `_register_server_tools` in 0.19.0: include is a
    whitelist and wins over exclude; with neither set, everything registers.
    """
    tools = (server_cfg or {}).get("tools") or {}
    include = set(tools.get("include") or [])
    exclude = set(tools.get("exclude") or [])
    if include:
        return [t for t in offered if t in include]
    if exclude:
        return [t for t in offered if t not in exclude]
    return list(offered)
