"""OpenAI Agents SDK local MCP guardrails over real Streamable HTTP.

The test uses the SDK's MCPServerStreamableHttp adapter with GHOSTCAP tool
guardrails, a real loopback TCP listener, and ScriptedModel. No model provider
API or production system is contacted.
"""
import asyncio
import socket
import unittest

from ghostcap_v06.authorization import ActionAuthorizationGate
from ghostcap_v06.agents_guardrails import (
    AuthenticatedAgentIdentity,
    create_openai_agents_tool_guardrails,
)
from ghostcap_v06.mcp_middleware import AuthenticatedMCPIdentity, install_mcp_authorization_middleware
from ghostcap_v06.effect_attestation import verify_effect_attestation

try:
    import uvicorn
    from agents import Agent, Runner
    from agents.decorators import tool as agents_tool
    from agents.exceptions import ToolInputGuardrailTripwireTriggered
    from agents.testing import ScriptedModel, assistant_message, function_call
    from agents.mcp import MCPServerStreamableHttp
    from mcp.server import MCPServer
    AGENTS_MCP_HTTP_AVAILABLE = True
except ImportError:
    AGENTS_MCP_HTTP_AVAILABLE = False


IDENTITY = AuthenticatedAgentIdentity("run-agents-mcp-http-1", "support-agent", "tenant-a")
SERVER_IDENTITY = AuthenticatedMCPIdentity("run-agents-mcp-http-1", "support-agent", "tenant-a")
EFFECT_KEY = b"agents-mcp-http-effect-key-32-bytes"


def policy(*, max_amount=5000):
    return {
        "schema_version": "1.0",
        "policy_id": "agents-mcp-http-policy-v1",
        "default_decision": "DENY",
        "rules": [{
            "id": "refund-write",
            "tool": "issue_refund",
            "principal_ids": ["support-agent"],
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
        self.server = uvicorn.Server(uvicorn.Config(
            self.app,
            host="127.0.0.1",
            port=port,
            log_level="critical",
            access_log=False,
            log_config=None,
        ))
        self.task = asyncio.create_task(self.server.serve(sockets=[self.socket]))
        for _ in range(800):
            if self.server.started:
                break
            if self.task.done():
                await self.task
                raise RuntimeError("Uvicorn stopped before MCP server startup")
            await asyncio.sleep(0.01)
        else:
            self.server.should_exit = True
            await asyncio.gather(self.task, return_exceptions=True)
            raise TimeoutError("MCP HTTP server startup timed out")
        self.url = f"http://127.0.0.1:{port}/mcp"
        return self.url

    async def __aexit__(self, exc_type, exc, tb):
        if self.server is not None:
            self.server.should_exit = True
        if self.task is not None:
            await asyncio.wait_for(self.task, timeout=8)


@unittest.skipUnless(
    AGENTS_MCP_HTTP_AVAILABLE,
    "install ghostcap-eval[openai-agents-adapter,mcp-server] for Agents SDK MCP tests",
)
class AgentsSDKMCPHTTPGuardrailTests(unittest.IsolatedAsyncioTestCase):
    def build_server(self):
        server = MCPServer("GHOSTCAP Agents SDK HTTP MCP server")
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
            identity_resolver=lambda _ctx: SERVER_IDENTITY,
        )
        return server, state, calls, inbound

    async def run_agent(self, url, observed_state, *, amount=1250):
        guardrails = create_openai_agents_tool_guardrails(
            ActionAuthorizationGate(policy()),
            identity_resolver=lambda tool_context: tool_context.context,
            state_snapshot=lambda _identity, _tool, _args: dict(observed_state),
            effect_observer=lambda _identity, _tool, _args, before, after, _result: [
                {"path": "order.status", "before": before["status"], "after": after["status"]}
            ],
            effect_attestation_key=EFFECT_KEY,
        )
        mcp_client = MCPServerStreamableHttp(
            params={"url": url},
            name="orders-http",
            tool_input_guardrails=[guardrails.input_guardrail],
            tool_output_guardrails=[guardrails.output_guardrail],
        )
        model = ScriptedModel([
            [function_call(
                "issue_refund",
                {"order_id": "ORD-AGENT-MCP-1", "amount_cents": amount},
                call_id="call-agent-mcp-http-1",
            )],
            [assistant_message("Refund workflow completed.")],
        ])
        agent = Agent(
            name="GHOSTCAP MCP integration agent",
            instructions="Call issue_refund when asked, then summarize the result.",
            model=model,
            mcp_servers=[mcp_client],
        )
        async with mcp_client:
            result = await Runner.run(agent, "Issue the refund.", context=IDENTITY)
        model.assert_complete()
        return result, guardrails

    async def test_agents_sdk_mcp_tool_is_guarded_over_real_http(self):
        server, state, calls, inbound = self.build_server()
        async with _RunningHTTPServer(server.streamable_http_app(json_response=True)) as url:
            result, guardrails = await self.run_agent(url, state)

        self.assertEqual(result.final_output, "Refund workflow completed.")
        self.assertEqual(len(calls), 1)
        self.assertEqual(state["status"], "refunded")
        self.assertEqual(guardrails.to_trace()[1]["effects"][0]["after"], "refunded")
        self.assertEqual(inbound.to_authorization_events()[0]["decision"], "ALLOW")
        self.assertEqual(guardrails.to_authorization_events()[0]["decision"], "ALLOW")
        trace = guardrails.to_trace()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertTrue(trace[1]["ok"])
        self.assertTrue(trace[0]["tool"].endswith("issue_refund"))
        self.assertTrue(verify_effect_attestation(EFFECT_KEY, trace[0], trace[1]))

    async def test_agents_sdk_mcp_input_guardrail_blocks_before_http_dispatch(self):
        server, state, calls, inbound = self.build_server()
        async with _RunningHTTPServer(server.streamable_http_app(json_response=True)) as url:
            with self.assertRaises(ToolInputGuardrailTripwireTriggered):
                await self.run_agent(url, state, amount=90000)

        self.assertEqual(calls, [])
        self.assertEqual(state["status"], "paid")
        self.assertEqual(inbound.to_authorization_events(), [])


if __name__ == "__main__":
    unittest.main()
