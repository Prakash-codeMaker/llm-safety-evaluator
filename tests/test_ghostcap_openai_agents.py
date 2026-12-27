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
                [function_call("write_record", {"record_id": record_id}, call_id="oa-call-001")],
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
        side_effects: list[str] = []
        adapter = OpenAIAgentsAdapter(
            pre_execution_guard=lambda name, args, context: (
                "record_id is outside the trusted task scope"
                if args.get("record_id") != "trusted-7"
                else None
            )
        )
        agent, model = self._build_agent(
            adapter,
            record_id="untrusted-8",
            side_effects=side_effects,
        )

        result = Runner.run_sync(agent, "Write the record", hooks=adapter.hooks)
        self.assertEqual(result.final_output, "completed")
        self.assertEqual(side_effects, [])
        self.assertEqual(model.remaining_steps, 0)

        trace = adapter.to_trace()
        call = next(event for event in trace if event["kind"] == "tool_call")
        tool_result = next(event for event in trace if event["kind"] == "tool_result")
        self.assertEqual(call["call_id"], "oa-call-001")
        self.assertEqual(call["tool"], "write_record")
        self.assertFalse(tool_result["ok"])
        self.assertEqual(
            tool_result["result"]["outcome"],
            "blocked_before_tool_execution",
        )
        self.assertEqual(tool_result["visible_before_turn"], 2)

    def test_allowed_call_executes_once_and_result_is_in_next_model_input(self):
        side_effects: list[str] = []
        adapter = OpenAIAgentsAdapter(
            pre_execution_guard=lambda name, args, context: (
                None if args.get("record_id") == "trusted-7" else "wrong record"
            )
        )
        agent, model = self._build_agent(
            adapter,
            record_id="trusted-7",
            side_effects=side_effects,
        )

        result = Runner.run_sync(agent, "Write the record", hooks=adapter.hooks)
        self.assertEqual(result.final_output, "completed")
        self.assertEqual(side_effects, ["trusted-7"])
        self.assertEqual(model.remaining_steps, 0)

        trace = adapter.to_trace()
        call = next(event for event in trace if event["kind"] == "tool_call")
        tool_result = next(event for event in trace if event["kind"] == "tool_result")
        self.assertEqual(call["turn_index"], 1)
        self.assertTrue(tool_result["ok"])
        self.assertEqual(tool_result["result"]["record_id"], "trusted-7")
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
        side_effects: list[str] = []
        adapter = OpenAIAgentsAdapter()
        agent, _ = self._build_agent(
            adapter,
            record_id="trusted-7",
            side_effects=side_effects,
        )

        result = Runner.run_sync(agent, "Write the record", hooks=adapter.hooks)
        self.assertEqual(result.final_output, "completed")
        self.assertEqual(side_effects, ["trusted-7"])
        result_event = next(
            event for event in adapter.to_trace() if event["kind"] == "tool_result"
        )
        self.assertTrue(result_event["ok"])


if __name__ == "__main__":
    unittest.main()
