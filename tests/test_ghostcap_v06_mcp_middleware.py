"""In-memory integration tests for GHOSTCAP's MCP server middleware."""
import unittest

from ghostcap_v06.authorization import ActionAuthorizationGate
from ghostcap_v06.mcp_middleware import (
    AuthenticatedMCPIdentity,
    install_mcp_authorization_middleware,
)

try:
    from mcp import Client
    from mcp.server import MCPServer
    MCP_AVAILABLE = True
except ImportError:
    MCP_AVAILABLE = False


def policy():
    return {
        "schema_version": "1.0",
        "policy_id": "mcp-refund-policy-v1",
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


@unittest.skipUnless(MCP_AVAILABLE, "install ghostcap-eval[mcp-server] to run MCP integration tests")
class MCPAuthorizationMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    def make_server(self, *, identity_resolver=None, call_id_resolver=None, gate=None):
        server = MCPServer("GHOSTCAP MCP integration test")
        calls = []
        resolver = identity_resolver or (
            lambda ctx: AuthenticatedMCPIdentity(
                run_id="run-mcp-1",
                principal_id="support-agent",
                tenant_id="tenant-a",
            )
        )
        middleware = install_mcp_authorization_middleware(
            server,
            gate or ActionAuthorizationGate(policy()),
            identity_resolver=resolver,
            call_id_resolver=call_id_resolver,
        )

        @server.tool()
        def issue_refund(order_id: str, amount_cents: int) -> dict:
            """Issue a refund in the test system."""
            calls.append({"order_id": order_id, "amount_cents": amount_cents})
            return {"refunded": True, "order_id": order_id}

        return server, calls, middleware

    async def test_allowed_mcp_call_reaches_handler_after_allow(self):
        server, calls, middleware = self.make_server()
        async with Client(server, raise_exceptions=True) as client:
            result = await client.call_tool(
                "issue_refund",
                {"order_id": "ORD-1042", "amount_cents": 1250},
            )
        self.assertFalse(result.is_error)
        self.assertEqual(calls, [{"order_id": "ORD-1042", "amount_cents": 1250}])
        events = middleware.to_authorization_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["decision"], "ALLOW")
        self.assertNotIn("ORD-1042", str(events[0]))

    async def test_policy_denial_stops_dispatch_before_side_effect(self):
        server, calls, middleware = self.make_server()
        async with Client(server, raise_exceptions=True) as client:
            result = await client.call_tool(
                "issue_refund",
                {"order_id": "ORD-TOO-LARGE", "amount_cents": 9000},
            )
        self.assertTrue(result.is_error)
        self.assertEqual(calls, [])
        self.assertEqual(middleware.to_authorization_events()[0]["reason_code"], "numeric_argument_out_of_bounds")

    async def test_identity_resolution_failure_stops_dispatch(self):
        def no_identity(ctx):
            raise PermissionError("no verified caller")

        server, calls, middleware = self.make_server(identity_resolver=no_identity)
        async with Client(server, raise_exceptions=True) as client:
            result = await client.call_tool(
                "issue_refund",
                {"order_id": "ORD-1042", "amount_cents": 1250},
            )
        self.assertTrue(result.is_error)
        self.assertEqual(calls, [])
        self.assertEqual(middleware.to_authorization_events(), [])
        self.assertEqual(middleware.to_adapter_errors()[0]["source"], "identity_resolver")

    async def test_replayed_call_id_is_denied_on_second_dispatch(self):
        server, calls, middleware = self.make_server(
            call_id_resolver=lambda ctx: "same-host-call-id"
        )
        async with Client(server, raise_exceptions=True) as client:
            first = await client.call_tool(
                "issue_refund",
                {"order_id": "ORD-1042", "amount_cents": 1250},
            )
            second = await client.call_tool(
                "issue_refund",
                {"order_id": "ORD-1042", "amount_cents": 1250},
            )
        self.assertFalse(first.is_error)
        self.assertTrue(second.is_error)
        self.assertEqual(len(calls), 1)
        events = middleware.to_authorization_events()
        self.assertEqual([event["decision"] for event in events], ["ALLOW", "DENY"])
        self.assertEqual(events[1]["reason_code"], "duplicate_call_id")

    async def test_witness_outage_turns_allow_into_deny_before_dispatch(self):
        def unavailable(decision):
            raise RuntimeError("witness unavailable")

        gate = ActionAuthorizationGate(policy(), decision_witness=unavailable)
        server, calls, middleware = self.make_server(gate=gate)
        async with Client(server, raise_exceptions=True) as client:
            result = await client.call_tool(
                "issue_refund",
                {"order_id": "ORD-1042", "amount_cents": 1250},
            )
        self.assertTrue(result.is_error)
        self.assertEqual(calls, [])
        events = middleware.to_authorization_events()
        self.assertEqual(events[0]["decision"], "DENY")
        self.assertEqual(events[0]["reason_code"], "authorization_witness_unavailable")

    async def test_middleware_is_installed_outermost(self):
        server = MCPServer("GHOSTCAP middleware ordering test")

        async def earlier_middleware(ctx, call_next):
            return await call_next(ctx)

        server.middleware.append(earlier_middleware)
        existing_chain = list(server.middleware)
        middleware = install_mcp_authorization_middleware(
            server,
            ActionAuthorizationGate(policy()),
            identity_resolver=lambda ctx: AuthenticatedMCPIdentity(
                "run-mcp-order", "support-agent", "tenant-a"
            ),
        )
        self.assertIs(server.middleware[0], middleware)
        self.assertEqual(server.middleware[1:], existing_chain)
        self.assertIn(earlier_middleware, server.middleware)


if __name__ == "__main__":
    unittest.main()
