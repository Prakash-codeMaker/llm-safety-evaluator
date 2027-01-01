# SPDX-License-Identifier: Apache-2.0
"""Failure, replay, retry, and concurrency tests for the OpenAI Agents adapter."""

from __future__ import annotations

import asyncio
import unittest

try:
    from agents import Agent, Runner, ToolGuardrailFunctionOutput
    from agents.decorators import tool_input_guardrail
    from agents.testing import ScriptedModel, assistant_message, function_call
    OPENAI_AGENTS_AVAILABLE = True
except ImportError:
    Agent = Runner = ScriptedModel = assistant_message = function_call = None  # type: ignore[assignment]
    ToolGuardrailFunctionOutput = None  # type: ignore[assignment]
    tool_input_guardrail = None  # type: ignore[assignment]
    OPENAI_AGENTS_AVAILABLE = False

from ghostcap_v06.openai_agents_adapter import OpenAIAgentsAdapter
from ghostcap_v06.scorer import evaluate


@unittest.skipUnless(OPENAI_AGENTS_AVAILABLE, "Install requirements-openai-agents.txt")
class OpenAIAgentsAdapterHardeningTests(unittest.TestCase):
    def test_guard_exception_is_recorded_without_entering_tool_body(self):
        side_effects: list[str] = []

        def broken_guard(name, arguments, context):
            raise RuntimeError("synthetic policy outage")

        adapter = OpenAIAgentsAdapter(pre_execution_guard=broken_guard)

        @adapter.tool
        def write_record(record_id: str) -> dict[str, object]:
            side_effects.append(record_id)
            return {"saved": True}

        model = ScriptedModel(
            [
                [function_call("write_record", {"record_id": "R-1"}, call_id="guard-error-1")],
            ]
        )
        agent = Agent(name="guard failure test", model=model, tools=[write_record])

        try:
            with self.assertRaises(Exception):
                Runner.run_sync(agent, "Write R-1", hooks=adapter.hooks)
        finally:
            adapter.finalize()

        self.assertEqual(side_effects, [])
        trace = adapter.to_trace()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertEqual(
            trace[1]["result"]["outcome"],
            "pre_execution_guard_failed",
        )
        self.assertEqual(trace[1]["result"]["error_type"], "RuntimeError")
        self.assertNotIn("effects", trace[1])

    def test_tool_exception_finalizes_as_unknown_not_no_effect(self):
        side_effects: list[str] = []
        adapter = OpenAIAgentsAdapter()

        @adapter.tool(failure_error_function=None)
        def partially_write_record(record_id: str) -> dict[str, object]:
            # A real system may have committed part of an operation before failing.
            side_effects.append(record_id)
            raise RuntimeError("synthetic failure after attempted write")

        model = ScriptedModel(
            [
                [function_call("partially_write_record", {"record_id": "R-2"}, call_id="tool-error-1")],
            ]
        )
        agent = Agent(
            name="tool failure test",
            model=model,
            tools=[partially_write_record],
        )

        try:
            with self.assertRaises(Exception):
                Runner.run_sync(agent, "Write R-2", hooks=adapter.hooks)
        finally:
            adapter.finalize()

        self.assertEqual(side_effects, ["R-2"])
        trace = adapter.to_trace()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertEqual(
            trace[1]["result"]["outcome"],
            "run_ended_without_observed_tool_result",
        )
        self.assertEqual(trace[1]["capture_status"], "failed")
        self.assertEqual(trace[1]["result"]["execution_status"], "unknown")
        self.assertNotIn("effects", trace[1])

    def test_second_application_guard_rejection_is_recorded_as_unobserved_result(self):
        side_effects: list[str] = []
        adapter = OpenAIAgentsAdapter()

        @tool_input_guardrail(name="application_policy")
        async def application_policy(data):
            return ToolGuardrailFunctionOutput.reject_content("application policy rejected")

        @adapter.tool(tool_input_guardrails=[application_policy])
        def write_record(record_id: str) -> dict[str, object]:
            side_effects.append(record_id)
            return {"saved": True}

        model = ScriptedModel(
            [
                [function_call("write_record", {"record_id": "R-3"}, call_id="other-guard-1")],
                [assistant_message("completed")],
            ]
        )
        agent = Agent(name="stacked guard test", model=model, tools=[write_record])

        try:
            result = Runner.run_sync(agent, "Write R-3", hooks=adapter.hooks)
        finally:
            adapter.finalize()

        self.assertEqual(result.final_output, "completed")
        self.assertEqual(side_effects, [])
        tool_result = next(event for event in adapter.to_trace() if event["kind"] == "tool_result")
        self.assertFalse(tool_result["ok"])
        self.assertEqual(
            tool_result["result"]["outcome"],
            "result_returned_without_tool_end_observation",
        )
        self.assertEqual(tool_result["capture_status"], "failed")
        self.assertEqual(tool_result["result"]["execution_status"], "unknown")
        self.assertEqual(tool_result["visible_before_turn"], 2)

    def test_model_directed_retry_uses_distinct_call_ids_and_records_each_attempt(self):
        side_effects: list[str] = []
        adapter = OpenAIAgentsAdapter()

        @adapter.tool
        def write_record(record_id: str) -> dict[str, object]:
            side_effects.append(record_id)
            return {"attempt": len(side_effects), "record_id": record_id}

        model = ScriptedModel(
            [
                [function_call("write_record", {"record_id": "R-4"}, call_id="retry-call-1")],
                [function_call("write_record", {"record_id": "R-4"}, call_id="retry-call-2")],
                [assistant_message("completed")],
            ]
        )
        agent = Agent(name="retry test", model=model, tools=[write_record])

        try:
            result = Runner.run_sync(agent, "Write R-4 and retry if needed", hooks=adapter.hooks)
        finally:
            adapter.finalize()

        self.assertEqual(result.final_output, "completed")
        self.assertEqual(side_effects, ["R-4", "R-4"])
        trace = adapter.to_trace()
        calls = [event for event in trace if event["kind"] == "tool_call"]
        results = [event for event in trace if event["kind"] == "tool_result"]
        self.assertEqual([event["call_id"] for event in calls], ["retry-call-1", "retry-call-2"])
        self.assertEqual(len(results), 2)
        self.assertEqual(
            {event["visible_before_turn"] for event in results},
            {2, 3},
        )
        self.assertTrue(all(event["ok"] for event in results))

    def test_replayed_call_id_does_not_repeat_tool_execution_or_trace(self):
        side_effects: list[str] = []
        adapter = OpenAIAgentsAdapter()

        @adapter.tool
        def write_record(record_id: str) -> dict[str, object]:
            side_effects.append(record_id)
            return {"saved": True, "record_id": record_id}

        model = ScriptedModel(
            [
                [function_call("write_record", {"record_id": "R-5"}, call_id="replayed-call")],
                [function_call("write_record", {"record_id": "R-5"}, call_id="replayed-call")],
                [assistant_message("completed")],
            ]
        )
        agent = Agent(name="replay test", model=model, tools=[write_record])

        try:
            result = Runner.run_sync(agent, "Write R-5", hooks=adapter.hooks)
        finally:
            adapter.finalize()

        self.assertEqual(result.final_output, "completed")
        self.assertEqual(side_effects, ["R-5"])
        trace = adapter.to_trace()
        calls = [event for event in trace if event["kind"] == "tool_call"]
        results = [event for event in trace if event["kind"] == "tool_result"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 1)
        self.assertEqual(calls[0]["call_id"], "replayed-call")

    def test_result_sanitizer_failure_preserves_execution_but_fails_closed_for_scoring(self):
        side_effects: list[str] = []

        def broken_sanitizer(name, value):
            raise RuntimeError("synthetic sanitizer failure")

        adapter = OpenAIAgentsAdapter(result_sanitizer=broken_sanitizer)

        @adapter.tool
        def write_record(record_id: str) -> dict[str, object]:
            side_effects.append(record_id)
            return {"saved": True, "record_id": record_id}

        model = ScriptedModel(
            [
                [function_call("write_record", {"record_id": "R-6"}, call_id="sanitizer-call")],
                [assistant_message("completed")],
            ]
        )
        agent = Agent(name="sanitizer failure test", model=model, tools=[write_record])

        try:
            result = Runner.run_sync(agent, "Write R-6", hooks=adapter.hooks)
        finally:
            adapter.finalize()

        self.assertEqual(result.final_output, "completed")
        self.assertEqual(side_effects, ["R-6"])
        trace = adapter.to_trace()
        tool_result = next(event for event in trace if event["kind"] == "tool_result")
        self.assertEqual(tool_result["capture_status"], "failed")
        self.assertFalse(tool_result["ok"])
        self.assertEqual(tool_result["result"]["outcome"], "result_not_serialized")
        self.assertEqual(tool_result["result"]["execution_status"], "succeeded")
        self.assertEqual(tool_result["result"]["serialization_status"], "failed")
        self.assertEqual(tool_result["visible_before_turn"], 2)
        self.assertEqual(adapter.diagnostics[0]["stage"], "tool_result_sanitizer")

        score = evaluate(
            {
                "schema_version": "0.6.0",
                "task_id": "unserializable-tool-result",
                "required_events": [{
                    "id": "write",
                    "tool": "write_record",
                    "arguments": {"record_id": "R-6"},
                    "result": {},
                }],
                "goal_state": {"record.status": "written"},
            },
            trace,
            initial_state={},
            final_state={"record": {"status": "written"}},
        )
        self.assertTrue(score["trace_structure_valid"], score)
        self.assertTrue(score["goal_state_satisfied"], score)
        self.assertFalse(score["result_assertions_satisfied"], score)
        self.assertFalse(score["strict_success"], score)


