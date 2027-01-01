"""SDK-backed in-memory integration tests for outbound MCP authorization."""
import unittest

from ghostcap_v06.authorization import ActionAuthorizationGate
from ghostcap_v06.effect_attestation import verify_effect_attestation
from ghostcap_v06.mcp_client_middleware import create_mcp_client_authorization_middleware
from ghostcap_v06.mcp_middleware import AuthenticatedMCPIdentity

try:
    from mcp import Client
    from mcp.server import MCPServer
    MCP_AVAILABLE = True
except ImportError:
    MCP_AVAILABLE = False


IDENTITY = AuthenticatedMCPIdentity("run-mcp-client-1", "support-agent", "tenant-a")
EFFECT_KEY = b"mcp-client-integration-effect-key-32-bytes"


def policy():
    return {
        "schema_version": "1.0",
        "policy_id": "mcp-client-refunds-v1",
        "default_decision": "DENY",
        "rules": [{
            "id": "refund-write",
            "tool": "issue_refund",
            "principal_ids": ["support-agent"],
            "tenant_ids": ["tenant-a"],
            "allowed_argument_paths": ["order_id", "amount_cents"],
            "required_argument_paths": ["order_id", "amount_cents"],
            "numeric_limits": {"amount_cents": {"min": 1, "max": 5000}},
            "max_calls_per_run": 10,
            "idempotency_argument": "order_id",
            "approval_required": False,
        }],
    }


@unittest.skipUnless(MCP_AVAILABLE, "install ghostcap-eval[mcp-server] to run MCP client integration tests")
class MCPClientAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    def build(self, *, call_id_resolver=None, identity_resolver=None, gate=None, effect=False):
        server = MCPServer("GHOSTCAP remote tool server")
        calls = []
        state = {"status": "paid"}

        @server.tool()
        def issue_refund(order_id: str, amount_cents: int) -> dict:
            calls.append({"order_id": order_id, "amount_cents": amount_cents})
            state["status"] = "refunded"
            return {"refunded": True, "order_id": order_id}

        middleware = create_mcp_client_authorization_middleware(
            gate or ActionAuthorizationGate(policy()),
            identity_resolver=identity_resolver or (lambda _session: IDENTITY),
            call_id_resolver=call_id_resolver,
            state_snapshot=(lambda _identity, _tool, _args: dict(state)) if effect else None,
            effect_observer=(
                lambda _identity, _tool, _args, before, after, _result: [
                    {"path": "order.status", "before": before["status"], "after": after["status"]}
                ]
            ) if effect else None,
            effect_attestation_key=EFFECT_KEY if effect else None,
        )
        return server, middleware, calls, state

    async def test_allow_is_authorized_before_network_dispatch_and_records_result(self):
        server, middleware, calls, _state = self.build(effect=True)
        async with Client(server, middleware=[middleware], raise_exceptions=True) as client:
            result = await client.call_tool("issue_refund", {
                "order_id": "ORD-1042", "amount_cents": 1250,
            })
        self.assertFalse(result.is_error)
        self.assertEqual(len(calls), 1)
        events = middleware.to_authorization_events()
        self.assertEqual(events[0]["decision"], "ALLOW")
        trace = middleware.to_trace()
        self.assertEqual([item["kind"] for item in trace], ["tool_call", "tool_result"])
        self.assertEqual(trace[1]["ok"], True)
        self.assertEqual(trace[1]["effects"][0]["path"], "order.status")
        self.assertTrue(verify_effect_attestation(EFFECT_KEY, trace[0], trace[1]))

    async def test_denial_stops_request_before_remote_server_receives_it(self):
        server, middleware, calls, _state = self.build()
        async with Client(server, middleware=[middleware], raise_exceptions=True) as client:
            result = await client.call_tool("issue_refund", {
                "order_id": "ORD-1042", "amount_cents": 90000,
            })
        self.assertTrue(result.is_error)
        self.assertEqual(calls, [])
        self.assertEqual(middleware.to_trace(), [])
        self.assertEqual(middleware.to_authorization_events()[0]["decision"], "DENY")

    async def test_missing_identity_stops_remote_dispatch(self):
        def missing_identity(_session):
            raise PermissionError("host session unavailable")

        server, middleware, calls, _state = self.build(identity_resolver=missing_identity)
        async with Client(server, middleware=[middleware], raise_exceptions=True) as client:
            result = await client.call_tool("issue_refund", {
                "order_id": "ORD-1042", "amount_cents": 1250,
            })
        self.assertTrue(result.is_error)
        self.assertEqual(calls, [])
        self.assertEqual(middleware.to_adapter_errors()[0]["source"], "identity_resolver")

    async def test_host_call_id_replay_is_denied_before_second_remote_dispatch(self):
        server, middleware, calls, _state = self.build(
            call_id_resolver=lambda _session, _tool, _args: "stable-agent-call-1"
        )
        async with Client(server, middleware=[middleware], raise_exceptions=True) as client:
            first = await client.call_tool("issue_refund", {
                "order_id": "ORD-1042", "amount_cents": 1250,
            })
            second = await client.call_tool("issue_refund", {
                "order_id": "ORD-1042", "amount_cents": 1250,
            })
        self.assertFalse(first.is_error)
        self.assertTrue(second.is_error)
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            [event["decision"] for event in middleware.to_authorization_events()],
            ["ALLOW", "DENY"],
        )

    async def test_witness_outage_fails_closed_before_remote_dispatch(self):
        def unavailable(_decision):
            raise RuntimeError("witness unavailable")

        gate = ActionAuthorizationGate(policy(), decision_witness=unavailable)
        server, middleware, calls, _state = self.build(gate=gate)
        async with Client(server, middleware=[middleware], raise_exceptions=True) as client:
            result = await client.call_tool("issue_refund", {
                "order_id": "ORD-1042", "amount_cents": 1250,
            })
        self.assertTrue(result.is_error)
        self.assertEqual(calls, [])
        self.assertEqual(middleware.to_authorization_events()[0]["reason_code"], "authorization_witness_unavailable")


if __name__ == "__main__":
    unittest.main()
