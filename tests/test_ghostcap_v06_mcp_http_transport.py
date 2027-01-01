"""Real localhost Streamable HTTP transport tests for native MCP middleware.

These tests launch an actual TCP listener with Uvicorn and connect using the
official MCP SDK URL transport. They are intentionally loopback-only; they do
not claim TLS, OAuth, reverse-proxy, or production network coverage.
"""
import asyncio
import socket
import unittest

from ghostcap_v06.authorization import ActionAuthorizationGate
from ghostcap_v06.mcp_client_middleware import create_mcp_client_authorization_middleware
from ghostcap_v06.mcp_middleware import (
    AuthenticatedMCPIdentity,
    install_mcp_authorization_middleware,
)
from ghostcap_v06.effect_attestation import verify_effect_attestation

try:
    import uvicorn
    from mcp import Client
    from mcp.server import MCPServer
    MCP_HTTP_AVAILABLE = True
except ImportError:
    MCP_HTTP_AVAILABLE = False


IDENTITY = AuthenticatedMCPIdentity("run-mcp-http-1", "support-agent", "tenant-a")
EFFECT_KEY = b"ghostcap-mcp-http-effect-key-32-bytes"


def policy(*, principal_id="support-agent", max_amount=5000):
    return {
        "schema_version": "1.0",
        "policy_id": "mcp-http-transport-policy-v1",
        "default_decision": "DENY",
        "rules": [{
            "id": "refund-write",
            "tool": "issue_refund",
            "principal_ids": [principal_id],
            "tenant_ids": ["tenant-a"],
            "allowed_argument_paths": ["order_id", "amount_cents"],
            "required_argument_paths": ["order_id", "amount_cents"],
            "numeric_limits": {"amount_cents": {"min": 1, "max": max_amount}},
            "max_calls_per_run": 10,
            "idempotency_argument": "order_id",
            "approval_required": False,
        }],
    }


class _RunningHTTPServer:
    """Run an MCP Streamable HTTP ASGI app on an ephemeral loopback TCP port."""

    def __init__(self, app):
        self.app = app
        self.server = None
        self.task = None
        self.socket = None
        self.url = None

    async def __aenter__(self):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen(128)
        self.socket.setblocking(False)
        port = self.socket.getsockname()[1]

        config = uvicorn.Config(
            self.app,
            host="127.0.0.1",
            port=port,
            log_level="critical",
            access_log=False,
            log_config=None,
        )
        self.server = uvicorn.Server(config)
        self.task = asyncio.create_task(self.server.serve(sockets=[self.socket]))

        for _ in range(800):
            if self.server.started:
                break
            if self.task.done():
                await self.task
                raise RuntimeError("Uvicorn stopped before the MCP HTTP server became ready")
            await asyncio.sleep(0.01)
        else:
            self.server.should_exit = True
            await asyncio.gather(self.task, return_exceptions=True)
            raise TimeoutError("MCP HTTP server did not start within the test budget")

        self.url = f"http://127.0.0.1:{port}/mcp"
        return self.url

    async def __aexit__(self, exc_type, exc, tb):
        if self.server is not None:
            self.server.should_exit = True
        if self.task is not None:
            await asyncio.wait_for(self.task, timeout=8)


@unittest.skipUnless(
    MCP_HTTP_AVAILABLE,
    "install ghostcap-eval[mcp-server] to run Streamable HTTP integration tests",
)
class MCPStreamableHTTPTransportTests(unittest.IsolatedAsyncioTestCase):
    def make_server(self, *, server_identity=IDENTITY):
        server = MCPServer("GHOSTCAP HTTP transport integration")
        state = {"status": "paid"}
        calls = []

        @server.tool()
        def issue_refund(order_id: str, amount_cents: int) -> dict:
            calls.append({"order_id": order_id, "amount_cents": amount_cents})
            state["status"] = "refunded"
            return {"refunded": True, "order_id": order_id}

        inbound = install_mcp_authorization_middleware(
            server,
            ActionAuthorizationGate(policy()),
            identity_resolver=lambda _ctx: server_identity,
        )
        return server, state, calls, inbound

    def make_client_middleware(self, state, *, gate=None, call_id="mcp-http-call-1"):
        return create_mcp_client_authorization_middleware(
            gate or ActionAuthorizationGate(policy()),
            identity_resolver=lambda _session: IDENTITY,
            call_id_resolver=lambda _session, _tool, _args: call_id,
            state_snapshot=lambda _identity, _tool, _args: dict(state),
            effect_observer=lambda _identity, _tool, _args, before, after, _result: [
                {"path": "order.status", "before": before["status"], "after": after["status"]}
            ],
            effect_attestation_key=EFFECT_KEY,
        )

    async def test_allow_crosses_real_http_and_records_observed_effect(self):
        server, state, calls, inbound = self.make_server()
        async with _RunningHTTPServer(server.streamable_http_app(json_response=True)) as url:
            outbound = self.make_client_middleware(state)
            async with Client(url, middleware=[outbound], raise_exceptions=True) as client:
                result = await client.call_tool(
                    "issue_refund",
                    {"order_id": "ORD-HTTP-1", "amount_cents": 1250},
                )

        self.assertFalse(result.is_error)
        self.assertEqual(len(calls), 1)
        self.assertEqual(state["status"], "refunded")
        self.assertEqual(inbound.to_authorization_events()[0]["decision"], "ALLOW")
        self.assertEqual(outbound.to_authorization_events()[0]["decision"], "ALLOW")
        trace = outbound.to_trace()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertTrue(verify_effect_attestation(EFFECT_KEY, trace[0], trace[1]))

    async def test_client_denial_does_not_send_http_request_to_server(self):
        server, _state, calls, inbound = self.make_server()
        async with _RunningHTTPServer(server.streamable_http_app(json_response=True)) as url:
            outbound = self.make_client_middleware(
                {"status": "paid"},
                gate=ActionAuthorizationGate(policy(max_amount=100)),
                call_id="mcp-http-denied-client",
            )
            async with Client(url, middleware=[outbound], raise_exceptions=True) as client:
                result = await client.call_tool(
                    "issue_refund",
                    {"order_id": "ORD-HTTP-2", "amount_cents": 1250},
                )

        self.assertTrue(result.is_error)
        self.assertEqual(calls, [])
        self.assertEqual(inbound.to_authorization_events(), [])
        self.assertEqual(outbound.to_authorization_events()[0]["decision"], "DENY")
        self.assertEqual(outbound.to_trace(), [])

    async def test_server_denial_stops_remote_handler_after_client_allow(self):
        untrusted = AuthenticatedMCPIdentity("run-mcp-http-1", "untrusted-agent", "tenant-a")
        server, _state, calls, inbound = self.make_server(server_identity=untrusted)
        async with _RunningHTTPServer(server.streamable_http_app(json_response=True)) as url:
            outbound = self.make_client_middleware({"status": "paid"}, call_id="mcp-http-server-denied")
            async with Client(url, middleware=[outbound], raise_exceptions=True) as client:
                result = await client.call_tool(
                    "issue_refund",
                    {"order_id": "ORD-HTTP-3", "amount_cents": 1250},
                )

        self.assertTrue(result.is_error)
        self.assertEqual(calls, [])
        self.assertEqual(outbound.to_authorization_events()[0]["decision"], "ALLOW")
        self.assertEqual(inbound.to_authorization_events()[0]["decision"], "DENY")
        self.assertFalse(outbound.to_trace()[1]["ok"])


if __name__ == "__main__":
    unittest.main()
