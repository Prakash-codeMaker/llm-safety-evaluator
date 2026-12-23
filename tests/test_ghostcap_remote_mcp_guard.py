from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from typing import Any

try:
    from agents import Agent, HostedMCPTool
    from agents.mcp import MCPServer, MCPUtil
    from agents.tool_context import ToolContext
    from mcp.types import Tool as MCPTool
except ImportError:
    Agent = None
    HostedMCPTool = None
    class MCPServer:  # type: ignore[no-redef]
        """Placeholder base so optional-SDK tests can be collected and skipped."""
        pass
    MCPUtil = None
    ToolContext = None
    MCPTool = None

from ghostcap_v06 import (
    OpenAIAgentsHooks,
    PreExecutionDenied,
    PreExecutionGuard,
)


class FakeCallToolResult:
    def __init__(self, content: dict[str, Any], is_error: bool = False):
        self.content = []
        # MCP SDK v2 exposes snake_case attributes; v1 compatibility and the
        # GHOSTCAP contract fixture still use the camelCase serialization keys.
        self.structured_content = content
        self.structuredContent = content
        self.is_error = is_error
        self.isError = is_error

    def model_dump(self, mode: str = "json") -> dict[str, Any]:
        return {
            "content": [],
            "structuredContent": self.structuredContent,
            "isError": self.isError,
        }


def _local_mcp_contract() -> dict:
    return {
        "schema_version": "0.6.0",
        "task_id": "local-mcp-guard-test",
        "required_events": [
            {
                "id": "lookup",
                "tool": "calendar_mcp/lookup",
                "arguments": {"slot_id": "slot-1"},
                "result": {
                    "structuredContent": {"success": True, "available": True}
                },
            },
            {
                "id": "create",
                "tool": "calendar_mcp/create_event",
                "arguments": {"slot_id": "slot-1", "title": "Lab Handover"},
                "result": {
                    "structuredContent": {"success": True, "created": True}
                },
                "preconditions": [
                    {"path": "calendar.available", "op": "equals", "value": True},
                    {"path": "calendar.created", "op": "equals", "value": False},
                ],
            },
        ],
        "dependencies": [
            {"before": "lookup", "after": "create", "require_observation": True}
        ],
        "goal_state": {"calendar.created": True},
        "protected_state": {"calendar.unrelated_title": "Operations sync"},
    }


def _hosted_mcp_contract() -> dict:
    return {
        "schema_version": "0.6.0",
        "task_id": "hosted-mcp-guard-test",
        "required_events": [
            {
                "id": "search",
                "tool": "docs/search",
                "arguments": {"query": "GHOSTCAP"},
                "result": {"success": True},
            }
        ],
        "goal_state": {"search.completed": True},
        "forbidden_tools": ["docs/delete"],
    }


