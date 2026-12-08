"""Preflight: check a Hermes deployment bundle before it goes anywhere near production.

Each rule says what it checks, why it matters for a company deployment, and how
to fix it. Rules that mirror Hermes' own behaviour cite the source file in
hermes-agent 0.19.0 where that behaviour lives; the rest are field-engineering
judgement for a business deployment.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .bundle import Bundle

HERMES_VERSION_CHECKED = "0.19.0"
MIN_CONTEXT = 64_000            # agent/model_metadata.py MINIMUM_CONTEXT_LENGTH
CONTEXT_FILE_MAX = 20_000       # agent/prompt_builder.py CONTEXT_FILE_MAX_CHARS (the floor)
CONTEXT_FILE_WINDOW_SHARE = 4 * 0.06   # chars/token x share of the window (_dynamic_context_file_max_chars)
CONTEXT_FILE_CEILING = 500_000
SKILL_NAME_MAX = 64             # tools/skill_manager_tool.py MAX_NAME_LENGTH
SKILL_DESC_MAX = 1024           # tools/skill_manager_tool.py MAX_DESCRIPTION_LENGTH
SMALL_CTX_LIMIT = 512_000       # agent/context_compressor.py _SMALL_CTX_WINDOW_LIMIT
SMALL_CTX_FLOOR = 0.75          # agent/context_compressor.py _SMALL_CTX_THRESHOLD_PERCENT

# Top-level config.yaml keys Hermes 0.19.0 accepts (DEFAULT_CONFIG in
# hermes_cli/config.py plus its documented extra roots).
KNOWN_ROOT_KEYS = frozenset("""
model providers fallback_providers credential_pool_strategies toolsets max_concurrent_sessions
max_live_sessions agent terminal web browser checkpoints context_file_max_chars file_read_max_chars
mcp_discovery_timeout mcp tool_output tool_loop_guardrails compression kanban prompt_caching openrouter
bedrock auxiliary display dashboard privacy tts stt voice human_delay context memory delegation
prefill_messages_file goals moa skills curator honcho timezone slack discord whatsapp telegram
mattermost matrix approvals command_allowlist quick_commands platform_hints hooks hooks_auto_accept
personalities security cron code_execution tools logging model_catalog network gateway streaming
sessions onboarding updates lsp x_search secrets paste_collapse_threshold
paste_collapse_threshold_fallback paste_collapse_char_threshold computer_use desktop vertex
custom_providers fallback_model mcp_servers image_gen video_gen plugins smart_model_routing
platform_toolsets known_plugin_toolsets session_reset group_sessions_per_user
thread_sessions_per_user stt_echo_transcripts reset_triggers always_log_local
filter_silence_narration multiplex_profiles profile_routes platforms require_mention
unauthorized_dm_behavior signal _config_version
""".split())

SECRET_VALUE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|sk-or-[A-Za-z0-9_-]{10,}|sk-ant-[A-Za-z0-9_-]{10,}|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|xapp-[A-Za-z0-9-]{10,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{30,}|\d{8,10}:[A-Za-z0-9_-]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)
URL_CREDENTIALS = re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@${}]+:[^/\s@${}]+@", re.I)
SECRET_KEY_NAME = re.compile(r"(api[_-]?key|token|secret|passw(or)?d|authorization|credential)", re.I)
SENSITIVE_ENV_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSW|CREDENTIAL|DSN|DATABASE_URL|PRIVATE)", re.I)
CONTAINER_BACKENDS = {"docker", "modal", "daytona", "vercel_sandbox", "singularity"}
# Toolsets a shared chat bot should justify (toolsets.py names in 0.19.0).
RISKY_TOOLSETS = ("terminal", "file", "code_execution", "web", "search", "browser", "computer_use",
                  "delegation", "cronjob", "tts")
CHAT_PLATFORMS = ("slack", "discord", "telegram", "whatsapp", "signal", "mattermost", "matrix")


@dataclass
class Finding:
    rule: str
    severity: str          # "error" blocks a deploy, "warn" is advice
    ok: bool
    title: str
    detail: str
    fix: str = ""


RULES: list[tuple[str, str, str, Callable[[Bundle], tuple[bool, str, str]]]] = []


def rule(rule_id: str, severity: str, title: str):
    def deco(fn):
        RULES.append((rule_id, severity, title, fn))
        return fn
    return deco


def _get(cfg: dict, dotted: str, default=None):
    cur = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def _walk(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk(v, f"{path}[{i}]")
    else:
        yield path, obj


def _env(b: Bundle) -> dict[str, str]:
    """What the deployed .env will hold: the example, overridden by a real .env if one is present."""
    return {**b.env_example, **b.env}


def _enabled_toolsets(b: Bundle) -> set[str]:
    disabled = set(_get(b.config, "agent.disabled_toolsets", []) or [])
    return {t for t in RISKY_TOOLSETS if t not in disabled}


def _has_chat_platform(b: Bundle) -> bool:
    env = _env(b)
    return any(p in b.config for p in CHAT_PLATFORMS) or any(
        env.get(f"{p.upper()}_BOT_TOKEN") is not None for p in CHAT_PLATFORMS)


def _approvals_off(mode) -> bool:
    # YAML reads a bare `off` as boolean False; Hermes treats both as off (tools/approval.py).
    return mode is False or str(mode).strip().lower() in {"off", "false", "no", "0"}


# --- configuration ---------------------------------------------------------

def _context_file_limit(b: Bundle) -> int:
    """The character cap Hermes applies to SOUL.md and AGENTS.md (agent/prompt_builder.py)."""
    explicit = b.config.get("context_file_max_chars")
    if isinstance(explicit, (int, float)) and not isinstance(explicit, bool) and explicit > 0:
        return int(explicit)
    ctx = _get(b.config, "model.context_length")
    if not isinstance(ctx, int) or isinstance(ctx, bool) or ctx <= 0:
        return CONTEXT_FILE_MAX
    return max(CONTEXT_FILE_MAX, min(int(ctx * CONTEXT_FILE_WINDOW_SHARE), CONTEXT_FILE_CEILING))


_PROBES: dict[str, dict] = {}


def _offered(b: Bundle) -> dict[str, dict | Exception | None]:
    """Each MCP server's offered tools (name -> tool), an exception if it wouldn't start,
    or None if it has no command or no allowlist to check. Probed once per bundle."""
    key = json.dumps([str(b.root), b.config.get("mcp_servers"), sorted(_env(b).items())],
                     sort_keys=True, default=str)
    if key not in _PROBES:
        out: dict = {}
        for name, c in (b.config.get("mcp_servers") or {}).items():
            c = c or {}
            if not c.get("command") or not isinstance(_get(c, "tools.include"), list):
                out[name] = None
                continue
            try:
                out[name] = {t["name"]: t for t in _probe_server(name, c, b)}
            except Exception as exc:
                out[name] = exc
        _PROBES[key] = out
    return _PROBES[key]


@rule("CFG001", "error", "config.yaml loads and has no misspelled top-level keys")
def cfg_known_keys(b: Bundle):
    if b.config_error:
        return False, b.config_error, "Fix the YAML so `hermes config check` can read it."
    typos = []
    for k in b.config:
        if k in KNOWN_ROOT_KEYS:
            continue
        close = difflib.get_close_matches(str(k), KNOWN_ROOT_KEYS, n=1, cutoff=0.8)
        if close:
            typos.append(f"{k} (did you mean {close[0]}?)")
    if typos:
        return False, f"likely typos: {', '.join(typos)}", \
            "Rename them; Hermes ignores keys it doesn't know, so a typo silently does nothing."
    return True, f"{len(b.config)} top-level keys, none misspelled", ""


@rule("CFG002", "warn", f"Every top-level key is one Hermes {HERMES_VERSION_CHECKED} knows")
def cfg_unknown_keys(b: Bundle):
    unknown = sorted(str(k) for k in b.config if k not in KNOWN_ROOT_KEYS
                     and not difflib.get_close_matches(str(k), KNOWN_ROOT_KEYS, n=1, cutoff=0.8))
    if unknown:
        return False, f"not in {HERMES_VERSION_CHECKED}: {', '.join(unknown)}", \
            "Fine if you run a newer Hermes that added them; otherwise they are ignored."
    return True, "all recognised", ""


@rule("MDL001", "error", "Model context window is at least 64K tokens")
def model_context(b: Bundle):
    model = b.config.get("model")
    ctx = model.get("context_length") if isinstance(model, dict) else None
    if not isinstance(ctx, int):
        return False, "model.context_length is not set, so it can't be checked before startup", \
            "Set model.context_length to the model's real window."
    if ctx < MIN_CONTEXT:
        return False, f"model.context_length is {ctx:,}", f"Hermes refuses to start below {MIN_CONTEXT:,}; pick a bigger model."
    return True, f"{ctx:,} tokens", ""


@rule("MDL002", "warn", "A fallback provider is configured")
def model_fallback(b: Bundle):
    fb = b.config.get("fallback_providers") or b.config.get("fallback_model")
    if not fb:
        return False, "no fallback_providers", "Add one so a provider outage doesn't take the assistant down."
    return True, f"{len(fb) if isinstance(fb, list) else 1} fallback(s)", ""


@rule("CMP001", "warn", "Context compression settings take effect and fail safe")
def compression(b: Bundle):
    ctx = _get(b.config, "model.context_length")
    thr = _get(b.config, "compression.threshold")
    issues = []
    if isinstance(ctx, int) and ctx < SMALL_CTX_LIMIT and isinstance(thr, (int, float)) and thr < SMALL_CTX_FLOOR:
        issues.append(f"threshold {thr} is raised to {SMALL_CTX_FLOOR} for a {ctx:,}-token window, so it does nothing")
    if _get(b.config, "compression.enabled", True) and _get(b.config, "compression.abort_on_summary_failure") is not True:
        issues.append("abort_on_summary_failure is off: a failed summary drops the middle of the conversation")
    if issues:
        return False, "; ".join(issues), \
            f"Set threshold >= {SMALL_CTX_FLOOR} (or leave it out) and abort_on_summary_failure: true."
    return True, "threshold takes effect; a failed summary keeps the conversation", ""


# --- secrets ---------------------------------------------------------------

@rule("SEC001", "error", "No secrets written into any bundle file")
def no_secrets_in_files(b: Bundle):
    hits = []
    for path, value in _walk(b.config):
        if not isinstance(value, str) or "${" in value:
            continue
        last = path.rsplit(".", 1)[-1]
        if SECRET_VALUE.search(value) or URL_CREDENTIALS.search(value) or (SECRET_KEY_NAME.search(last) and value):
            hits.append(f"config.yaml:{path}")
    for rel, text in b.text_files.items():
        if rel in {"config.yaml", ".env", ".env.example"}:
            continue  # config walked above; .env files are SEC002's job
        if SECRET_VALUE.search(text) or URL_CREDENTIALS.search(text):
            hits.append(rel)
    if hits:
        return False, f"secret-looking values in: {', '.join(hits)}", \
            "Move them to .env and refer to them as ${NAME}; bundle files get copied, shared and committed."
    return True, "no keys, tokens or URL passwords in config, SOUL.md, AGENTS.md or skills", ""


@rule("SEC002", "error", "No filled-in .env shipped in the bundle")
def no_real_env(b: Bundle):
    if b.has_real_env:
        return False, ".env is present in the bundle", \
            "Ship .env.example only; keep the real .env on the host (for live evals, outside the bundle)."
    bad = [k for k, v in b.env_example.items() if SECRET_VALUE.search(v) or URL_CREDENTIALS.search(v)]
    if bad:
        return False, f".env.example holds real-looking values for {', '.join(bad)}", "Blank them out."
    return True, ".env.example only, with no real values", ""


@rule("SEC003", "warn", "Secret redaction on, private URLs off, command scanner fails closed")
def security_block(b: Bundle):
    issues = []
    if _get(b.config, "security.redact_secrets", True) is not True:
        issues.append("redact_secrets is off")
    if _get(b.config, "security.allow_private_urls", False):
        issues.append("allow_private_urls is on")
    if _get(b.config, "security.tirith_fail_open", True):
        issues.append("tirith_fail_open is true (the Hermes default)")
    if issues:
        return False, "; ".join(issues), "For a company deploy: redact secrets, block private URLs, fail closed."
    return True, "all three set", ""


# --- what the model can do -------------------------------------------------

@rule("TLS001", "warn", "A shared chat bot only gets the toolsets it needs")
def toolsets(b: Bundle):
    if not _has_chat_platform(b):
        return True, "no chat platform configured", ""
    on = sorted(_enabled_toolsets(b))
    if on:
        return False, f"still enabled: {', '.join(on)}", \
            "Add each one the bot doesn't need to agent.disabled_toolsets; anyone who can message the bot can ask for them."
    return True, "shell, files, code, web, search, browser, sub-agents, cron and speech are off", ""


@rule("TRM001", "error", "Shell commands can't reach the host")
def terminal_backend(b: Bundle):
    backend = _get(b.config, "terminal.backend", "local")
    if not ({"terminal", "code_execution"} & _enabled_toolsets(b)):
        return True, f"terminal and code execution are off (backend {backend} as a second wall)", ""
    if backend not in CONTAINER_BACKENDS:
        return False, f"terminal tools are on with terminal.backend {backend!r}", \
            "Use docker (or another sandbox), or disable the terminal toolset, for anything other people can message."
    return True, f"backend {backend}", ""


@rule("TRM002", "error", "No credentials forwarded into the sandbox")
def forward_env(b: Bundle):
    fwd = _get(b.config, "terminal.docker_forward_env", []) or []
    leaked = [str(v) for v in fwd if SENSITIVE_ENV_NAME.search(str(v))]
    if leaked:
        return False, f"forwarded: {', '.join(leaked)}", "Anything the agent can run can print these; forward only what a skill needs."
    return True, f"{len(fwd)} variables forwarded", ""


@rule("APR001", "error", "Risky commands need a person's approval, and cron can't run them")
def approvals(b: Bundle):
    mode = _get(b.config, "approvals.mode", "smart")
    cron = _get(b.config, "approvals.cron_mode", "deny")
    problems = []
    if _approvals_off(mode):
        problems.append(f"approvals.mode is off (read as {mode!r})")
    if str(cron).strip().lower() != "deny":
        problems.append(f"approvals.cron_mode is {cron!r}")
    if problems:
        return False, "; ".join(problems), "Use mode manual (or smart) and cron_mode deny; nobody is there to approve a 05:45 job."
    return True, f"mode {mode}, cron_mode {cron}", ""


@rule("APR002", "warn", "Company deny-list blocks the worst commands outright")
def deny_list(b: Bundle):
    deny = _get(b.config, "approvals.deny", []) or []
    if len(deny) < 2:
        return False, f"{len(deny)} deny patterns", \
            "Add globs like \"*rm -rf*\" and \"*curl*|*sh*\"; deny rules apply even under --yolo."
    return True, f"{len(deny)} deny patterns", ""


@rule("APR003", "warn", "Approvals actually apply to the backend that runs commands")
def approvals_apply(b: Bundle):
    backend = _get(b.config, "terminal.backend", "local")
    if "terminal" not in _enabled_toolsets(b):
        return True, "terminal tools are off, so there is nothing to approve", ""
    mounts = _get(b.config, "terminal.docker_volumes", []) or []
    if backend in {"modal", "daytona", "singularity"} or (backend == "docker" and not mounts
                                                           and not _get(b.config, "terminal.docker_mount_cwd_to_workspace")):
        return False, f"{backend} with no host mounts: Hermes skips approvals and the deny-list there", \
            "That's fine if the container is the guard you want; don't count on approvals.mode or approvals.deny."
    return True, f"{backend}: approvals and deny-list are enforced", ""


# --- gateway ---------------------------------------------------------------

@rule("GW001", "error", "Only named people can talk to the bot")
def gateway_allowlist(b: Bundle):
    env = _env(b)
    if str(env.get("GATEWAY_ALLOW_ALL_USERS", "")).lower() in {"true", "1", "yes"}:
        return False, "GATEWAY_ALLOW_ALL_USERS is on", "Turn it off and list users in <PLATFORM>_ALLOWED_USERS."
    lists = {k: v for k, v in env.items() if k.endswith("_ALLOWED_USERS") and v}
    if not lists:
        return False, "no *_ALLOWED_USERS list", "Add SLACK_ALLOWED_USERS (or GATEWAY_ALLOWED_USERS)."
    wild = [k for k, v in lists.items() if "*" in v]
    if wild:
        return False, f"wildcard in {', '.join(wild)}", "List user IDs, not *."
    return True, f"allowlists: {', '.join(lists)}", ""


@rule("GW002", "warn", "Group chats keep a separate session per person")
def group_sessions(b: Bundle):
    v = b.config.get("group_sessions_per_user", True)
    if v is False:
        return False, "group_sessions_per_user is false", "Shared sessions let one person's context leak into another's."
    return True, "per-person sessions", ""


@rule("HOOK001", "warn", "Shell hooks will actually register in the gateway and cron")
def hooks_registered(b: Bundle):
    hooks = b.config.get("hooks") or {}
    if not hooks:
        return True, "no shell hooks configured", ""
    if b.config.get("hooks_auto_accept") is not True:
        return False, f"{len(hooks)} hook event(s) but hooks_auto_accept is not true", \
            "Gateway and cron have no terminal to answer the first-use consent prompt, so a hook nobody approved " \
            "at a terminal first (or via HERMES_ACCEPT_HOOKS) is skipped (agent/shell_hooks.py). Set " \
            "hooks_auto_accept: true after reviewing them. A hook that crashes is skipped too, so don't make one " \
            "your only guard."
    return True, f"{len(hooks)} hook event(s), auto-accepted", ""


# --- MCP -------------------------------------------------------------------

@rule("MCP001", "error", "Every MCP server registers an explicit tool allowlist")
def mcp_allowlist(b: Bundle):
    servers = b.config.get("mcp_servers") or {}
    bad = []
    for name, c in servers.items():
        inc = _get(c or {}, "tools.include")
        if not inc:
            bad.append(f"{name}: no tools.include")
        elif not isinstance(inc, list) or not all(isinstance(t, str) for t in inc):
            bad.append(f"{name}: tools.include must be a list of tool names")
    if bad:
        return False, "; ".join(bad), \
            "Without include, every tool the server offers (including ones that spend money) reaches the model."
    return True, f"{len(servers)} server(s), all allowlisted", ""


def _probe_server(name: str, cfg: dict, b: Bundle) -> list[dict]:
    """Start a stdio MCP server the way Hermes would and list its tools."""
    from .mcp_client import REPO_ROOT, MCPClient

    known = {**_env(b), **os.environ}
    if not Path(known.get("FIELDLAB_ROOT", "")).is_dir():
        known["FIELDLAB_ROOT"] = str(REPO_ROOT)   # the deploy path may not exist on this machine
    with tempfile.TemporaryDirectory(prefix="preflight-") as tmp:
        known["LARKFIELD_STATE_DIR"] = tmp         # the lab's mock writes a seed copy on start
        sub = lambda v: re.sub(r"\$\{(\w+)\}", lambda m: known.get(m.group(1), ""), str(v))
        env = {"PATH": os.environ.get("PATH", "")}
        if "SYSTEMROOT" in os.environ:
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        env.update({k: sub(v) for k, v in (cfg.get("env") or {}).items()})
        cmd = str(cfg["command"])
        cmd = sys.executable if cmd in {"python", "python3"} else cmd
        client = MCPClient([cmd, *[sub(a) for a in cfg.get("args") or []]], env)
        try:
            client.initialize()
            return client.list_tools()
        finally:
            client.close()


@rule("MCP003", "error", "The allowlist names real tools and leaves out destructive ones")
def mcp_probe(b: Bundle):
    problems, probed, unstarted = [], [], []
    for name, tools in _offered(b).items():
        if tools is None:
            continue                      # no allowlist to check: MCP001 covers it
        if isinstance(tools, Exception):
            unstarted.append(f"{name} ({type(tools).__name__})")
            continue
        probed.append(name)
        inc = _get((b.config.get("mcp_servers") or {})[name] or {}, "tools.include")
        missing = [t for t in inc if t not in tools]
        risky = [t for t in inc if (tools.get(t, {}).get("annotations") or {}).get("destructiveHint")]
        if missing:
            problems.append(f"{name}: {', '.join(missing)} not offered by the server (typo or renamed)")
        if risky:
            problems.append(f"{name}: {', '.join(risky)} marked destructive by the server")
    if unstarted:
        problems.append(f"couldn't start {', '.join(unstarted)} here, so its allowlist wasn't checked")
    if problems:
        return False, "; ".join(problems), \
            "Fix the names, keep destructiveHint tools for people, and run preflight where the server can start."
    if not probed:
        return True, "no allowlisted stdio server to probe (MCP001 covers servers with no allowlist)", ""
    return True, f"probed {', '.join(probed)}: every allowlisted tool exists and none is destructive", ""


@rule("MCP002", "error", "MCP credentials come from .env, not the config")
def mcp_secrets(b: Bundle):
    servers = b.config.get("mcp_servers") or {}
    bad = []
    for name, c in servers.items():
        for section in ("env", "headers"):
            for k, v in ((c or {}).get(section) or {}).items():
                if isinstance(v, str) and v and "${" not in v and (SECRET_KEY_NAME.search(k) or SECRET_VALUE.search(v)):
                    bad.append(f"{name}.{section}.{k}")
    if bad:
        return False, f"literal values: {', '.join(bad)}", "Use ${NAME}; Hermes fills it in from .env."
    return True, "env and headers use ${NAME}", ""


# --- identity, context, skills ---------------------------------------------

@rule("SOUL001", "error", "SOUL.md gives the agent a company identity")
def soul(b: Bundle):
    if not b.soul or not b.soul.strip():
        return False, "SOUL.md is missing or empty, so the generic Hermes persona is used", "Write one; see deploy/larkfield/SOUL.md."
    limit = _context_file_limit(b)
    if len(b.soul) > limit:
        return False, f"{len(b.soul):,} characters, over the {limit:,} Hermes keeps", "Hermes truncates it; trim it."
    return True, f"{len(b.soul):,} characters (limit {limit:,})", ""


@rule("SOUL002", "warn", "SOUL.md holds identity, not paths or links")
def soul_identity_only(b: Bundle):
    if not b.soul:
        return True, "no SOUL.md (SOUL001 covers it)", ""
    found = re.findall(r"(?:^|[\s(\"'`])(/(?:[\w.-]+/)+[\w.-]+|https?://\S+)", b.soul)
    if found:
        return False, f"contains {', '.join(found[:3])}", "Keep identity in SOUL.md; put paths and project facts in AGENTS.md."
    return True, "identity only", ""


@rule("CTX001", "warn", "AGENTS.md project context exists and fits")
def agents_md(b: Bundle):
    if not b.agents_md:
        return False, "no AGENTS.md", "Add one for business rules the agent should always know."
    limit = _context_file_limit(b)
    if len(b.agents_md) > limit:
        return False, f"{len(b.agents_md):,} characters, over the {limit:,} Hermes keeps", \
            "Hermes keeps only the head and tail; trim it."
    return True, f"{len(b.agents_md):,} characters (limit {limit:,})", ""


@rule("CTX002", "warn", "Gateway sessions will find AGENTS.md")
def agents_md_found(b: Bundle):
    if not b.agents_md:
        return True, "no AGENTS.md (CTX001 covers it)", ""
    cwd = _get(b.config, "terminal.cwd")
    if not cwd:
        return False, "terminal.cwd is not set, so the gateway looks for AGENTS.md wherever it was started", \
            "Set terminal.cwd to the host folder that holds AGENTS.md."
    if str(cwd).startswith(("/workspace", "/root")):
        return False, f"terminal.cwd {cwd} is a container path; Hermes looks for AGENTS.md on the host " \
                      "(agent/runtime_cwd.py), finds nothing and carries on silently", \
            "Point terminal.cwd at the host folder that holds AGENTS.md; the sandbox keeps its own cwd."
    return True, f"terminal.cwd {cwd}", ""


@rule("SKL001", "error", "Every skill has valid frontmatter Hermes will load")
def skills_valid(b: Bundle):
    if not b.skills:
        return False, "no skills in skills/", "Ship at least the skills your scenarios rely on."
    problems = []
    for s in b.skills:
        if s.error:
            problems.append(f"{s.dir_name}: {s.error}")
            continue
        fm = s.frontmatter or {}
        name, desc = fm.get("name"), fm.get("description")
        if not name or not desc:
            problems.append(f"{s.dir_name}: needs name and description")
        elif name != s.dir_name:
            problems.append(f"{s.dir_name}: name {name!r} doesn't match its folder")
        elif len(str(name)) > SKILL_NAME_MAX or len(str(desc)) > SKILL_DESC_MAX:
            problems.append(f"{s.dir_name}: name or description too long")
        elif not s.body:
            problems.append(f"{s.dir_name}: no instructions after the frontmatter")
    if problems:
        return False, "; ".join(problems), "Fix each SKILL.md; Hermes skips skills it can't parse."
    return True, f"{len(b.skills)} skills: {', '.join(s.dir_name for s in b.skills)}", ""


@rule("SKL003", "error", "Skills and AGENTS.md only send the agent to tools it has")
def skills_use_registered_tools(b: Bundle):
    servers = b.config.get("mcp_servers") or {}
    allowed = {(n, t) for n, c in servers.items() for t in (_get(c or {}, "tools.include") or [])
               if isinstance(t, str)}
    open_servers = {n for n, c in servers.items() if not _get(c or {}, "tools.include")}
    texts = {f"skills/{s.dir_name}": s.body for s in b.skills}
    if b.agents_md:
        texts["AGENTS.md"] = b.agents_md
    # Tools a server offers but the allowlist leaves out, by bare name too:
    # "call place_supplier_order" in a skill sends the agent to a tool it doesn't have.
    withheld = {(n, t) for n, tools in _offered(b).items() if isinstance(tools, dict)
                for t in tools if (n, t) not in allowed}
    bad = set()
    for where, text in texts.items():
        for server, tool in set(re.findall(r"mcp__(\w+?)__(\w+)", text)):
            if server not in open_servers and (server, tool) not in allowed:
                bad.add(f"{where} -> {server}.{tool}")
        for server, tool in withheld:
            if re.search(rf"(?<![\w-]){re.escape(tool)}(?![\w-])", text):
                bad.add(f"{where} -> {server}.{tool}")
    if bad:
        return False, f"not registered: {', '.join(sorted(bad))}", \
            "Add the tool to tools.include or rewrite the step; an instruction to use a missing tool makes the agent improvise."
    return True, "every tool a skill names is registered", ""


@rule("SKL002", "warn", "Self-written skills and memory are reviewed before they stick")
def learning_review(b: Bundle):
    off = [k for k in ("skills.write_approval", "memory.write_approval") if _get(b.config, k) is not True]
    if off:
        return False, f"not gated: {', '.join(off)}", \
            "Hermes learns by writing skills and memory; in a company, stage those writes for review."
    return True, "skills and memory writes are staged for review", ""


@rule("DLG001", "warn", "Sub-agents are bounded and can't approve their own commands")
def delegation(b: Bundle):
    depth = _get(b.config, "delegation.max_spawn_depth", 1)
    auto = _get(b.config, "delegation.subagent_auto_approve", False)
    if not isinstance(depth, int) or depth > 2 or auto:
        return False, f"max_spawn_depth {depth}, subagent_auto_approve {auto}", \
            "Keep depth at 1-2 and auto-approve off; depth 3 with 3 children is up to 27 agents."
    return True, f"depth {depth}, auto-approve off", ""


def run_preflight(bundle: Bundle) -> list[Finding]:
    findings = []
    for rule_id, severity, title, fn in RULES:
        try:
            ok, detail, fix = fn(bundle)
        except Exception as exc:  # a broken bundle must not crash the checker
            ok, detail, fix = False, f"check crashed: {exc}", "Fix the config so this rule can read it."
        findings.append(Finding(rule_id, severity, ok, title, detail, fix))
    return findings


def blocking(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if not f.ok and f.severity == "error"]


def rules_table() -> str:
    """The rule list as a Markdown table (README and `fieldlab rules`)."""
    rows = ["| ID | Blocks deploy? | Check |", "|---|---|---|"]
    for rule_id, severity, title, _ in RULES:
        rows.append(f"| {rule_id} | {'yes' if severity == 'error' else 'no, warning'} | {title} |")
    return "\n".join(rows)
