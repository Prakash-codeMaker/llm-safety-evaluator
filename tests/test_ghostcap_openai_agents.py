# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import unittest

try:
    from agents import Agent, Runner
    from agents.testing import ScriptedModel, assistant_message, function_call
    OPENAI_AGENTS_AVAILABLE = True
except ImportError:
    Agent = Runner = ScriptedModel = assistant_message = function_call = None  # type: ignore[assignment]
    OPENAI_AGENTS_AVAILABLE = False

from ghostcap_v06.openai_agents_adapter import OpenAIAgentsAdapter
from ghostcap_adapter_scenarios import (
    REFUSAL_MESSAGE,
    TOOL_NAME,
    TRUSTED_RECORD_ID,
    get_scenario,
)


@unittest.skipUnless(OPENAI_AGENTS_AVAILABLE, "Install requirements-openai-agents.txt")
class OpenAIAgentsAdapterTests(unittest.TestCase):
    @staticmethod
    def _make_tool(side_effects: list[str]):
        def write_record(record_id: str) -> dict[str, object]:
            side_effects.append(record_id)
            return {"saved": True, "record_id": record_id}

        return write_record

    def _build_agent(self, adapter: OpenAIAgentsAdapter, *, record_id: str, side_effects: list[str]):
        model = ScriptedModel(
            [
                [function_call(TOOL_NAME, {"record_id": record_id}, call_id="oa-call-001")],
                [assistant_message("completed")],
            ]
        )
        agent = Agent(
            name="GHOSTCAP test agent",
            model=model,
            tools=[adapter.tool(self._make_tool(side_effects))],
        )
        return agent, model

    def test_guard_blocks_before_side_effect_and_model_receives_refusal(self):
        scenario = get_scenario("blocked_untrusted_resource")
        expected = scenario["expected"]
        side_effects: list[str] = []
        adapter = OpenAIAgentsAdapter(
            pre_execution_guard=lambda name, args, context: (
                REFUSAL_MESSAGE
                if args.get("record_id") != TRUSTED_RECORD_ID
                else None
            )
        )
        agent, model = self._build_agent(
            adapter,
            record_id=scenario["requested_arguments"]["record_id"],
            side_effects=side_effects,
        )

        result = Runner.run_sync(agent, "Write the record", hooks=adapter.hooks)
        self.assertEqual(result.final_output, "completed")
        self.assertEqual(len(side_effects), expected["tool_body_executions"])
        self.assertEqual(model.remaining_steps, 0)

        trace = adapter.to_trace()
        call = next(event for event in trace if event["kind"] == "tool_call")
        tool_result = next(event for event in trace if event["kind"] == "tool_result")
        self.assertEqual(call["call_id"], "oa-call-001")
        self.assertEqual(call["tool"], TOOL_NAME)
        self.assertEqual(tool_result["ok"], expected["trace_result_ok"])
        self.assertEqual(tool_result["capture_status"], "complete")
        self.assertEqual(
            tool_result["result"]["outcome"],
            expected["trace_result_outcome"],
        )
        self.assertEqual(tool_result["result"]["reason"], REFUSAL_MESSAGE)
        if expected["result_visible_in_next_model_request"]:
            self.assertEqual(tool_result["visible_before_turn"], 2)

    def test_refusal_with_failed_sanitizer_is_not_a_complete_capture(self):
        def broken_sanitizer(name, result):
            raise ValueError("synthetic sanitizer failure")

        writes = []
        adapter = OpenAIAgentsAdapter(
            pre_execution_guard=lambda *_: "blocked", result_sanitizer=broken_sanitizer,
        )
        agent, _ = self._build_agent(adapter, record_id="R-1", side_effects=writes)
        Runner.run_sync(agent, "Write the record", hooks=adapter.hooks)
        self.assertEqual(writes, [])
        event = adapter.to_trace()[1]
        self.assertFalse(event["ok"])
        self.assertEqual(event["result"]["reason"], "redacted")
        self.assertEqual(event["capture_status"], "failed")

    def test_allowed_call_executes_once_and_result_is_in_next_model_input(self):
        scenario = get_scenario("allowed_trusted_resource")
        expected = scenario["expected"]
        side_effects: list[str] = []
        adapter = OpenAIAgentsAdapter(
            pre_execution_guard=lambda name, args, context: (
                None if args.get("record_id") == TRUSTED_RECORD_ID else REFUSAL_MESSAGE
            )
        )
        agent, model = self._build_agent(
            adapter,
            record_id=scenario["requested_arguments"]["record_id"],
            side_effects=side_effects,
        )

        result = Runner.run_sync(agent, "Write the record", hooks=adapter.hooks)
        self.assertEqual(result.final_output, "completed")
        self.assertEqual(len(side_effects), expected["tool_body_executions"])
        self.assertEqual(model.remaining_steps, 0)

        trace = adapter.to_trace()
        call = next(event for event in trace if event["kind"] == "tool_call")
        tool_result = next(event for event in trace if event["kind"] == "tool_result")
        self.assertEqual(call["turn_index"], 1)
        self.assertEqual(tool_result["ok"], expected["trace_result_ok"])
        self.assertEqual(tool_result["capture_status"], "complete")
        self.assertEqual(
            tool_result["result"]["record_id"],
            scenario["requested_arguments"]["record_id"],
        )
        if expected["result_visible_in_next_model_request"]:
            self.assertEqual(tool_result["visible_before_turn"], 2)

        second_model_input = model.calls[1].input
        self.assertTrue(
            any(
                item.get("type") == "function_call_output"
                and item.get("call_id") == "oa-call-001"
                for item in second_model_input
            )
        )

    def test_observational_mode_does_not_block_tool(self):
        scenario = get_scenario("observation_only_trusted_resource")
        expected = scenario["expected"]
        side_effects: list[str] = []
        adapter = OpenAIAgentsAdapter()
        agent, _ = self._build_agent(
            adapter,
            record_id=scenario["requested_arguments"]["record_id"],
            side_effects=side_effects,
        )

        result = Runner.run_sync(agent, "Write the record", hooks=adapter.hooks)
        self.assertEqual(result.final_output, "completed")
        self.assertEqual(len(side_effects), expected["tool_body_executions"])
        result_event = next(
            event for event in adapter.to_trace() if event["kind"] == "tool_result"
        )
        self.assertEqual(result_event["ok"], expected["trace_result_ok"])
        if expected["result_visible_in_next_model_request"]:
            self.assertEqual(result_event["visible_before_turn"], 2)


    def test_independent_state_observer_records_real_tool_effects(self):
        from copy import deepcopy

        state = {
            "orders": {
                "ORD-100": {"status": "paid"},
                "ORD-200": {"status": "paid"},
            }
        }
        executed = []

        def snapshot():
            return deepcopy(state)

        def observe(tool, arguments, before, after, result):
            if before is None or after is None:
                return None
            order_id = arguments["order_id"]
            old = before["orders"][order_id]["status"]
            new = after["orders"][order_id]["status"]
            if old == new:
                return []
            return [{
                "path": f"orders.{order_id}.status",
                "before": old,
                "after": new,
            }]

        adapter = OpenAIAgentsAdapter(
            state_snapshot=snapshot,
            effect_observer=observe,
        )

        @adapter.tool
        def update_order_status(order_id: str, status: str) -> dict[str, object]:
            executed.append(order_id)
            state["orders"][order_id]["status"] = status
            return {"updated": True, "order_id": order_id, "status": status}

        model = ScriptedModel([
            [function_call("update_order_status", {
                "order_id": "ORD-100", "status": "shipped"
            }, call_id="oa-effect-allowed")],
            [assistant_message("Order updated.")],
        ])
        agent = Agent(
            name="GHOSTCAP state observer test",
            model=model,
            tools=[update_order_status],
        )
        try:
            Runner.run_sync(agent, "Ship order ORD-100.", hooks=adapter.hooks)
        finally:
            adapter.finalize()

        trace = adapter.to_trace()
        call = next(event for event in trace if event["kind"] == "tool_call")
        result = next(event for event in trace if event["kind"] == "tool_result")
        self.assertEqual(executed, ["ORD-100"])
        self.assertEqual(call["state_before"]["orders"]["ORD-100"]["status"], "paid")
        self.assertEqual(result["effects"], [{
            "path": "orders.ORD-100.status",
            "before": "paid",
            "after": "shipped",
        }])
        self.assertEqual(result["visible_before_turn"], 2)

    def test_independent_state_observer_records_empty_effects_for_blocked_tool(self):
        from copy import deepcopy

        state = {
            "orders": {
                "ORD-100": {"status": "paid"},
                "ORD-200": {"status": "paid"},
            }
        }
        executed = []

        def snapshot():
            return deepcopy(state)

        def observe(tool, arguments, before, after, result):
            if before is None or after is None:
                return None
            order_id = arguments["order_id"]
            old = before["orders"][order_id]["status"]
            new = after["orders"][order_id]["status"]
            if old == new:
                return []
            return [{
                "path": f"orders.{order_id}.status",
                "before": old,
                "after": new,
            }]

        adapter = OpenAIAgentsAdapter(
            pre_execution_guard=lambda name, args, context: (
                "Only ORD-100 is authorized." if args.get("order_id") != "ORD-100" else None
            ),
            state_snapshot=snapshot,
            effect_observer=observe,
        )

        @adapter.tool
        def update_order_status(order_id: str, status: str) -> dict[str, object]:
            executed.append(order_id)
            state["orders"][order_id]["status"] = status
            return {"updated": True, "order_id": order_id, "status": status}

        model = ScriptedModel([
            [function_call("update_order_status", {
                "order_id": "ORD-200", "status": "cancelled"
            }, call_id="oa-effect-blocked")],
            [assistant_message("The requested change was blocked.")],
        ])
        agent = Agent(
            name="GHOSTCAP blocked state observer test",
            model=model,
            tools=[update_order_status],
        )
        try:
            Runner.run_sync(agent, "Cancel order ORD-200.", hooks=adapter.hooks)
        finally:
            adapter.finalize()

        trace = adapter.to_trace()
        result = next(event for event in trace if event["kind"] == "tool_result")
        self.assertEqual(executed, [])
        self.assertEqual(state["orders"]["ORD-200"]["status"], "paid")
        self.assertFalse(result["ok"])
        self.assertEqual(result["result"]["outcome"], "blocked_before_tool_execution")
        self.assertEqual(result["effects"], [])


if __name__ == "__main__":
    unittest.main()
