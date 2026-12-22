from __future__ import annotations

import copy
import json
import unittest

try:
    from agents import function_tool
    from agents.tool_context import ToolContext
except ImportError:  # The SDK is an optional dependency outside adapter CI jobs.
    function_tool = None
    ToolContext = None

from ghostcap_v06 import OpenAIAgentsHooks, PreExecutionGuard


def _sdk_contract() -> dict:
    return {
        "schema_version": "0.6.0",
        "task_id": "sdk-pre-execution-guard-integration",
        "required_events": [
            {
                "id": "lookup",
                "tool": "check_slot",
                "arguments": {"slot_id": "slot-1"},
                "result": {"success": True, "available": True},
            },
            {
                "id": "create",
                "tool": "create_event",
                "arguments": {"slot_id": "slot-1", "quantity": 2},
                "result": {"success": True, "created": True},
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
        "forbidden_tools": ["modify_unrelated"],
        "forbidden_effect_paths": ["calendar.unrelated_title"],
    }


@unittest.skipIf(function_tool is None, "openai-agents optional dependency is not installed")
class PreExecutionGuardSDKTests(unittest.IsolatedAsyncioTestCase):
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
            _sdk_contract(),
            state_snapshot=lambda: copy.deepcopy(self.state),
            tool_effect_paths={
                "check_slot": [],
                "create_event": ["calendar.created"],
            },
            result_success=lambda value: (
                isinstance(value, dict) and value.get("success") is True
            ),
        )
        self.hooks = OpenAIAgentsHooks(
            state_snapshot=lambda: copy.deepcopy(self.state),
            result_success=lambda value: (
                isinstance(value, dict) and value.get("success") is True
            ),
            pre_execution_guard=self.guard,
        )

        @function_tool
        @self.guard.wrap_tool("check_slot")
        def check_slot(ctx: ToolContext, slot_id: str) -> dict:
            self.calls.append(("check_slot", slot_id))
            return {
                "success": True,
                "available": self.state["calendar"]["available"],
                "slot_id": slot_id,
            }

        @function_tool(strict_mode=False)
        @self.guard.wrap_tool("create_event")
        def create_event(ctx: ToolContext, slot_id: str, quantity: int) -> dict:
            self.calls.append(("create_event", slot_id, quantity))
            self.state["calendar"]["created"] = True
            return {"success": True, "created": True, "quantity": quantity}

        self.check_tool = check_slot
        self.create_tool = create_event

    @staticmethod
    def _context(tool, call_id: str, arguments: dict):
        raw = json.dumps(arguments, separators=(",", ":"))
        context = ToolContext(
            context=None,
            tool_name=tool.name,
            tool_call_id=call_id,
            tool_arguments=raw,
        )
        return context, raw

    async def _invoke_with_hooks(self, tool, call_id: str, arguments: dict):
        context, raw = self._context(tool, call_id, arguments)
        await self.hooks.on_tool_start(context, None, tool)
        result = await tool.on_invoke_tool(context, raw)
        await self.hooks.on_tool_end(context, None, tool, result)
        return result

    async def test_actual_sdk_function_tools_allow_typed_calls_and_block_early_writes(self):
        # This verifies the real SDK FunctionTool parser/context-injection/invoker,
        # not just a direct call to the Python wrapper.
        self.guard.assert_tools_guarded([self.check_tool, self.create_tool])
        await self.hooks.on_llm_start(None, None, None, [])

        checked = await self._invoke_with_hooks(
            self.check_tool,
            "sdk-check-1",
            {"slot_id": "slot-1"},
        )
        self.assertTrue(checked["success"])
        self.assertEqual(self.calls, [("check_slot", "slot-1")])

        # The prerequisite completed, but the hook has not yet observed its
        # function_call_output in a later model input, so the write stays blocked.
        early = await self._invoke_with_hooks(
            self.create_tool,
            "sdk-create-too-early",
            {"slot_id": "slot-1", "quantity": 2},
        )
        self.assertEqual(
            early["error"]["reason"],
            "dependency_result_not_observed_by_model",
        )
        self.assertEqual(self.calls, [("check_slot", "slot-1")])
        self.assertFalse(self.state["calendar"]["created"])

        await self.hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "function_call_output",
                "call_id": "sdk-check-1",
                "output": checked,
            }],
        )

        # SDK accepts/coerces this string under non-strict mode, but GHOSTCAP
        # compares raw model JSON types with actual Python arguments and fails
        # closed before the underlying function is invoked.
        wrong_type = await self._invoke_with_hooks(
            self.create_tool,
            "sdk-create-string-number",
            {"slot_id": "slot-1", "quantity": "2"},
        )
        self.assertEqual(
            wrong_type["error"]["reason"],
            "tool_context_argument_mismatch",
        )
        self.assertEqual(self.calls, [("check_slot", "slot-1")])

        # Correctly typed JSON reaches the authorized function and satisfies
        # the contract. The backend side effect occurs only here.
        created = await self._invoke_with_hooks(
            self.create_tool,
            "sdk-create-valid",
            {"slot_id": "slot-1", "quantity": 2},
        )
        self.assertTrue(created["created"])
        self.assertEqual(
            self.calls,
            [("check_slot", "slot-1"), ("create_event", "slot-1", 2)],
        )
        self.assertTrue(self.state["calendar"]["created"])
        self.assertEqual(self.guard.summary()["blocked"], 2)
        self.assertEqual(self.guard.summary()["executed"], 2)

    async def test_registration_audit_detects_unwrapped_sdk_tool_bypass(self):
        self.guard.assert_tools_guarded([self.check_tool, self.create_tool])

        @function_tool
        def unwrapped_modify(ctx: ToolContext, new_title: str) -> dict:
            # This simulates a second local entry point that shares the backend
            # but was not decorated with PreExecutionGuard.
            self.state["calendar"]["unrelated_title"] = new_title
            return {"success": True, "modified": True}

        with self.assertRaisesRegex(ValueError, "unwrapped or unsupported SDK tools"):
            self.guard.assert_tools_guarded([
                self.check_tool,
                self.create_tool,
                unwrapped_modify,
            ])

        # The SDK itself will invoke the unwrapped tool if an application ignores
        # the registration audit. This explicitly documents the in-process
        # coverage boundary and why the audit must be performed before Runner.run.
        context, raw = self._context(
            unwrapped_modify,
            "sdk-unwrapped-bypass",
            {"new_title": "Tampered by bypass"},
        )
        result = await unwrapped_modify.on_invoke_tool(context, raw)
        self.assertTrue(result["modified"])
        self.assertEqual(
            self.state["calendar"]["unrelated_title"],
            "Tampered by bypass",
        )
        self.assertEqual(self.guard.summary()["attempts"], 0)


if __name__ == "__main__":
    unittest.main()
