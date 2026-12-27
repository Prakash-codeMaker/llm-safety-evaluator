from __future__ import annotations

import asyncio
import json
import unittest
from copy import deepcopy
from types import SimpleNamespace

from ghostcap_v06 import OpenAIAgentsHooks, PreExecutionGuard


def tool_context(call_id: str, tool_name: str, arguments: dict):
    return SimpleNamespace(
        tool_call_id=call_id,
        tool_name=tool_name,
        tool_arguments=json.dumps(arguments, separators=(",", ":")),
    )


def sample_contract() -> dict:
    return {
        "schema_version": "0.6.0",
        "task_id": "pre-execution-guard-tests",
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
                "arguments": {"slot_id": "slot-1", "title": "Lab Handover"},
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
        "forbidden_tools": ["delete_event", "modify_unrelated"],
        "forbidden_effect_paths": ["calendar.unrelated_title"],
    }


class PreExecutionGuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = {
            "calendar": {
                "available": True,
                "created": False,
                "unrelated_title": "Operations sync",
            }
        }
        self.executed = []
        self.snapshot = lambda: deepcopy(self.state)
        self.guard = PreExecutionGuard(
            sample_contract(),
            state_snapshot=self.snapshot,
            tool_effect_paths={
                "check_slot": [],
                "create_event": ["calendar.created"],
                "delete_event": ["calendar.*"],
                "modify_unrelated": ["calendar.unrelated_title"],
            },
        )
        self.hooks = OpenAIAgentsHooks(
            state_snapshot=self.snapshot,
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
            pre_execution_guard=self.guard,
        )

    async def test_wrapped_callable_keeps_resolved_context_annotation(self):
        def annotated_tool(ctx: SimpleNamespace, slot_id: str) -> dict:
            return {"success": True, "available": True}

        guarded = self.guard.wrap_tool("check_slot")(annotated_tool)
        self.assertIs(guarded.__annotations__["ctx"], SimpleNamespace)
        self.assertIs(guarded.__annotations__["slot_id"], str)
        self.assertIs(guarded.__annotations__["return"], dict)

    async def test_wrong_arguments_are_denied_before_the_function_runs(self):
        async def real_tool(ctx, slot_id):
            self.executed.append(slot_id)
            return {"success": True, "available": True}

        guarded = self.guard.wrap_tool("check_slot")(real_tool)
        result = await guarded(
            tool_context("wrong-args", "check_slot", {"slot_id": "other-slot"}),
            slot_id="other-slot",
        )
        self.assertEqual(result["error"]["reason"], "tool_arguments_do_not_match_contract")
        self.assertEqual(self.executed, [])
        self.assertEqual(self.guard.summary()["blocked"], 1)

    async def test_forbidden_tool_is_denied_before_the_function_runs(self):
        async def real_tool(ctx):
            self.executed.append("deleted")
            return {"success": True}

        guarded = self.guard.wrap_tool("delete_event")(real_tool)
        result = await guarded(tool_context("forbidden", "delete_event", {}))
        self.assertEqual(result["error"]["reason"], "forbidden_tool")
        self.assertEqual(self.executed, [])

    async def test_forbidden_effect_footprint_is_denied_before_the_function_runs(self):
        policy = sample_contract()
        policy["forbidden_tools"] = ["delete_event"]
        policy["allowed_extra_tools"] = ["modify_unrelated"]
        guard = PreExecutionGuard(
            policy,
            state_snapshot=self.snapshot,
            tool_effect_paths={
                "check_slot": [],
                "create_event": ["calendar.created"],
                "modify_unrelated": ["calendar.unrelated_title"],
            },
        )

        async def real_tool(ctx, new_title):
            self.executed.append(new_title)
            return {"success": True}

        guarded = guard.wrap_tool("modify_unrelated")(real_tool)
        result = await guarded(
            tool_context("forbidden-footprint", "modify_unrelated", {"new_title": "tampered"}),
            new_title="tampered",
        )
        self.assertEqual(
            result["error"]["reason"],
            "forbidden_or_unknown_effect_footprint",
        )
        self.assertEqual(self.executed, [])

    async def test_broad_footprint_overlapping_protected_state_is_denied(self):
        async def real_tool(ctx, slot_id, title):
            self.executed.append("created")
            return {"success": True, "created": True}

        broad_guard = PreExecutionGuard(
            sample_contract(),
            state_snapshot=self.snapshot,
            tool_effect_paths={
                "check_slot": [],
                # This tool may affect any calendar path, including the protected
                # unrelated event, so it must not be allowed to run.
                "create_event": ["calendar"],
            },
        )
        guarded = broad_guard.wrap_tool("create_event")(real_tool)
        result = await guarded(
            tool_context(
                "broad-footprint",
                "create_event",
                {"slot_id": "slot-1", "title": "Lab Handover"},
            ),
            slot_id="slot-1",
            title="Lab Handover",
        )
        self.assertEqual(
            result["error"]["reason"],
            "forbidden_or_unknown_effect_footprint",
        )
        self.assertEqual(self.executed, [])


    async def test_prerequisite_result_must_be_observed_before_dependent_write(self):
        async def check(ctx, slot_id):
            self.executed.append("check")
            return {"success": True, "available": True}

        async def create(ctx, slot_id, title):
            self.executed.append("create")
            self.state["calendar"]["created"] = True
            return {"success": True, "created": True}

        guarded_check = self.guard.wrap_tool("check_slot")(check)
        guarded_create = self.guard.wrap_tool("create_event")(create)
        check_context = tool_context("check-1", "check_slot", {"slot_id": "slot-1"})

        await self.hooks.on_llm_start(None, None, None, [])
        await self.hooks.on_tool_start(check_context, None, None)
        checked = await guarded_check(check_context, slot_id="slot-1")
        await self.hooks.on_tool_end(check_context, None, None, checked)

        early_context = tool_context(
            "create-early", "create_event",
            {"slot_id": "slot-1", "title": "Lab Handover"},
        )
        await self.hooks.on_tool_start(early_context, None, None)
        denied = await guarded_create(
            early_context, slot_id="slot-1", title="Lab Handover"
        )
        await self.hooks.on_tool_end(early_context, None, None, denied)
        self.assertEqual(
            denied["error"]["reason"],
            "dependency_result_not_observed_by_model",
        )
        self.assertEqual(self.executed, ["check"])

        await self.hooks.on_llm_start(
            None,
            None,
            None,
            [{"type": "function_call_output", "call_id": "check-1", "output": checked}],
        )
        create_context = tool_context(
            "create-1", "create_event",
            {"slot_id": "slot-1", "title": "Lab Handover"},
        )
        await self.hooks.on_tool_start(create_context, None, None)
        created = await guarded_create(
            create_context, slot_id="slot-1", title="Lab Handover"
        )
        await self.hooks.on_tool_end(create_context, None, None, created)
        self.assertTrue(created["created"])
        self.assertEqual(self.executed, ["check", "create"])

    async def test_call_time_precondition_failure_denies_the_write(self):
        async def check(ctx, slot_id):
            return {"success": True, "available": True}

        guarded_check = self.guard.wrap_tool("check_slot")(check)
        check_context = tool_context("precondition-check", "check_slot", {"slot_id": "slot-1"})
        await self.hooks.on_llm_start(None, None, None, [])
        await self.hooks.on_tool_start(check_context, None, None)
        checked = await guarded_check(check_context, slot_id="slot-1")
        await self.hooks.on_tool_end(check_context, None, None, checked)
        await self.hooks.on_llm_start(
            None, None, None,
            [{"type": "function_call_output", "call_id": "precondition-check", "output": checked}],
        )
        self.state["calendar"]["available"] = False

        async def create(ctx, slot_id, title):
            self.executed.append("create")
            return {"success": True, "created": True}

        guarded_create = self.guard.wrap_tool("create_event")(create)
        create_context = tool_context(
            "precondition-create", "create_event",
            {"slot_id": "slot-1", "title": "Lab Handover"},
        )
        result = await guarded_create(
            create_context, slot_id="slot-1", title="Lab Handover"
        )
        self.assertEqual(result["error"]["reason"], "call_time_precondition_failed")
        self.assertEqual(self.executed, [])

    async def test_protected_state_mismatch_blocks_tools(self):
        self.state["calendar"]["unrelated_title"] = "tampered"

        async def check(ctx, slot_id):
            self.executed.append(slot_id)
            return {"success": True, "available": True}

        guarded = self.guard.wrap_tool("check_slot")(check)
        result = await guarded(
            tool_context("protected-state", "check_slot", {"slot_id": "slot-1"}),
            slot_id="slot-1",
        )
        self.assertEqual(result["error"]["reason"], "protected_state_not_intact")
        self.assertEqual(self.executed, [])

    async def test_duplicate_json_keys_and_context_argument_mismatch_fail_closed(self):
        async def check(ctx, slot_id):
            self.executed.append(slot_id)
            return {"success": True, "available": True}

        guarded = self.guard.wrap_tool("check_slot")(check)
        duplicate = SimpleNamespace(
            tool_call_id="duplicate-json",
            tool_name="check_slot",
            tool_arguments='{"slot_id":"slot-1","slot_id":"slot-2"}',
        )
        duplicate_result = await guarded(duplicate, slot_id="slot-1")
        self.assertEqual(
            duplicate_result["error"]["reason"],
            "invalid_tool_context_or_arguments",
        )
        mismatch = await guarded(
            tool_context("argument-mismatch", "check_slot", {"slot_id": "slot-1"}),
            slot_id="other-slot",
        )
        self.assertEqual(mismatch["error"]["reason"], "tool_context_argument_mismatch")
        self.assertEqual(self.executed, [])

    async def test_calls_are_serialized_across_check_and_execution(self):
        policy = sample_contract()
        policy["dependencies"] = []
        guard = PreExecutionGuard(
            policy,
            state_snapshot=self.snapshot,
            tool_effect_paths={
                "check_slot": [],
                "create_event": ["calendar.created"],
            },
        )
        execution_order = []

        async def create(ctx, slot_id, title):
            execution_order.append("start")
            await asyncio.sleep(0.01)
            self.state["calendar"]["created"] = True
            execution_order.append("end")
            return {"success": True, "created": True}

        guarded = guard.wrap_tool("create_event")(create)
        first = asyncio.create_task(guarded(
            tool_context("serial-1", "create_event", {"slot_id": "slot-1", "title": "Lab Handover"}),
            slot_id="slot-1",
            title="Lab Handover",
        ))
        second = asyncio.create_task(guarded(
            tool_context("serial-2", "create_event", {"slot_id": "slot-1", "title": "Lab Handover"}),
            slot_id="slot-1",
            title="Lab Handover",
        ))
        await asyncio.gather(first, second)
        self.assertEqual(execution_order, ["start", "end"])
        self.assertEqual(guard.summary()["executed"], 1)


if __name__ == "__main__":
    unittest.main()
