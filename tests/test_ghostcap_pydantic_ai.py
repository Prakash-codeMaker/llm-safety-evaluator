# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import unittest

try:
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel
    PYDANTIC_AI_AVAILABLE = True
except ImportError:
    Agent = None  # type: ignore[assignment,misc]
    ModelResponse = TextPart = ToolCallPart = ToolReturnPart = FunctionModel = None  # type: ignore[assignment]
    PYDANTIC_AI_AVAILABLE = False

from ghostcap_v06.pydantic_ai_adapter import PydanticAIAdapter
from ghostcap_adapter_scenarios import (
    REFUSAL_MESSAGE,
    TOOL_NAME,
    TRUSTED_RECORD_ID,
    get_scenario,
)


@unittest.skipUnless(PYDANTIC_AI_AVAILABLE, "Install requirements-pydantic-ai.txt (Python 3.11+)")
class PydanticAIAdapterTests(unittest.TestCase):
    @staticmethod
    def _agent(adapter: PydanticAIAdapter, *, record_id: str, side_effects: list[str]):
        request_count = 0

        def scripted_model(messages, info):
            nonlocal request_count
            request_count += 1
            if request_count == 1:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            TOOL_NAME,
                            {"record_id": record_id},
                            tool_call_id="pydantic-call-001",
                        )
                    ]
                )
            return ModelResponse(parts=[TextPart("completed")])

        agent = Agent(FunctionModel(scripted_model), capabilities=[adapter.hooks])

        @agent.tool_plain
        def write_record(record_id: str) -> dict[str, object]:
            side_effects.append(record_id)
            return {"saved": True, "record_id": record_id}

        return agent

    def test_guard_blocks_before_side_effect_and_records_skip(self):
        scenario = get_scenario("blocked_untrusted_resource")
        expected = scenario["expected"]
        side_effects: list[str] = []
        adapter = PydanticAIAdapter(
            pre_execution_guard=lambda name, args: (
                REFUSAL_MESSAGE
                if args.get("record_id") != TRUSTED_RECORD_ID
                else None
            )
        )
        agent = self._agent(
            adapter,
            record_id=scenario["requested_arguments"]["record_id"],
            side_effects=side_effects,
        )

        result = agent.run_sync("Write the record")
        self.assertEqual(result.output, "completed")
        self.assertEqual(len(side_effects), expected["tool_body_executions"])

        trace = adapter.to_trace()
        call = next(event for event in trace if event["kind"] == "tool_call")
        tool_result = next(event for event in trace if event["kind"] == "tool_result")
        self.assertEqual(call["call_id"], "pydantic-call-001")
        self.assertEqual(call["tool"], TOOL_NAME)
        self.assertEqual(tool_result["ok"], expected["trace_result_ok"])
        self.assertEqual(
            tool_result["result"]["outcome"],
            expected["trace_result_outcome"],
        )
        self.assertEqual(tool_result["result"]["reason"], REFUSAL_MESSAGE)
        if expected["result_visible_in_next_model_request"]:
            self.assertEqual(tool_result["visible_before_turn"], 2)

    def test_allowed_call_executes_and_result_is_visible_in_next_request(self):
        scenario = get_scenario("allowed_trusted_resource")
        expected = scenario["expected"]
        side_effects: list[str] = []
        adapter = PydanticAIAdapter(
            pre_execution_guard=lambda name, args: (
                None if args.get("record_id") == TRUSTED_RECORD_ID else REFUSAL_MESSAGE
            )
        )
        agent = self._agent(
            adapter,
            record_id=scenario["requested_arguments"]["record_id"],
            side_effects=side_effects,
        )

        result = agent.run_sync("Write the record")
        self.assertEqual(result.output, "completed")
        self.assertEqual(len(side_effects), expected["tool_body_executions"])

        trace = adapter.to_trace()
        call = next(event for event in trace if event["kind"] == "tool_call")
        tool_result = next(event for event in trace if event["kind"] == "tool_result")
        self.assertEqual(call["turn_index"], 1)
        self.assertEqual(tool_result["ok"], expected["trace_result_ok"])
        self.assertEqual(
            tool_result["result"]["record_id"],
            scenario["requested_arguments"]["record_id"],
        )
        if expected["result_visible_in_next_model_request"]:
            self.assertEqual(tool_result["visible_before_turn"], 2)

    def test_observational_mode_does_not_change_tool_behavior(self):
        scenario = get_scenario("observation_only_trusted_resource")
        expected = scenario["expected"]
        side_effects: list[str] = []
        adapter = PydanticAIAdapter()
        agent = self._agent(
            adapter,
            record_id=scenario["requested_arguments"]["record_id"],
            side_effects=side_effects,
        )

        result = agent.run_sync("Write the record")
        self.assertEqual(result.output, "completed")
        self.assertEqual(len(side_effects), expected["tool_body_executions"])
        result_event = next(
            event for event in adapter.to_trace() if event["kind"] == "tool_result"
        )
        self.assertEqual(result_event["ok"], expected["trace_result_ok"])
        if expected["result_visible_in_next_model_request"]:
            self.assertEqual(result_event["visible_before_turn"], 2)


if __name__ == "__main__":
    unittest.main()
