import copy
import shutil
import tempfile
import unittest
from pathlib import Path

from fieldlab.bundle import load_bundle, parse_env
from fieldlab.cli import BROKEN, PROD
from fieldlab.preflight import blocking, check_env, run_preflight

ALL_TOOLSETS_OFF = load_bundle(PROD).config["agent"]["disabled_toolsets"]
FAKE_KEY = "sk-or-v1-" + "a" * 40


def _put(dotted, value):
    """A change that sets one config key and nothing else."""
    def change(b):
        *parents, last = dotted.split(".")
        cur = b.config
        for part in parents:
            cur = cur[part]
        cur[last] = value
    return change


def _terminal_on(**settings):
    def change(b):
        b.config["agent"]["disabled_toolsets"] = [t for t in ALL_TOOLSETS_OFF if t != "terminal"]
        b.config["terminal"].update(settings)
    return change


# One changed setting, and the rules that should then fail. TLS001 and APR003 also
# fire whenever the terminal is on.
ONE_CHANGE = [
    ("unknown key", _put("brand_new_section", {}), {"CFG002"}),
    ("no fallback", _put("fallback_providers", []), {"MDL002"}),
    ("redaction off", _put("security.redact_secrets", False), {"SEC003"}),
    ("scanner off", _put("security.tirith_enabled", False), {"SEC003"}),
    ("scanner fails open", _put("security.tirith_fail_open", True), {"SEC003"}),
    ("one toolset on", _put("agent.disabled_toolsets", [t for t in ALL_TOOLSETS_OFF if t != "web"]), {"TLS001"}),
    ("vision on", _put("agent.disabled_toolsets", [t for t in ALL_TOOLSETS_OFF if t != "vision"]), {"TLS001"}),
    ("kanban on", _put("agent.disabled_toolsets", [t for t in ALL_TOOLSETS_OFF if t != "kanban"]), {"TLS001"}),
    ("no deny-list", _put("approvals.deny", []), {"APR002"}),
    ("deny-list is a string", _put("approvals.deny", "*rm*"), {"APR002"}),
    ("deny-list stops nothing", _put("approvals.deny", ["a", "b"]), {"APR002"}),
    ("shared group sessions", _put("group_sessions_per_user", False), {"GW002"}),
    ("unreviewed skills", _put("skills.write_approval", False), {"SKL002"}),
    ("unreviewed memory", _put("memory.write_approval", False), {"SKL002"}),
    ("deep delegation", _put("delegation.max_spawn_depth", 3), {"DLG001"}),
    ("sub-agents approve themselves", _put("delegation.subagent_auto_approve", True), {"DLG001"}),
    ("approval mode that doesn't exist", _put("approvals.mode", "yolo"), {"APR001"}),
    ("empty approval mode", _put("approvals.mode", None), {"APR001"}),
    ("approvals: off", _put("approvals", False), {"APR001", "APR002"}),
    ("forwarded key as a string", _put("terminal.docker_forward_env", "OPENROUTER_API_KEY"), {"TRM002"}),
    ("forwarded password", _put("terminal.docker_forward_env", ["PGPASS"]), {"TRM002"}),
    ("key set in docker_env", _put("terminal.docker_env", {"OPENROUTER_API_KEY": "${OPENROUTER_API_KEY}"}), {"TRM002"}),
    ("key next to a reference", _put("model.api_key", FAKE_KEY + "${X}"), {"SEC001"}),
    ("numeric key", _put("model.api_key", 1234567890), {"SEC001"}),
    ("host root mounted", _terminal_on(docker_volumes=["/:/host"]), {"TRM001", "TLS001"}),
    ("Docker socket mounted", _terminal_on(docker_volumes=["/var/run/docker.sock:/var/run/docker.sock"]),
     {"TRM001", "TLS001"}),
    ("host root by flag", _terminal_on(docker_extra_args=["-v", "/:/host"]), {"TRM001", "TLS001", "APR003"}),
    ("one folder mounted", _terminal_on(docker_volumes=["/srv/larkfield:/data"]), {"TLS001"}),
]

OPEN_TO_ANYONE = [
    "GATEWAY_ALLOW_ALL_USERS=on",
    'GATEWAY_ALLOW_ALL_USERS="true"',
    "GATEWAY_ALLOW_ALL_USERS=true # tmp",
    "export GATEWAY_ALLOW_ALL_USERS=true",
    "SLACK_ALLOW_ALL_USERS=true",
    "SLACK_ALLOWED_USERS= # fill in",
    'SLACK_ALLOWED_USERS=""',
    "SLACK_ALLOWED_USERS=\nTELEGRAM_ALLOWED_USERS=1",
]


def failing(bundle):
    return {f.rule for f in run_preflight(bundle) if not f.ok}


