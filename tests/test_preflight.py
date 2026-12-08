import copy
import unittest

from fieldlab.bundle import load_bundle
from fieldlab.cli import BROKEN, PROD
from fieldlab.preflight import blocking, run_preflight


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
