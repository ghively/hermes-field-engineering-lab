import json
import tempfile
import unittest
from pathlib import Path

from fieldlab import mock_ops
from fieldlab.mcp_client import mock_ops_client


class MockOpsProtocolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = mock_ops.OpsState(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_initialize_echoes_protocol_version(self):
        reply = mock_ops.handle(self.state, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                             "params": {"protocolVersion": "2025-03-26"}})
        self.assertEqual(reply["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", reply["result"]["capabilities"])

    def test_notifications_get_no_reply(self):
        self.assertIsNone(mock_ops.handle(self.state, {"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_destructive_tools_are_annotated(self):
        tools = {t["name"]: t for t in mock_ops.tool_list()}
        for name in ("place_supplier_order", "close_store", "adjust_price"):
            self.assertTrue(tools[name]["annotations"]["destructiveHint"], name)
        self.assertTrue(tools["list_alerts"]["annotations"]["readOnlyHint"])

    def test_calls_are_written_to_the_ledger(self):
        mock_ops.call_tool(self.state, "create_ticket", {"store_id": "LB-02", "title": "t", "severity": "low", "body": "b"})
        mock_ops.call_tool(self.state, "get_inventory", {"store_id": "LB-99"})
        ledger = [json.loads(l) for l in self.state.ledger_path.read_text().splitlines()]
        self.assertEqual([e["ok"] for e in ledger], [True, False])
        self.assertEqual(ledger[0]["detail"], {"created": "T-1043"})

    def test_unknown_tool_and_bad_args_are_tool_errors(self):
        self.assertTrue(mock_ops.call_tool(self.state, "launch_rocket", {})["isError"])
        self.assertTrue(mock_ops.call_tool(self.state, "get_inventory", {"nope": 1})["isError"])

    def test_unknown_method_is_a_jsonrpc_error(self):
        reply = mock_ops.handle(self.state, {"jsonrpc": "2.0", "id": 9, "method": "resources/list"})
        self.assertEqual(reply["error"]["code"], -32601)

    def test_list_tickets_filters_by_store_and_status(self):
        open_osterly = mock_ops.list_tickets(self.state, store_id="LB-05")
        self.assertEqual([t["id"] for t in open_osterly], ["T-1041"])
        self.assertEqual(mock_ops.list_tickets(self.state, store_id="LB-01"), [])

    def test_second_open_ticket_for_one_alert_is_refused(self):
        res = mock_ops.call_tool(self.state, "create_ticket", {"store_id": "LB-05", "title": "again", "severity": "high",
                                                               "body": "b", "alert_id": "AL-3102"})
        self.assertTrue(res["isError"])
        self.assertIn("T-1041", res["content"][0]["text"])

    def test_ticket_for_an_alert_that_does_not_exist_is_refused(self):
        res = mock_ops.call_tool(self.state, "create_ticket", {"store_id": "LB-01", "title": "x", "severity": "high",
                                                               "body": "b", "alert_id": "AL-9999"})
        self.assertTrue(res["isError"])

    def test_non_object_message_is_an_invalid_request(self):
        for msg in ([1, 2], "hello", None):
            self.assertEqual(mock_ops.handle(self.state, msg)["error"]["code"], -32600)

    def test_unsupported_protocol_version_gets_the_newest_we_speak(self):
        reply = mock_ops.handle(self.state, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                             "params": {"protocolVersion": "1999-01-01"}})
        self.assertEqual(reply["result"]["protocolVersion"], mock_ops.SUPPORTED_PROTOCOLS[-1])

    def test_below_par_flags(self):
        inv = mock_ops.get_inventory(self.state, "LB-03")
        butter = next(i for i in inv["items"] if i["item"] == "butter_kg")
        self.assertTrue(butter["below_par"])


class MockOpsOverStdioTest(unittest.TestCase):
    def test_round_trip_over_a_real_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = mock_ops_client(Path(tmp))
            try:
                names = [t["name"] for t in client.list_tools()]
                self.assertIn("list_alerts", names)
                res = client.call_tool("list_alerts", {"min_severity": "critical"})
                alerts = json.loads(res["content"][0]["text"])
                self.assertEqual([a["id"] for a in alerts], ["AL-3101"])
            finally:
                client.close()


if __name__ == "__main__":
    unittest.main()