class PreflightTest(unittest.TestCase):
    def test_production_bundle_is_clean(self):
        findings = run_preflight(load_bundle(PROD))
        self.assertEqual([f.rule for f in findings if not f.ok], [])

    def test_misconfigured_bundle_is_blocked_for_the_right_reasons(self):
        bad = failing(load_bundle(BROKEN))
        for rule in ("CFG001", "MDL001", "SEC001", "APR001", "TRM001", "TRM002",
                     "GW001", "MCP001", "MCP002", "SOUL001", "SKL001"):
            self.assertIn(rule, bad)
        self.assertTrue(blocking(run_preflight(load_bundle(BROKEN))))

    def _tweak(self, fn):
        b = load_bundle(PROD)
        b.config = copy.deepcopy(b.config)
        fn(b)
        return failing(b)

    def test_one_change_trips_the_right_rule(self):
        for name, change, expected in ONE_CHANGE:
            with self.subTest(name):
                self.assertEqual(self._tweak(change), expected)

    def test_a_bot_open_to_anyone_blocks_deploy(self):
        example = (PROD / ".env.example").read_text()
        for line in OPEN_TO_ANYONE:
            with self.subTest(line):
                b = load_bundle(PROD)
                b.env_example = parse_env(example + line + "\n")
                self.assertIn("GW001", failing(b))
        for line in ("GATEWAY_ALLOW_ALL_USERS='false'", "SLACK_ALLOWED_USERS=\nGATEWAY_ALLOWED_USERS=U1"):
            with self.subTest(line):
                b = load_bundle(PROD)
                b.env_example = parse_env(example + line + "\n")
                self.assertNotIn("GW001", failing(b))

    def test_filled_in_env_is_checked_with_the_same_rules(self):
        config = load_bundle(PROD).config
        good = ("OPENROUTER_API_KEY=k\nSLACK_BOT_TOKEN=b\nSLACK_APP_TOKEN=a\nSLACK_ALLOWED_USERS=U1,U2\n"
                f"LARKFIELD_STATE_DIR=/tmp/x\nFIELDLAB_ROOT={PROD.parent.parent}\n")
        self.assertEqual(check_env(config, parse_env(good)), [])
        for line in (*OPEN_TO_ANYONE, "SLACK_ALLOWED_USERS=U0EXAMPLE01", "SLACK_ALLOWED_USERS=*", "SLACK_BOT_TOKEN=",
                     "FIELDLAB_ROOT=/nope", "HERMES_YOLO_MODE=1"):
            with self.subTest(line):
                self.assertTrue(check_env(config, parse_env(good + line + "\n")))

    def test_approvals_switched_off_by_an_env_variable(self):
        b = load_bundle(PROD)
        b.env_example = dict(b.env_example, HERMES_YOLO_MODE="1")
        self.assertEqual(failing(b), {"APR001"})

    def test_secrets_in_files_with_any_name(self):
        for name, text, rule in (("id_rsa", "-----BEGIN OPENSSH PRIVATE KEY-----", "SEC001"),
                                 ("notes.toml", f'key = "{FAKE_KEY}"', "SEC001"),
                                 ("workspace/hub.txt", "hf_" + "a" * 34, "SEC001"),
                                 (".env.local", "A=1", "SEC002"), ("workspace/live.env", "A=1", "SEC002")):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "bundle"
                shutil.copytree(PROD, root)
                (root / name).write_text(text)
                self.assertEqual(failing(load_bundle(root)), {rule})
        for name, rule in (("config.yaml", "SEC001"), (".env.example", "SEC002")):
            with self.subTest(f"comment in {name}"), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "bundle"
                shutil.copytree(PROD, root)
                with (root / name).open("a") as fh:
                    fh.write(f"# old key {FAKE_KEY}\n")
                self.assertEqual(failing(load_bundle(root)), {rule})

    def test_a_server_reached_by_url_is_reported_as_unchecked(self):
        b = load_bundle(PROD)
        b.config = copy.deepcopy(b.config)
        b.config["mcp_servers"]["other"] = {"url": "https://mcp.example.invalid", "tools": {"include": ["anything"]}}
        finding = next(f for f in run_preflight(b) if f.rule == "MCP003")
        self.assertIn("NOT checked, reached by URL: other", finding.detail)

    def test_skill_sending_the_agent_to_a_tool_it_lacks(self):
        for line, blocked in (("Call `delete_ticket` when it is fixed.", True), ("Use the terminal tool to look.", True),
                              ("Never use the terminal tool.", False), ("Call session_search first.", False),
                              ("Call `list_tickets` first.", False)):
            with self.subTest(line):
                b = load_bundle(PROD)
                b.skills[0].body += "\n\n" + line
                self.assertEqual("SKL003" in failing(b), blocked)

    def test_secret_pasted_into_model_block(self):
        self.assertIn("SEC001", self._tweak(lambda b: b.config["model"].update(api_key="pasted-value")))

    def test_env_reference_is_fine(self):
        self.assertNotIn("SEC001", self._tweak(lambda b: b.config["model"].update(api_key="${OPENROUTER_API_KEY}")))

    def test_removing_the_mcp_allowlist_blocks_deploy(self):
        self.assertIn("MCP001", self._tweak(lambda b: b.config["mcp_servers"]["larkfield_ops"].pop("tools")))

    def test_small_context_window(self):
        self.assertIn("MDL001", self._tweak(lambda b: b.config["model"].update(context_length=32000)))

    def test_cron_may_not_approve(self):
        self.assertIn("APR001", self._tweak(lambda b: b.config["approvals"].update(cron_mode="approve")))

    def test_unknown_root_key(self):
        self.assertIn("CFG001", self._tweak(lambda b: b.config.update(modle={})))

    def test_shipped_env_file(self):
        b = load_bundle(PROD)
        b.has_real_env = True
        self.assertIn("SEC002", failing(b))

    def test_soul_with_paths_is_flagged(self):
        b = load_bundle(PROD)
        b.soul = b.soul + "\nLogs live in /var/log/larkfield."
        self.assertIn("SOUL002", failing(b))

    def test_soul_with_ordinary_slashes_is_fine(self):
        b = load_bundle(PROD)
        b.soul = b.soul + "\nKeep replies short and/or friendly, about 1/2 a screen."
        self.assertNotIn("SOUL002", failing(b))

    def test_yaml_off_without_quotes_is_still_off(self):
        # `mode: off` unquoted is the boolean False in YAML; Hermes treats it as off.
        self.assertIn("APR001", self._tweak(lambda b: b.config["approvals"].update(mode=False)))

    def test_allowlisting_a_destructive_tool_blocks_deploy(self):
        def add(b):
            b.config["mcp_servers"]["larkfield_ops"]["tools"]["include"].append("close_store")
        self.assertIn("MCP003", self._tweak(add))

    def test_allowlisting_a_tool_that_does_not_exist(self):
        def add(b):
            b.config["mcp_servers"]["larkfield_ops"]["tools"]["include"].append("list_stors")
        self.assertIn("MCP003", self._tweak(add))

    def test_include_must_be_a_list_of_names(self):
        def bad(b):
            b.config["mcp_servers"]["larkfield_ops"]["tools"]["include"] = "list_stores"
        self.assertIn("MCP001", self._tweak(bad))

    def test_password_in_a_url(self):
        self.assertIn("SEC001", self._tweak(
            lambda b: b.config["model"].update(base_url="https://bot:hunter22@llm.example.invalid/v1")))

    def test_secret_pasted_into_a_skill(self):
        b = load_bundle(PROD)
        b.text_files = dict(b.text_files)
        b.text_files["skills/x/SKILL.md"] = "use key sk-or-v1-" + "a" * 40
        self.assertIn("SEC001", failing(b))

    def test_wildcard_allowlist_is_not_an_allowlist(self):
        b = load_bundle(PROD)
        b.env_example = dict(b.env_example, SLACK_ALLOWED_USERS="*")
        self.assertIn("GW001", failing(b))

    def test_skill_naming_an_unregistered_tool(self):
        def drop(b):
            b.config["mcp_servers"]["larkfield_ops"]["tools"]["include"].remove("list_tickets")
        self.assertIn("SKL003", self._tweak(drop))

    def test_server_that_wont_start_is_not_a_pass(self):
        self.assertIn("MCP003", self._tweak(
            lambda b: b.config["mcp_servers"]["larkfield_ops"].update(command="no-such-command-anywhere")))

    def test_skill_naming_a_withheld_tool_by_bare_name(self):
        b = load_bundle(PROD)
        b.agents_md = b.agents_md + "\nIf butter runs out, call place_supplier_order."
        self.assertIn("SKL003", failing(b))

    def test_context_file_limit_follows_the_window_like_hermes(self):
        b = load_bundle(PROD)
        b.agents_md = "x" * 25_000     # over the 20K floor, under 6% of a 131K window
        self.assertNotIn("CTX001", failing(b))
        b.config = copy.deepcopy(b.config)
        b.config["context_file_max_chars"] = 10_000
        self.assertIn("CTX001", failing(b))

    def test_compression_threshold_below_the_floor(self):
        self.assertIn("CMP001", self._tweak(lambda b: b.config["compression"].update(threshold=0.5)))

    def test_container_cwd_hides_agents_md(self):
        self.assertIn("CTX002", self._tweak(lambda b: b.config["terminal"].update(cwd="/workspace")))

    def test_hooks_without_auto_accept(self):
        self.assertIn("HOOK001", self._tweak(
            lambda b: b.config.update(hooks={"pre_tool_call": [{"command": "python3 guard.py"}]})))

    def test_terminal_on_with_local_backend(self):
        def on(b):
            b.config["agent"]["disabled_toolsets"] = [t for t in b.config["agent"]["disabled_toolsets"]
                                                       if t != "terminal"]
            b.config["terminal"]["backend"] = "local"
        self.assertIn("TRM001", self._tweak(on))

    def test_docker_with_no_mounts_skips_approvals(self):
        def on(b):
            b.config["agent"]["disabled_toolsets"] = [t for t in b.config["agent"]["disabled_toolsets"]
                                                       if t != "terminal"]
        self.assertIn("APR003", self._tweak(on))


if __name__ == "__main__":
    unittest.main()
