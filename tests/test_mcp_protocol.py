"""Tests for MCP tools/call request/response parsing and uncertainty handling."""
from __future__ import annotations

import unittest

from ghostcap_v06.mcp import parse_mcp_tool_exchange


def request(request_id=7):
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {
            "name": "payments.refund",
            "arguments": {"payment_id": "p-1", "amount": 42},
        },
    }


class MCPToolExchangeTests(unittest.TestCase):
    def test_parses_completed_tool_response_without_claiming_effect_proof(self):
        report = parse_mcp_tool_exchange(
            request(),
            {
                "jsonrpc": "2.0",
                "id": 7,
                "result": {
                    "content": [{"type": "text", "text": "Refund submitted"}],
                    "structuredContent": {"refund_id": "r-1"},
                    "isError": False,
                },
            },
            server_id="payments-mcp-prod",
        )
        exchange = report.exchange
        self.assertEqual(exchange.outcome, "tool_result_returned")
        self.assertFalse(exchange.tool_reported_error)
        self.assertEqual(exchange.structured_content, {"refund_id": "r-1"})
        self.assertEqual(exchange.text_content, ("Refund submitted",))
        self.assertFalse(exchange.authoritative_effect_evidence)
        self.assertFalse(report.can_establish_side_effects)
        self.assertFalse(report.can_establish_absence_of_side_effects)

    def test_lost_response_is_unknown_and_warns_tool_may_have_run(self):
        report = parse_mcp_tool_exchange(request(), None)
        self.assertEqual(report.exchange.outcome, "unknown_response_lost_tool_may_have_run")
        self.assertFalse(report.exchange.response_received)
        self.assertEqual(report.issues[0].code, "mcp_tool_response_missing")
        self.assertIn("mcp_server_identity_not_supplied_out_of_band", report.exchange.diagnostics)

    def test_json_rpc_error_is_not_converted_to_tool_success(self):
        report = parse_mcp_tool_exchange(
            request("refund-1"),
            {
                "jsonrpc": "2.0",
                "id": "refund-1",
                "error": {"code": -32603, "message": "Internal error"},
            },
        )
        self.assertEqual(report.exchange.outcome, "jsonrpc_error")
        self.assertIsNone(report.exchange.tool_reported_error)

    def test_tool_reported_error_is_preserved(self):
        report = parse_mcp_tool_exchange(
            request(),
            {
                "jsonrpc": "2.0",
                "id": 7,
                "result": {
                    "content": [{"type": "text", "text": "Permission denied"}],
                    "isError": True,
                },
            },
        )
        self.assertEqual(report.exchange.outcome, "tool_reported_error")
        self.assertTrue(report.exchange.tool_reported_error)
        self.assertEqual(report.exchange.text_content, ("Permission denied",))

    def test_input_required_is_not_reported_as_completed_effect(self):
        report = parse_mcp_tool_exchange(
            request(),
            {
                "jsonrpc": "2.0",
                "id": 7,
                "result": {
                    "resultType": "input_required",
                    "inputRequests": {"approval": {"method": "elicitation/create"}},
                },
            },
        )
        self.assertEqual(report.exchange.outcome, "input_required")
        self.assertIsNone(report.exchange.tool_reported_error)
        self.assertIn(
            "tool_call_requires_additional_input_not_a_completed_effect",
            report.exchange.diagnostics,
        )

    def test_mismatched_request_response_ids_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            parse_mcp_tool_exchange(request(1), {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {"isError": False},
            })

    def test_tool_annotations_are_not_assumed_from_call_payload(self):
        payload = request()
        payload["params"]["_meta"] = {"readOnlyHint": True, "idempotentHint": True}
        report = parse_mcp_tool_exchange(payload, None)
        self.assertEqual(report.exchange.outcome, "unknown_response_lost_tool_may_have_run")
        self.assertFalse(report.exchange.authoritative_effect_evidence)

    def test_rejects_invalid_request_shapes(self):
        with self.assertRaisesRegex(ValueError, "tools/call"):
            parse_mcp_tool_exchange({"jsonrpc": "2.0", "id": 1, "method": "ping"}, None)
        with self.assertRaisesRegex(ValueError, "arguments must be an object"):
            parse_mcp_tool_exchange({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "x", "arguments": "not-an-object"},
            }, None)

    def test_exchange_payload_size_is_bounded(self):
        large_request = request()
        large_request["params"]["arguments"] = {"data": "x" * (1024 * 1024 + 1)}
        with self.assertRaisesRegex(ValueError, "exceeds"):
            parse_mcp_tool_exchange(large_request, None)


if __name__ == "__main__":
    unittest.main()

    def test_unknown_result_type_is_not_treated_as_completed(self):
        report = parse_mcp_tool_exchange(
            request(),
            {
                "jsonrpc": "2.0",
                "id": 7,
                "result": {"resultType": "future_type", "isError": False},
            },
        )
        self.assertEqual(report.exchange.outcome, "unknown_result_type")
        self.assertIn(
            "unrecognized_mcp_result_type_not_treated_as_completed_tool_call",
            report.exchange.diagnostics,
        )

    def test_response_cannot_contain_both_error_and_result(self):
        with self.assertRaisesRegex(ValueError, "both error and result"):
            parse_mcp_tool_exchange(request(), {
                "jsonrpc": "2.0",
                "id": 7,
                "result": {"isError": False},
                "error": {"code": -32603, "message": "invalid"},
            })
