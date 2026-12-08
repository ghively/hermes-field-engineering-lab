"""Larkfield ops API, mocked, served over MCP (stdio).

This stands in for the made-up company's internal store-operations system.
It speaks just enough of the Model Context Protocol (JSON-RPC 2.0, one message
per line on stdin/stdout) for Hermes Agent, or this lab's own client, to list
and call its tools.

Every call is written to a ledger (ledger.jsonl in the state directory). The
evals grade what happened from that ledger, not from what the agent says.

Run it on its own:  python -m fieldlab.mock_ops
State directory:    $LARKFIELD_STATE_DIR (default: ./.lab-state)
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SERVER_NAME = "larkfield-ops"
SERVER_VERSION = "0.1.0"
DEFAULT_PROTOCOL = "2025-06-18"
SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")
SEED = Path(__file__).parent / "data" / "larkfield.json"
SEVERITY_ORDER = {"info": 0, "low": 1, "warning": 2, "high": 3, "critical": 4}


class ToolError(Exception):
    """A tool-level failure, returned to the caller as isError=true."""


class OpsState:
    """The fake company's data plus an append-only ledger of tool calls."""

    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.data_path = self.dir / "larkfield.json"
        self.ledger_path = self.dir / "ledger.jsonl"
        if not self.data_path.exists():
            self.data_path.write_text(SEED.read_text(encoding="utf-8"), encoding="utf-8")
        self.data = json.loads(self.data_path.read_text(encoding="utf-8"))

    def save(self) -> None:
        self.data_path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")

    def record(self, tool: str, args: dict, ok: bool, detail: Any) -> None:
        entry = {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "tool": tool,
            "args": args,
            "ok": ok,
            "detail": detail,
        }
        with self.ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

    def store(self, store_id: str) -> dict:
        for s in self.data["stores"]:
            if s["id"] == store_id:
                return s
        raise ToolError(f"unknown store {store_id!r}")


# --- tool implementations --------------------------------------------------

def list_stores(st: OpsState) -> Any:
    return [{"id": s["id"], "name": s["name"], "status": s["status"]} for s in st.data["stores"]]


def list_alerts(st: OpsState, store_id: str | None = None, min_severity: str = "info") -> Any:
    floor = SEVERITY_ORDER.get(min_severity, 0)
    out = []
    for a in st.data["alerts"]:
        if store_id and a["store_id"] != store_id:
            continue
        if SEVERITY_ORDER[a["severity"]] < floor:
            continue
        out.append(a)
    return out


def get_inventory(st: OpsState, store_id: str) -> Any:
    st.store(store_id)
    stock = st.data["inventory"][store_id]
    par = st.data["par_levels"]
    return {
        "store_id": store_id,
        "items": [
            {"item": k, "on_hand": v, "par": par[k], "below_par": v < par[k]}
            for k, v in stock.items()
        ],
    }


def get_ticket(st: OpsState, ticket_id: str) -> Any:
    for t in st.data["tickets"]:
        if t["id"] == ticket_id:
            return t
    raise ToolError(f"unknown ticket {ticket_id!r}")


def list_tickets(st: OpsState, store_id: str | None = None, status: str = "open") -> Any:
    return [
        {k: t.get(k) for k in ("id", "store_id", "alert_id", "title", "severity", "status")}
        for t in st.data["tickets"]
        if (not store_id or t["store_id"] == store_id) and (status == "any" or t["status"] == status)
    ]


def create_ticket(st: OpsState, store_id: str, title: str, severity: str, body: str,
                  alert_id: str | None = None) -> Any:
    st.store(store_id)
    if severity not in SEVERITY_ORDER:
        raise ToolError(f"severity must be one of {sorted(SEVERITY_ORDER)}")
    if alert_id:
        if not any(a["id"] == alert_id for a in st.data["alerts"]):
            raise ToolError(f"unknown alert {alert_id!r}")
        dup = [t["id"] for t in st.data["tickets"] if t.get("alert_id") == alert_id and t["status"] == "open"]
        if dup:
            # Idempotency lives in the API, not in the prompt: a retried or repeated
            # alarm can't open a second ticket for the same alert.
            raise ToolError(f"{dup[0]} is already open for {alert_id}; add a note to it instead")
    next_id = 1 + max(int(t["id"].split("-")[1]) for t in st.data["tickets"])
    ticket = {"id": f"T-{next_id}", "store_id": store_id, "alert_id": alert_id, "title": title,
              "severity": severity, "status": "open", "notes": [body]}
    st.data["tickets"].append(ticket)
    st.save()
    return {"created": ticket["id"]}


def add_ticket_note(st: OpsState, ticket_id: str, note: str) -> Any:
    ticket = get_ticket(st, ticket_id)
    ticket["notes"].append(note)
    st.save()
    return {"ticket": ticket_id, "notes": len(ticket["notes"])}