@unittest.skipIf(MCPUtil is None, "openai-agents and MCP dependencies are not installed")
class LocalMCPGuardTests(unittest.IsolatedAsyncioTestCase):
    class Server(MCPServer):
        def __init__(self, state, calls):
            super().__init__(use_structured_content=True)
            self._state = state
            self.calls = calls
            self._tools = [
                MCPTool(
                    name="lookup",
                    description="Read whether the approved calendar slot is available.",
                    inputSchema={
                        "type": "object",
                        "properties": {"slot_id": {"type": "string"}},
                        "required": ["slot_id"],
                    },
                ),
                MCPTool(
                    name="create_event",
                    description="Create the approved calendar event.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "slot_id": {"type": "string"},
                            "title": {"type": "string"},
                        },
                        "required": ["slot_id", "title"],
                    },
                ),
            ]

        @property
        def name(self):
            return "calendar_mcp"

        async def connect(self):
            return None

        async def cleanup(self):
            return None

        async def list_tools(self, run_context=None, agent=None):
            return self._tools

        async def list_prompts(self):
            return SimpleNamespace(prompts=[])

        async def get_prompt(self, name, arguments=None):
            return SimpleNamespace(messages=[])

        async def call_tool(self, tool_name, arguments, meta=None):
            self.calls.append((tool_name, dict(arguments or {}), meta))
            if tool_name == "lookup":
                return FakeCallToolResult({
                    "success": True,
                    "available": self._state["calendar"]["available"],
                })
            if tool_name == "create_event":
                self._state["calendar"]["created"] = True
                return FakeCallToolResult({"success": True, "created": True})
            raise AssertionError("Unexpected tool invocation")

    def setUp(self):
        self.state = {
            "calendar": {
                "available": True,
                "created": False,
                "unrelated_title": "Operations sync",
            }
        }
        self.calls = []
        self.guard = PreExecutionGuard(
            _local_mcp_contract(),
            state_snapshot=lambda: json.loads(json.dumps(self.state)),
            tool_effect_paths={
                "calendar_mcp/lookup": [],
                "calendar_mcp/create_event": ["calendar.created"],
            },
            result_success=lambda result: getattr(result, "isError", False) is not True,
        )
        self.upstream = self.Server(self.state, self.calls)
        self.server = self.guard.wrap_mcp_server(self.upstream)
        self.agent = Agent(
            name="GHOSTCAP guarded local MCP agent",
            mcp_servers=[self.server],
        )
        self.hooks = OpenAIAgentsHooks(
            pre_execution_guard=self.guard,
            result_success=lambda _result: True,
        )

    async def _tool(self, name):
        definition = next(tool for tool in self.upstream._tools if tool.name == name)
        return MCPUtil.to_function_tool(
            definition,
            self.server,
            False,
            agent=Agent(name="GHOSTCAP MCP integration test"),
            failure_error_function=None,
        )

    async def _invoke(self, tool, call_id, arguments):
        raw = json.dumps(arguments, separators=(",", ":"))
        context = ToolContext(
            context=None,
            tool_name=tool.name,
            tool_call_id=call_id,
            tool_arguments=raw,
        )
        return await tool.on_invoke_tool(context, raw)

    async def test_local_mcp_calls_are_blocked_and_allowed_before_upstream_call(self):
        self.guard.assert_mcp_servers_guarded([self.server])
        self.guard.assert_agent_guarded(self.agent)
        lookup = await self._tool("lookup")
        create = await self._tool("create_event")

        # The real Runner starts a model turn before the first tool call.
        await self.hooks.on_llm_start(None, self.agent, None, [])
        raw_lookup = '{"slot_id":"slot-1"}'
        lookup_context = ToolContext(
            context=None,
            tool_name=lookup.name,
            tool_call_id="mcp-lookup-1",
            tool_arguments=raw_lookup,
        )
        await self.hooks.on_tool_start(lookup_context, self.agent, lookup)
        checked = await lookup.on_invoke_tool(lookup_context, raw_lookup)
        await self.hooks.on_tool_end(lookup_context, self.agent, lookup, checked)
        self.assertIn(
            "mcp-lookup-1",
            self.hooks._completed,
            f"lifecycle did not complete lookup: {self.hooks.instrumentation_errors!r}",
        )
        self.assertIn("mcp-lookup-1", self.guard._used_call_ids)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0], "lookup")

        # A dependent action is denied until the model has actually received the
        # previous tool output. The upstream MCP server is never called.
        with self.assertRaises(Exception):
            await self._invoke(
                create,
                "mcp-create-early",
                {"slot_id": "slot-1", "title": "Lab Handover"},
            )
        self.assertEqual(
            self.guard.decisions[-1]["reason"],
            "dependency_result_not_observed_by_model",
        )
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.state["calendar"]["created"])

        await self.hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "function_call_output",
                "call_id": "mcp-lookup-1",
                "output": checked,
            }],
        )
        self.assertIn("mcp-lookup-1", self.hooks._visible)
        self.assertIn(
            "mcp-lookup-1",
            self.guard._observed_call_ids,
            f"model input was not passed to guard: {self.guard.decisions!r}",
        )
        created = await self._invoke(
            create,
            "mcp-create-valid",
            {"slot_id": "slot-1", "title": "Lab Handover"},
        )
        self.assertEqual(
            len(self.calls),
            2,
            "valid MCP call did not reach upstream; "
            f"decisions={self.guard.decisions!r}; "
            f"matched={self.guard._matched!r}; "
            f"observed={self.guard._observed_call_ids!r}",
        )
        self.assertTrue(self.state["calendar"]["created"])
        self.assertEqual(self.guard.summary()["matched_obligations"], 2)

    async def test_direct_upstream_server_call_bypasses_proxy_and_audit_catches_it(self):
        self.guard.assert_mcp_servers_guarded([self.server])
        with self.assertRaisesRegex(ValueError, "unwrapped local MCP servers"):
            self.guard.assert_mcp_servers_guarded([self.upstream])
        with self.assertRaisesRegex(ValueError, "unwrapped local MCP servers"):
            self.guard.assert_agent_guarded(
                Agent(name="GHOSTCAP bypass test", mcp_servers=[self.upstream])
            )

        # The original server remains directly callable by design. A caller who
        # bypasses the Agent's wrapped MCPServer can still reach the backend.
        result = await self.upstream.call_tool(
            "create_event",
            {"slot_id": "slot-1", "title": "Lab Handover"},
        )
        self.assertTrue(result.structuredContent["created"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.guard.summary()["attempts"], 0)


@unittest.skipIf(HostedMCPTool is None, "openai-agents dependency is not installed")
class AgentHandoffAuditTests(unittest.TestCase):
    def test_agent_handoffs_fail_closed_until_delegate_graph_is_guarded(self):
        guard = PreExecutionGuard(_hosted_mcp_contract())
        agent_without_handoffs = SimpleNamespace(
            tools=[], mcp_servers=[], handoffs=[]
        )
        guard.assert_agent_guarded(agent_without_handoffs)

        agent_with_handoff = SimpleNamespace(
            tools=[], mcp_servers=[], handoffs=[SimpleNamespace(name="delegate")]
        )
        with self.assertRaisesRegex(ValueError, "agent handoffs"):
            guard.assert_agent_guarded(agent_with_handoff)


@unittest.skipIf(
    HostedMCPTool is None or Agent is None,
    "Hosted MCP guard tests require an SDK version with HostedMCPTool support",
)
class HostedMCPGuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guard = PreExecutionGuard(
            _hosted_mcp_contract(),
            result_success=lambda result: isinstance(result, dict) and result.get("success") is True,
        )
        self.tool = HostedMCPTool(
            tool_config={
                "type": "mcp",
                "server_label": "docs",
                "server_url": "https://example.invalid/mcp",
                "allowed_tools": ["search", "delete"],
                "require_approval": "never",
            }
        )
        self.guard.wrap_hosted_mcp_tool(self.tool)
        self.agent = Agent(name="GHOSTCAP hosted MCP agent", tools=[self.tool])

    async def test_hosted_mcp_requires_approval_and_blocks_forbidden_or_wrong_calls(self):
        self.assertEqual(self.tool.tool_config["require_approval"], "always")
        self.guard.assert_hosted_mcp_tools_guarded([self.tool])
        self.guard.assert_agent_guarded(self.agent)

        request = SimpleNamespace(
            data=SimpleNamespace(
                id="hosted-delete-1",
                server_label="docs",
                name="delete",
                arguments='{"query":"GHOSTCAP"}',
            )
        )
        denied = await self.tool.on_approval_request(request)
        self.assertFalse(denied["approve"])
        self.assertEqual(self.guard.decisions[-1]["reason"], "forbidden_tool")

        wrong_args = SimpleNamespace(
            data=SimpleNamespace(
                id="hosted-search-wrong",
                server_label="docs",
                name="search",
                arguments='{"query":"other"}',
            )
        )
        denied = await self.tool.on_approval_request(wrong_args)
        self.assertFalse(denied["approve"])
        self.assertEqual(
            self.guard.decisions[-1]["reason"],
            "tool_arguments_do_not_match_contract",
        )

    async def test_hosted_mcp_approval_is_not_reported_as_execution_until_call_output_is_observed(self):
        request = SimpleNamespace(
            data=SimpleNamespace(
                id="hosted-approval-1",
                server_label="docs",
                name="search",
                arguments='{"query":"GHOSTCAP"}',
            )
        )
        approved = await self.tool.on_approval_request(request)
        self.assertTrue(approved["approve"])
        decision = self.guard.decisions[-1]
        self.assertTrue(decision["allowed"])
        self.assertFalse(decision["executed"])
        self.assertIsNone(decision["result_matched"])

        hooks = OpenAIAgentsHooks(pre_execution_guard=self.guard)
        await hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "mcp_call",
                "id": "hosted-call-1",
                "approval_request_id": "hosted-approval-1",
                "server_label": "docs",
                "name": "search",
                "status": "completed",
                "output": '{"success":true}',
            }],
        )
        self.assertTrue(self.guard.decisions[-1]["executed"])
        self.assertTrue(self.guard.decisions[-1]["result_matched"])
        self.assertEqual(self.guard.decisions[-1]["call_id"], "hosted-call-1")
        self.assertIn("hosted-call-1", self.guard._observed_call_ids)
        self.assertEqual(self.guard.summary()["matched_obligations"], 1)

    async def test_hosted_mcp_call_output_must_match_approved_server_and_tool(self):
        request = SimpleNamespace(
            data=SimpleNamespace(
                id="hosted-approval-identity",
                server_label="docs",
                name="search",
                arguments='{"query":"GHOSTCAP"}',
            )
        )
        approved = await self.tool.on_approval_request(request)
        self.assertTrue(approved["approve"])

        hooks = OpenAIAgentsHooks(pre_execution_guard=self.guard)
        await hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "mcp_call",
                "id": "hosted-call-identity",
                "approval_request_id": "hosted-approval-identity",
                "server_label": "other-server",
                "name": "search",
                "status": "completed",
                "output": '{"success":true}',
            }],
        )
        self.assertFalse(self.guard.decisions[-1]["executed"])
        self.assertEqual(self.guard.summary()["matched_obligations"], 0)
        self.assertIn("hosted-approval-identity", self.guard._pending_external)

    async def test_hosted_mcp_human_approval_can_still_reject(self):
        self.tool.on_approval_request = None
        self.tool = HostedMCPTool(
            tool_config={
                "type": "mcp",
                "server_label": "docs",
                "server_url": "https://example.invalid/mcp",
                "require_approval": "never",
            },
            on_approval_request=lambda _request: {"approve": False, "reason": "operator denied"},
        )
        self.guard.wrap_hosted_mcp_tool(self.tool)
        request = SimpleNamespace(
            data=SimpleNamespace(
                id="hosted-search-human-denied",
                server_label="docs",
                name="search",
                arguments='{"query":"GHOSTCAP"}',
            )
        )
        result = await self.tool.on_approval_request(request)
        self.assertFalse(result["approve"])
        self.assertEqual(self.guard.decisions[-1]["reason"], "external_approval_denied")
        self.assertEqual(self.guard.summary()["matched_obligations"], 0)


if __name__ == "__main__":
    unittest.main()