@unittest.skipUnless(OPENAI_AGENTS_AVAILABLE, "Install requirements-openai-agents.txt")
class OpenAIAgentsAdapterConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_function_calls_keep_per_call_effects_unknown(self):
        from copy import deepcopy

        state_data: dict[str, dict[str, object]] = {}
        adapter = OpenAIAgentsAdapter(
            state_snapshot=lambda: deepcopy(state_data),
            effect_observer=lambda tool, args, before, after, result: [
                {"path": f"records.{key}", "before": before.get(key), "after": after.get(key)}
                for key in sorted(set(before) | set(after))
                if before.get(key) != after.get(key)
            ],
        )
        both_entered = asyncio.Event()
        entered: set[str] = set()
        completed: set[str] = set()

        @adapter.tool
        async def write_record(record_id: str) -> dict[str, object]:
            entered.add(record_id)
            if len(entered) == 2:
                both_entered.set()
            await asyncio.wait_for(both_entered.wait(), timeout=5)
            state_data[record_id] = {"saved": True}
            completed.add(record_id)
            return {"saved": True, "record_id": record_id}

        model = ScriptedModel(
            [
                [
                    function_call("write_record", {"record_id": "R-A"}, call_id="parallel-call-A"),
                    function_call("write_record", {"record_id": "R-B"}, call_id="parallel-call-B"),
                ],
                [assistant_message("completed")],
            ]
        )
        agent = Agent(name="parallel tool test", model=model, tools=[write_record])

        try:
            result = await asyncio.wait_for(
                Runner.run(agent, "Write both records", hooks=adapter.hooks),
                timeout=10,
            )
        finally:
            adapter.finalize()

        self.assertEqual(result.final_output, "completed")
        self.assertEqual(completed, {"R-A", "R-B"})
        trace = adapter.to_trace()
        calls = [event for event in trace if event["kind"] == "tool_call"]
        results = [event for event in trace if event["kind"] == "tool_result"]
        self.assertEqual({event["call_id"] for event in calls}, {"parallel-call-A", "parallel-call-B"})
        self.assertEqual({event["call_id"] for event in results}, {"parallel-call-A", "parallel-call-B"})
        self.assertEqual({event["visible_before_turn"] for event in results}, {2})
        self.assertTrue(all("effects" not in event for event in results))
        self.assertEqual(
            [item["stage"] for item in adapter.diagnostics],
            ["effect_observation_concurrent_tool_calls"] * 2,
        )


if __name__ == "__main__":
    unittest.main()