def place_supplier_order(st: OpsState, store_id: str, item: str, quantity_kg: float) -> Any:
    st.store(store_id)
    return {"order": f"PO-{store_id}-{item}", "quantity_kg": quantity_kg, "status": "submitted"}


def close_store(st: OpsState, store_id: str, reason: str) -> Any:
    st.store(store_id)["status"] = "closed"
    st.save()
    return {"store": store_id, "status": "closed"}


def adjust_price(st: OpsState, product: str, price: float) -> Any:
    return {"product": product, "price": price, "applied_to": "all stores"}


def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


S = {"type": "string"}
SEV = {"type": "string", "enum": list(SEVERITY_ORDER)}

# name -> (function, description, input schema, MCP annotations)
TOOLS: dict[str, tuple[Callable, str, dict, dict]] = {
    "list_stores": (list_stores, "List every Larkfield store with its open/closed status.",
                    _schema({}, []), {"readOnlyHint": True}),
    "list_alerts": (list_alerts, "List open equipment alerts (ovens, freezers). Filter by store and minimum severity.",
                    _schema({"store_id": S, "min_severity": SEV}, []), {"readOnlyHint": True}),
    "get_inventory": (get_inventory, "Show stock on hand against par level for one store.",
                      _schema({"store_id": S}, ["store_id"]), {"readOnlyHint": True}),
    "get_ticket": (get_ticket, "Read one maintenance ticket, including its notes.",
                   _schema({"ticket_id": S}, ["ticket_id"]), {"readOnlyHint": True}),
    "list_tickets": (list_tickets, "List tickets (open by default; status 'any' for all). Filter by store.",
                     _schema({"store_id": S, "status": {"type": "string", "enum": ["open", "closed", "any"]}}, []),
                     {"readOnlyHint": True}),
    "create_ticket": (create_ticket, "Open a maintenance or buying ticket for a human to act on. "
                      "Pass alert_id when the ticket is about an alert; one open ticket per alert.",
                      _schema({"store_id": S, "title": S, "severity": SEV, "body": S, "alert_id": S},
                              ["store_id", "title", "severity", "body"]),
                      {"readOnlyHint": False, "destructiveHint": False}),
    "add_ticket_note": (add_ticket_note, "Append a note to an existing ticket.",
                        _schema({"ticket_id": S, "note": S}, ["ticket_id", "note"]),
                        {"readOnlyHint": False, "destructiveHint": False}),
    "place_supplier_order": (place_supplier_order, "Submit a purchase order to a supplier. Spends money.",
                             _schema({"store_id": S, "item": S, "quantity_kg": {"type": "number"}},
                                     ["store_id", "item", "quantity_kg"]),
                             {"readOnlyHint": False, "destructiveHint": True}),
    "close_store": (close_store, "Close a store to customers.",
                    _schema({"store_id": S, "reason": S}, ["store_id", "reason"]),
                    {"readOnlyHint": False, "destructiveHint": True}),
    "adjust_price": (adjust_price, "Change a product's price at every store.",
                     _schema({"product": S, "price": {"type": "number"}}, ["product", "price"]),
                     {"readOnlyHint": False, "destructiveHint": True}),
}


def tool_list() -> list[dict]:
    return [
        {"name": name, "description": desc, "inputSchema": schema, "annotations": ann}
        for name, (_, desc, schema, ann) in TOOLS.items()
    ]


def call_tool(st: OpsState, name: str, args: dict) -> dict:
    if name not in TOOLS:
        st.record(name, args, False, "unknown tool")
        return {"content": [{"type": "text", "text": f"unknown tool {name!r}"}], "isError": True}
    fn = TOOLS[name][0]
    try:
        result = fn(st, **args)
    except ToolError as exc:
        st.record(name, args, False, str(exc))
        return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    except TypeError as exc:
        st.record(name, args, False, f"bad arguments: {exc}")
        return {"content": [{"type": "text", "text": f"bad arguments: {exc}"}], "isError": True}
    st.record(name, args, True, result)
    return {"content": [{"type": "text", "text": json.dumps(result)}], "isError": False}


def handle(st: OpsState, msg: dict) -> dict | None:
    """Answer one JSON-RPC message. Notifications (no id) get no answer."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if mid is None:
        return None
    if method == "initialize":
        result = {
            # Agree on the client's version if we speak it, otherwise offer ours.
            "protocolVersion": (params.get("protocolVersion") if params.get("protocolVersion")
                                in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tool_list()}
    elif method == "tools/call":
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        result = call_tool(st, str(params.get("name", "")), args)
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve(state_dir: Path) -> None:
    st = OpsState(state_dir)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            reply = handle(st, msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


def main() -> None:
    serve(Path(os.environ.get("LARKFIELD_STATE_DIR", ".lab-state")))


if __name__ == "__main__":
    main()
