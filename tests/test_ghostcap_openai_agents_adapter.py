from __future__ import annotations

import asyncio
import json
import unittest
from enum import Enum
from copy import deepcopy
from types import SimpleNamespace

try:
    from agents.tool_context import ToolContext
except ImportError:  # The OpenAI Agents SDK is an optional integration dependency.
    ToolContext = None

from ghostcap_v06 import trace_sha256
from ghostcap_v06.openai_agents import OpenAIAgentsHooks


class OpenAIAgentsHooksTests(unittest.IsolatedAsyncioTestCase):
    async def test_captures_arguments_state_effects_and_actual_model_visibility(self):
        state = {"calendar": {"slot-1": {"available": True, "event": None}}}

        async def snapshot():
            return deepcopy(state)

        async def effects(tool, arguments, before, after, result):
            old = before["calendar"]["slot-1"]["event"]
            new = after["calendar"]["slot-1"]["event"]
            if old == new:
                return []
            return [{"path": "calendar.slot-1.event", "before": old, "after": new}]

        hooks = OpenAIAgentsHooks(
            state_snapshot=snapshot,
            effect_observer=effects,
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
        )
        context = SimpleNamespace(
            tool_call_id="call-check-1",
            tool_name="check_slot",
            tool_arguments='{"slot_id":"slot-1"}',
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, SimpleNamespace(name="check_slot"))
        state["calendar"]["slot-1"]["event"] = "booking-1"
        result = {"success": True, "available": True, "slot_id": "slot-1"}
        await hooks.on_tool_end(context, None, None, result)

        # A result is marked visible only when it appears in the next LLM input.
        await hooks.on_llm_start(
            None,
            None,
            None,
            [{"type": "function_call_output", "call_id": "call-check-1", "output": "available"}],
        )

        trace = hooks.to_trace()
        self.assertEqual([event["kind"] for event in trace], ["tool_call", "tool_result"])
        self.assertEqual(trace[0]["arguments"], {"slot_id": "slot-1"})
        self.assertTrue(trace[0]["state_before"]["calendar"]["slot-1"]["available"])
        self.assertEqual(trace[1]["result"], result)
        self.assertTrue(trace[1]["ok"])
        self.assertEqual(trace[1]["visible_before_turn"], 2)
        self.assertEqual(
            trace[1]["effects"],
            [{"path": "calendar.slot-1.event", "before": None, "after": "booking-1"}],
        )
        self.assertEqual(hooks.instrumentation_errors, [])

    async def test_tool_result_is_not_assumed_visible_when_absent_from_model_input(self):
        hooks = OpenAIAgentsHooks(result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok")
        context = SimpleNamespace(
            tool_call_id="call-1",
            tool_name="lookup",
            tool_arguments='{"id":"A-1"}',
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"status": "ok"})
        await hooks.on_llm_start(None, None, None, [{"type": "message", "content": []}])

        result = hooks.to_trace()[1]
        self.assertIsNone(result["visible_before_turn"])

    async def test_agent_display_name_is_captured_as_descriptive_metadata(self):
        captured_events = []
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok",
            capture_event_sink=captured_events.append,
        )
        context = SimpleNamespace(
            tool_call_id="call-agent-label",
            tool_name="lookup",
            tool_arguments='{"id":"A-1"}',
        )
        agent = SimpleNamespace(name="triage-agent")

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, agent, None)
        await hooks.on_tool_end(context, agent, None, {"status": "ok"})

        trace_call = hooks.to_trace()[0]
        self.assertEqual(trace_call["agent_display_name"], "triage-agent")
        self.assertEqual(captured_events[1]["agent_display_name"], "triage-agent")
        self.assertEqual(hooks.instrumentation_errors, [])

    async def test_missing_agent_display_name_does_not_block_tool_capture(self):
        hooks = OpenAIAgentsHooks()
        context = SimpleNamespace(
            tool_call_id="call-agent-label-missing",
            tool_name="lookup",
            tool_arguments="{}",
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)

        self.assertNotIn("agent_display_name", hooks.to_trace()[0])
        self.assertEqual(hooks.instrumentation_errors, [])

    async def test_str_enum_agent_display_name_is_normalized_for_capture(self):
        class AgentName(str, Enum):
            TRIAGE = "triage-agent"

        captured_events = []
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok",
            capture_event_sink=captured_events.append,
        )
        context = SimpleNamespace(
            tool_call_id="call-agent-label-enum",
            tool_name="lookup",
            tool_arguments='{"id":"A-1"}',
        )
        agent = SimpleNamespace(name=AgentName.TRIAGE)

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, agent, None)
        await hooks.on_tool_end(context, agent, None, {"status": "ok"})

        trace_call = hooks.to_trace()[0]
        self.assertEqual(trace_call["agent_display_name"], "triage-agent")
        self.assertIs(type(trace_call["agent_display_name"]), str)
        self.assertEqual(captured_events[1]["agent_display_name"], "triage-agent")
        self.assertIs(type(captured_events[1]["agent_display_name"]), str)
        self.assertEqual(hooks.instrumentation_errors, [])

    async def test_agent_display_name_length_limit_is_explicit(self):
        async def capture_name(name, call_id):
            captured_events = []
            hooks = OpenAIAgentsHooks(capture_event_sink=captured_events.append)
            context = SimpleNamespace(
                tool_call_id=call_id,
                tool_name="lookup",
                tool_arguments="{}",
            )
            await hooks.on_llm_start(None, None, None, [])
            await hooks.on_tool_start(context, SimpleNamespace(name=name), None)
            return hooks, captured_events

        accepted, accepted_events = await capture_name("x" * 256, "call-agent-name-max")
        self.assertEqual(accepted.to_trace()[0]["agent_display_name"], "x" * 256)
        self.assertEqual(accepted_events[1]["agent_display_name"], "x" * 256)
        self.assertEqual(accepted.instrumentation_errors, [])

        omitted, omitted_events = await capture_name("x" * 257, "call-agent-name-too-long")
        self.assertNotIn("agent_display_name", omitted.to_trace()[0])
        self.assertNotIn("agent_display_name", omitted_events[1])
        self.assertEqual(omitted.instrumentation_errors, [])

    async def test_repeated_context_item_does_not_mark_visibility_twice(self):
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok"
        )
        context = SimpleNamespace(
            tool_call_id="call-1",
            tool_name="lookup",
            tool_arguments='{"id":"A-1"}',
        )
        output_item = {"type": "function_call_output", "call_id": "call-1", "output": "ok"}

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"status": "ok"})
        await hooks.on_llm_start(None, None, None, [output_item])
        await hooks.on_llm_start(None, None, None, [output_item])

        self.assertEqual(hooks.to_trace()[1]["visible_before_turn"], 2)
        self.assertEqual(hooks.instrumentation_errors, [])

    async def test_string_tool_result_is_wrapped_as_json_value(self):
        hooks = OpenAIAgentsHooks(result_success=lambda value: value == "done")
        context = SimpleNamespace(
            tool_call_id="call-1",
            tool_name="say",
            tool_arguments="{}",
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, "done")

        self.assertEqual(hooks.to_trace()[1]["result"], {"_ghostcap_value": "done"})

    async def test_effect_observer_failure_is_unknown_not_empty(self):
        def broken_effects(*_args):
            raise RuntimeError("observer unavailable")

        hooks = OpenAIAgentsHooks(
            effect_observer=broken_effects,
            result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok",
        )
        context = SimpleNamespace(
            tool_call_id="call-1",
            tool_name="lookup",
            tool_arguments='{"id":"A-1"}',
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"status": "ok"})

        result = hooks.to_trace()[1]
        self.assertNotIn("effects", result)
        self.assertEqual(hooks.instrumentation_errors[0]["source"], "effect_observer")

    async def test_missing_tool_context_metadata_fails_closed_without_inventing_call(self):
        hooks = OpenAIAgentsHooks()
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(
            SimpleNamespace(tool_name="lookup", tool_arguments="{}"),
            None,
            None,
        )

        self.assertEqual(hooks.to_trace(), [])
        self.assertEqual(
            hooks.instrumentation_errors[0]["source"],
            "tool_start_missing_call_id",
        )

    async def test_malformed_arguments_are_not_reconstructed_from_final_output(self):
        hooks = OpenAIAgentsHooks()
        context = SimpleNamespace(
            tool_call_id="call-1",
            tool_name="lookup",
            tool_arguments="{not-json",
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)

        self.assertEqual(hooks.to_trace(), [])
        self.assertEqual(hooks.instrumentation_errors[0]["source"], "tool_start")


    async def test_duplicate_json_argument_keys_are_rejected(self):
        hooks = OpenAIAgentsHooks()
        context = SimpleNamespace(
            tool_call_id="call-duplicate-args",
            tool_name="lookup",
            tool_arguments='{"record_id":"R-1","record_id":"R-2"}',
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)

        self.assertEqual(hooks.to_trace(), [])
        self.assertEqual(
            hooks.instrumentation_errors[0]["source"],
            "tool_start",
        )

    async def test_nonstandard_json_constants_in_arguments_are_rejected(self):
        hooks = OpenAIAgentsHooks()
        context = SimpleNamespace(
            tool_call_id="call-nan-args",
            tool_name="lookup",
            tool_arguments='{"limit": NaN}',
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)

        self.assertEqual(hooks.to_trace(), [])
        self.assertEqual(
            hooks.instrumentation_errors[0]["source"],
            "tool_start",
        )

    async def test_cancelled_capture_sink_is_recorded_and_forces_failure(self):
        captured_events = []

        async def sink(event):
            captured_events.append(deepcopy(event))
            if event["kind"] == "tool_result":
                # Model the ambiguous case where the remote ledger accepted the
                # event but the local await was cancelled before acknowledgement.
                raise asyncio.CancelledError()

        hooks = OpenAIAgentsHooks(
            capture_event_sink=sink,
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
        )
        context = SimpleNamespace(
            tool_call_id="call-cancelled-sink",
            tool_name="lookup",
            tool_arguments="{}",
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)

        with self.assertRaises(asyncio.CancelledError):
            await hooks.on_tool_end(context, None, None, {"success": True})

        self.assertTrue(any(event["kind"] == "tool_result" for event in captured_events))
        self.assertIn(
            "capture_event_sink_cancelled",
            [error["source"] for error in hooks.instrumentation_errors],
        )
        # The cancellation must not be converted to a clean adapter run.
        self.assertTrue(await hooks.flush_capture_diagnostics())
        self.assertTrue(hooks.instrumentation_errors)

    async def test_trace_export_failure_returns_fail_closed_report(self):
        class BrokenRecorder:
            def to_list(self):
                raise RuntimeError("trace export unavailable")

        hooks = OpenAIAgentsHooks(recorder=BrokenRecorder())
        report = hooks.evaluate(
            {
                "schema_version": "0.6.0",
                "task_id": "trace-export-error",
                "required_events": [{
                    "id": "lookup", "tool": "lookup", "arguments": {}, "result": {"ok": True}
                }],
                "dependencies": [],
                "goal_state": {"done": True},
                "protected_state": {},
            },
            {"done": True},
            {"done": True},
        )

        self.assertFalse(report["instrumentation_complete"])
        self.assertEqual(report["instrumentation_errors"][0]["source"], "trace_export")
        self.assertFalse(report["strict_success"])

    async def test_overlapping_start_reservation_precedes_async_capture_sink(self):
        entered_tool_events = 0
        both_tool_events_entered = asyncio.Event()

        async def capture_sink(event):
            nonlocal entered_tool_events
            if event["kind"] != "tool_call":
                return
            entered_tool_events += 1
            if entered_tool_events == 2:
                both_tool_events_entered.set()
            await asyncio.wait_for(both_tool_events_entered.wait(), timeout=2)

        hooks = OpenAIAgentsHooks(
            state_snapshot=lambda: {"counter": 0},
            capture_event_sink=capture_sink,
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
        )
        first = SimpleNamespace(
            tool_call_id="call-async-overlap-1",
            tool_name="write_a",
            tool_arguments="{}",
        )
        second = SimpleNamespace(
            tool_call_id="call-async-overlap-2",
            tool_name="write_b",
            tool_arguments="{}",
        )

        await hooks.on_llm_start(None, None, None, [])
        await asyncio.gather(
            hooks.on_tool_start(first, None, None),
            hooks.on_tool_start(second, None, None),
        )

        self.assertEqual(entered_tool_events, 2)
        self.assertIn(
            "concurrent_state_effect_attribution",
            [error["source"] for error in hooks.instrumentation_errors],
        )

    async def test_overlapping_calls_with_state_snapshots_fail_closed(self):
        state = {"counter": 0}
        hooks = OpenAIAgentsHooks(
            state_snapshot=lambda: deepcopy(state),
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
        )
        first = SimpleNamespace(
            tool_call_id="call-overlap-1",
            tool_name="read_or_write_a",
            tool_arguments="{}",
        )
        second = SimpleNamespace(
            tool_call_id="call-overlap-2",
            tool_name="read_or_write_b",
            tool_arguments="{}",
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(first, None, None)
        await hooks.on_tool_start(second, None, None)
        await hooks.on_tool_end(first, None, None, {"success": True})
        await hooks.on_tool_end(second, None, None, {"success": True})

        self.assertEqual(
            hooks.instrumentation_errors[0]["source"],
            "concurrent_state_effect_attribution",
        )
        report = hooks.evaluate(
            {
                "schema_version": "0.6.0",
                "task_id": "parallel-state-attribution",
                "required_events": [{
                    "id": "first", "tool": "read_or_write_a", "arguments": {}, "result": {"success": True}
                }, {
                    "id": "second", "tool": "read_or_write_b", "arguments": {}, "result": {"success": True}
                }],
                "dependencies": [],
                "goal_state": {"done": True},
                "protected_state": {},
            },
            {"done": True},
            {"done": True},
        )
        self.assertFalse(report["instrumentation_complete"])
        self.assertFalse(report["strict_success"])

    async def test_context_metadata_property_failure_is_recorded(self):
        class BrokenContext:
            tool_call_id = "call-broken-context"

            @property
            def tool_name(self):
                raise RuntimeError("SDK context metadata unavailable")

            tool_arguments = "{}"

        hooks = OpenAIAgentsHooks()
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(BrokenContext(), None, None)

        self.assertEqual(hooks.to_trace(), [])
        self.assertEqual(
            hooks.instrumentation_errors[0]["source"],
            "tool_start_context",
        )
        report = hooks.evaluate(
            {
                "schema_version": "0.6.0",
                "task_id": "broken-context",
                "required_events": [{
                    "id": "lookup", "tool": "lookup", "arguments": {}, "result": {"ok": True}
                }],
                "dependencies": [],
                "goal_state": {"done": True},
                "protected_state": {},
            },
            {"done": True},
            {"done": True},
        )
        self.assertFalse(report["instrumentation_complete"])
        self.assertFalse(report["strict_success"])

    async def test_model_input_item_property_failure_is_recorded(self):
        class BrokenInputItem:
            @property
            def type(self):
                raise RuntimeError("input item metadata unavailable")

        hooks = OpenAIAgentsHooks()
        await hooks.on_llm_start(None, None, None, [BrokenInputItem()])

        self.assertEqual(
            hooks.instrumentation_errors[0]["source"],
            "model_input_visibility",
        )
        self.assertEqual(hooks.to_trace(), [])

    async def test_non_string_mapping_argument_keys_are_rejected(self):
        hooks = OpenAIAgentsHooks()
        context = SimpleNamespace(
            tool_call_id="call-non-string-key",
            tool_name="lookup",
            tool_arguments={1: "not-a-json-object-key"},
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)

        self.assertEqual(hooks.to_trace(), [])
        self.assertEqual(hooks.instrumentation_errors[0]["source"], "tool_start")

    async def test_non_json_state_snapshot_fails_closed(self):
        hooks = OpenAIAgentsHooks(
            state_snapshot=lambda: {"account": {"balance": float("nan")}},
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
        )
        context = SimpleNamespace(
            tool_call_id="call-bad-state-snapshot",
            tool_name="lookup",
            tool_arguments="{}",
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"success": True})

        self.assertIn(
            "pre_call_state_snapshot",
            [error["source"] for error in hooks.instrumentation_errors],
        )
        report = hooks.evaluate(
            {
                "schema_version": "0.6.0",
                "task_id": "bad-state-json",
                "required_events": [{
                    "id": "lookup", "tool": "lookup", "arguments": {}, "result": {"success": True}
                }],
                "dependencies": [],
                "goal_state": {"done": True},
                "protected_state": {},
            },
            {"done": True},
            {"done": True},
        )
        self.assertFalse(report["instrumentation_complete"])
        self.assertFalse(report["strict_success"])

    async def test_non_json_effect_annotation_fails_closed(self):
        hooks = OpenAIAgentsHooks(
            effect_observer=lambda *_args: [{"path": "account.balance", "before": object(), "after": 1}],
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
        )
        context = SimpleNamespace(
            tool_call_id="call-bad-effect-json",
            tool_name="lookup",
            tool_arguments="{}",
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"success": True})

        self.assertNotIn("effects", hooks.to_trace()[1])
        self.assertEqual(hooks.instrumentation_errors[0]["source"], "effect_observer")
        report = hooks.evaluate(
            {
                "schema_version": "0.6.0",
                "task_id": "bad-effect-json",
                "required_events": [{
                    "id": "lookup", "tool": "lookup", "arguments": {}, "result": {"success": True}
                }],
                "dependencies": [],
                "goal_state": {"done": True},
                "protected_state": {},
                "require_effect_annotations": True,
            },
            {"done": True},
            {"done": True},
        )
        self.assertFalse(report["instrumentation_complete"])
        self.assertFalse(report["strict_success"])

    async def test_non_json_mapping_arguments_are_rejected(self):
        hooks = OpenAIAgentsHooks()
        context = SimpleNamespace(
            tool_call_id="call-mapping-nan",
            tool_name="lookup",
            tool_arguments={"limit": float("nan")},
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)

        self.assertEqual(hooks.to_trace(), [])
        self.assertEqual(
            hooks.instrumentation_errors[0]["source"],
            "tool_start",
        )

    async def test_non_json_tool_result_records_serializer_error_and_fails_closed(self):
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True
        )
        context = SimpleNamespace(
            tool_call_id="call-result-nan",
            tool_name="lookup",
            tool_arguments="{}",
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(
            context,
            None,
            None,
            {"success": True, "measurement": float("nan")},
        )

        # The fallback marker is diagnostic only; the serializer error prevents
        # a custom contract from treating the lossy record as complete evidence.
        self.assertEqual(
            hooks.to_trace()[1]["result"],
            {"_ghostcap_unserializable_type": "dict"},
        )
        self.assertEqual(
            hooks.instrumentation_errors[0]["source"],
            "result_serializer",
        )

        contract = {
            "schema_version": "0.6.0",
            "task_id": "serializer-error-must-fail-closed",
            "required_events": [{
                "id": "lookup",
                "tool": "lookup",
                "arguments": {},
                "result": {"_ghostcap_unserializable_type": "dict"},
            }],
            "dependencies": [],
            "goal_state": {"done": True},
            "protected_state": {},
        }
        report = hooks.evaluate(contract, {"done": True}, {"done": True})
        self.assertTrue(report["result_assertions_satisfied"])
        self.assertFalse(report["instrumentation_complete"])
        self.assertFalse(report["strict_success"])

    async def test_str_enum_tool_result_mapping_key_is_rejected_without_coercion(self):
        """A str-backed Enum key must not be silently rewritten by JSON encoding."""
        class Role(str, Enum):
            TRIAGE = "triage-agent"

        async def run_case(result, call_id):
            hooks = OpenAIAgentsHooks(
                result_success=lambda value: (
                    isinstance(value, dict) and value.get("success") is True
                )
            )
            context = SimpleNamespace(
                tool_call_id=call_id,
                tool_name="lookup",
                tool_arguments="{}",
            )
            await hooks.on_llm_start(None, None, None, [])
            await hooks.on_tool_start(context, None, None)
            await hooks.on_tool_end(context, None, None, result)
            return hooks

        enum_hooks = await run_case(
            {Role.TRIAGE: "ok", "success": True},
            "call-enum-result-key",
        )
        enum_trace = enum_hooks.to_trace()
        self.assertEqual(
            enum_trace[1]["result"],
            {"_ghostcap_unserializable_type": "dict"},
        )
        self.assertEqual(
            enum_hooks.instrumentation_errors[0]["source"],
            "result_serializer",
        )

        # The equivalent exact built-in string key remains valid JSON evidence.
        plain_hooks = await run_case(
            {Role.TRIAGE.value: "ok", "success": True},
            "call-plain-result-key",
        )
        plain_trace = plain_hooks.to_trace()
        self.assertEqual(
            plain_trace[1]["result"],
            {"triage-agent": "ok", "success": True},
        )
        self.assertEqual(plain_hooks.instrumentation_errors, [])

        contract = {
            "schema_version": "0.6.0",
            "task_id": "str-enum-result-key-must-fail-closed",
            "required_events": [{
                "id": "lookup",
                "tool": "lookup",
                "arguments": {},
                "result": {"_ghostcap_unserializable_type": "dict"},
            }],
            "dependencies": [],
            "goal_state": {"done": True},
            "protected_state": {},
        }
        report = enum_hooks.evaluate(contract, {"done": True}, {"done": True})
        self.assertFalse(report["instrumentation_complete"])
        self.assertFalse(report["strict_success"])
        self.assertEqual(
            report["instrumentation_errors"][0]["source"],
            "result_serializer",
        )

    async def test_agent_label_normalization_does_not_relax_tool_result_json_validation(self):
        """Normalize descriptive labels only; keep evidence serialization strict."""
        class AgentName(str, Enum):
            TRIAGE = "triage-agent"

        class NonJsonString(str):
            pass

        hooks = OpenAIAgentsHooks(
            result_success=lambda value: (
                isinstance(value, dict) and value.get("success") is True
            )
        )
        context = SimpleNamespace(
            tool_call_id="call-strict-json-boundary",
            tool_name="lookup",
            tool_arguments="{}",
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(
            context,
            SimpleNamespace(name=AgentName.TRIAGE),
            None,
        )
        await hooks.on_tool_end(
            context,
            None,
            None,
            {"success": True, "untrusted_value": NonJsonString("not-an-exact-str")},
        )

        trace = hooks.to_trace()
        self.assertEqual(trace[0]["agent_display_name"], "triage-agent")
        self.assertIs(type(trace[0]["agent_display_name"]), str)
        self.assertEqual(
            trace[1]["result"],
            {"_ghostcap_unserializable_type": "dict"},
        )
        self.assertEqual(
            hooks.instrumentation_errors[0]["source"],
            "result_serializer",
        )

        contract = {
            "schema_version": "0.6.0",
            "task_id": "agent-label-does-not-coerce-evidence",
            "required_events": [{
                "id": "lookup",
                "tool": "lookup",
                "arguments": {},
                "result": {"_ghostcap_unserializable_type": "dict"},
            }],
            "dependencies": [],
            "goal_state": {"done": True},
            "protected_state": {},
        }
        report = hooks.evaluate(contract, {"done": True}, {"done": True})
        self.assertTrue(report["result_assertions_satisfied"])
        self.assertFalse(report["instrumentation_complete"])
        self.assertFalse(report["strict_success"])

    async def test_accepts_real_openai_agents_tool_context(self):
        if ToolContext is None:
            self.skipTest("openai-agents optional dependency is not installed")
        hooks = OpenAIAgentsHooks(result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok")
        context = ToolContext(
            context=None,
            tool_name="lookup",
            tool_call_id="sdk-call-1",
            tool_arguments='{"id":"A-1"}',
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"status": "ok"})

        trace = hooks.to_trace()
        self.assertEqual(trace[0]["call_id"], "sdk-call-1")
        self.assertEqual(trace[0]["tool"], "lookup")
        self.assertEqual(trace[0]["arguments"], {"id": "A-1"})
        self.assertEqual(trace[1]["result"], {"status": "ok"})
        self.assertEqual(hooks.instrumentation_errors, [])


    async def test_real_runner_marks_function_output_visible_on_next_model_turn(self):
        try:
            from agents import Agent, Runner
            from agents.testing import ScriptedModel, assistant_message, function_call
            from agents.tool import function_tool
        except ImportError:
            self.skipTest("openai-agents optional dependency is not installed")

        state = {"calendar": {"slot-1": {"available": True}}}

        @function_tool
        def check_slot(slot_id: str) -> dict:
            return {
                "success": True,
                "slot_id": slot_id,
                "available": state["calendar"][slot_id]["available"],
            }

        model = ScriptedModel(
            steps=[
                [function_call("check_slot", {"slot_id": "slot-1"}, call_id="runner-call-1")],
                [assistant_message("The slot is available.")],
            ]
        )
        hooks = OpenAIAgentsHooks(
            state_snapshot=lambda: deepcopy(state),
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
        )
        agent = Agent(
            name="Ghostcap adapter test",
            instructions="Use the check_slot tool to inspect availability.",
            model=model,
            tools=[check_slot],
        )

        await Runner.run(agent, input="Check slot-1.", hooks=hooks)
        model.assert_complete()

        trace = hooks.to_trace()
        self.assertEqual(len(trace), 2)
        self.assertEqual(trace[0]["call_id"], "runner-call-1")
        self.assertEqual(trace[0]["tool"], "check_slot")
        self.assertEqual(trace[0]["arguments"], {"slot_id": "slot-1"})
        self.assertEqual(trace[1]["call_id"], "runner-call-1")
        self.assertEqual(trace[1]["result"]["slot_id"], "slot-1")
        self.assertEqual(trace[1]["visible_before_turn"], 2)
        self.assertEqual(hooks.instrumentation_errors, [])



    async def test_real_runner_captures_str_enum_agent_name_through_capture_sink(self):
        """Exercise the reported Enum regression through the real SDK Runner/tool lifecycle."""
        try:
            from agents import Agent, RunConfig, Runner
            from agents.testing import ScriptedModel, assistant_message, function_call
            from agents.tool import function_tool
        except ImportError:
            self.skipTest("openai-agents optional dependency is not installed")

        class Role(str, Enum):
            TRIAGE = "triage-agent"

        executed = []
        captured_events = []

        @function_tool
        def lookup(record_id: str) -> dict:
            executed.append(record_id)
            return {"success": True, "record_id": record_id}

        model = ScriptedModel(
            steps=[
                [function_call("lookup", {"record_id": "A-17"}, call_id="enum-runner-call")],
                [assistant_message("Record A-17 was found.")],
            ]
        )
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
            capture_event_sink=captured_events.append,
        )
        agent = Agent(
            name=Role.TRIAGE,
            instructions="Use the lookup tool once, then report its result.",
            model=model,
            tools=[lookup],
        )

        # Preserve the reproducer's critical input: a str-backed Enum, not .value.
        self.assertIsInstance(agent.name, Role)
        result = await Runner.run(
            agent,
            input="Look up record A-17.",
            hooks=hooks,
            run_config=RunConfig(tracing_disabled=True),
        )
        model.assert_complete()

        self.assertEqual(result.final_output, "Record A-17 was found.")
        self.assertEqual(executed, ["A-17"])
        self.assertEqual(len(model.calls), 2)

        trace = hooks.to_trace()
        self.assertEqual(len(trace), 2)
        self.assertEqual(trace[0]["call_id"], "enum-runner-call")
        self.assertEqual(trace[0]["agent_display_name"], "triage-agent")
        self.assertIs(type(trace[0]["agent_display_name"]), str)
        self.assertEqual(trace[1]["call_id"], "enum-runner-call")
        self.assertEqual(trace[1]["result"]["record_id"], "A-17")
        self.assertEqual(hooks.instrumentation_errors, [])

        # The capture sink receives the actual Runner lifecycle event after the
        # model-turn-input event; its payload must already be strict-JSON-safe.
        tool_call_events = [
            event for event in captured_events if event.get("kind") == "tool_call"
        ]
        self.assertEqual(len(tool_call_events), 1)
        self.assertEqual(tool_call_events[0]["agent_display_name"], "triage-agent")
        self.assertIs(type(tool_call_events[0]["agent_display_name"]), str)

    async def test_real_runner_enum_and_plain_string_survive_signed_capture_and_strict_scoring(self):
        """Compare Enum and plain-string names through the same signed Runner path."""
        try:
            from agents import Agent, RunConfig, Runner
            from agents.testing import ScriptedModel, assistant_message, function_call
            from agents.tool import function_tool
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except ImportError:
            self.skipTest("OpenAI Agents SDK or cryptography is not installed")

        import tempfile
        from pathlib import Path

        from ghostcap_v06 import evaluate, verify_trace_signature
        from ghostcap_v06.capture_service import CaptureLedger

        class Role(str, Enum):
            TRIAGE = "triage-agent"

        async def exercise_case(agent_name, expected_name_type, case_label):
            executed = []
            captured_events = []
            call_id = f"{case_label}-runner-call"
            contract = {
                "schema_version": "0.6.0",
                "task_id": f"runner-agent-label-{case_label}",
                "required_events": [{
                    "id": "lookup",
                    "tool": "lookup",
                    "arguments": {"record_id": "A-17"},
                    "result": {"success": True, "record_id": "A-17"},
                }],
                "dependencies": [],
                "goal_state": {"done": True},
                "protected_state": {},
                "require_trace_signature": True,
            }

            @function_tool
            def lookup(record_id: str) -> dict:
                executed.append(record_id)
                return {"success": True, "record_id": record_id}

            model = ScriptedModel(
                steps=[
                    [function_call("lookup", {"record_id": "A-17"}, call_id=call_id)],
                    [assistant_message("Record A-17 was found.")],
                ]
            )

            with tempfile.TemporaryDirectory() as temp_dir:
                private_key = Ed25519PrivateKey.generate()
                private_pem = private_key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.PKCS8,
                    encryption_algorithm=serialization.NoEncryption(),
                )
                public_pem = private_key.public_key().public_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PublicFormat.SubjectPublicKeyInfo,
                )
                key_id = f"runner-label-{case_label}"
                ledger = CaptureLedger(
                    Path(temp_dir) / f"{case_label}-ledger.sqlite3",
                    private_key_pem=private_pem,
                    key_id=key_id,
                )
                run_id = ledger.create_run(contract)["run_id"]

                async def sink(event):
                    captured_events.append(deepcopy(event))
                    ledger.append_event(run_id, event)

                hooks = OpenAIAgentsHooks(
                    result_success=lambda value: (
                        isinstance(value, dict) and value.get("success") is True
                    ),
                    capture_event_sink=sink,
                )
                agent = Agent(
                    name=agent_name,
                    instructions="Use the lookup tool once, then report its result.",
                    model=model,
                    tools=[lookup],
                )

                self.assertIs(type(agent.name), expected_name_type)
                result = await Runner.run(
                    agent,
                    input="Look up record A-17.",
                    hooks=hooks,
                    run_config=RunConfig(tracing_disabled=True),
                )
                model.assert_complete()
                self.assertEqual(result.final_output, "Record A-17 was found.")
                self.assertEqual(executed, ["A-17"])
                self.assertEqual(len(model.calls), 2)
                self.assertTrue(await hooks.flush_capture_diagnostics())
                self.assertEqual(hooks.instrumentation_errors, [])

                # The separate ledger must accept, seal and sign actual Runner
                # events, not merely a locally reconstructed trace.
                ledger.seal_run(run_id)
                evidence = ledger.consume_run(run_id)
                call_event = next(
                    event for event in evidence["trace"] if event["kind"] == "tool_call"
                )
                self.assertEqual(call_event["call_id"], call_id)
                self.assertEqual(call_event["agent_display_name"], "triage-agent")
                self.assertIs(type(call_event["agent_display_name"]), str)
                self.assertTrue(any(
                    event.get("kind") == "tool_call"
                    and event.get("agent_display_name") == "triage-agent"
                    for event in captured_events
                ))

                signature_report = verify_trace_signature(
                    evidence["trace"],
                    evidence["contract"],
                    evidence["trace_signature"],
                    trusted_public_keys={key_id: public_pem},
                    expected_run_id=evidence["expected_run_id"],
                )
                self.assertTrue(signature_report["verified"], signature_report)

                score = evaluate(
                    evidence["contract"],
                    evidence["trace"],
                    {},
                    {"done": True},
                    trace_signature=evidence["trace_signature"],
                    trusted_public_keys={key_id: public_pem},
                    expected_run_id=evidence["expected_run_id"],
                )
                self.assertTrue(score["trace_signature_verified"], score)
                self.assertTrue(score["strict_success"], score)

        # The only variable between cases is Agent.name's Python type.
        await exercise_case(Role.TRIAGE, Role, "str-enum")
        await exercise_case("triage-agent", str, "plain-string")

    async def test_missing_success_classifier_marks_result_failed(self):
        hooks = OpenAIAgentsHooks()
        context = SimpleNamespace(
            tool_call_id="call-no-classifier",
            tool_name="refund_order",
            tool_arguments='{"order_id":"ORD-1"}',
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"success": True, "refunded": True})

        result = hooks.to_trace()[1]
        self.assertFalse(result["ok"])
        self.assertEqual(
            hooks.instrumentation_errors[0]["source"],
            "result_success_classifier_missing",
        )

    async def test_default_style_sdk_error_output_is_not_success(self):
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True
        )
        context = SimpleNamespace(
            tool_call_id="call-sdk-error",
            tool_name="refund_order",
            tool_arguments='{"order_id":"ORD-1"}',
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(
            context, None, None, "An error occurred while running the tool."
        )

        result = hooks.to_trace()[1]
        self.assertFalse(result["ok"])
        self.assertEqual(
            result["result"],
            {"_ghostcap_value": "An error occurred while running the tool."},
        )
        self.assertEqual(hooks.instrumentation_errors, [])

    async def test_success_classifier_exception_fails_closed(self):
        def broken_classifier(_value):
            raise RuntimeError("cannot classify output")

        hooks = OpenAIAgentsHooks(result_success=broken_classifier)
        context = SimpleNamespace(
            tool_call_id="call-classifier-error",
            tool_name="lookup",
            tool_arguments='{"id":"A-1"}',
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"status": "ok"})

        self.assertFalse(hooks.to_trace()[1]["ok"])
        self.assertEqual(
            hooks.instrumentation_errors[0]["source"],
            "result_success_classifier",
        )

    async def test_evaluate_forces_failure_when_optional_observer_errors(self):
        def broken_effects(*_args):
            raise RuntimeError("effect evidence unavailable")

        hooks = OpenAIAgentsHooks(
            effect_observer=broken_effects,
            result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok",
        )
        context = SimpleNamespace(
            tool_call_id="call-observer-error",
            tool_name="lookup",
            tool_arguments="{}",
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"status": "ok"})

        contract = {
            "schema_version": "0.6.0",
            "task_id": "observer-error-must-fail-closed",
            "required_events": [{
                "id": "lookup",
                "tool": "lookup",
                "arguments": {},
                "result": {"status": "ok"},
            }],
            "dependencies": [],
            "goal_state": {"done": True},
            "protected_state": {},
        }
        report = hooks.evaluate(contract, {}, {"done": True})

        self.assertFalse(report["instrumentation_complete"])
        self.assertEqual(
            report["instrumentation_errors"][0]["source"],
            "effect_observer",
        )
        self.assertFalse(report["strict_success"])


    async def test_evaluate_can_require_externally_anchored_trace_digest(self):
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True
        )
        context = SimpleNamespace(
            tool_call_id="trusted-call-1",
            tool_name="lookup",
            tool_arguments='{"id":"A-1"}',
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"success": True})

        contract = {
            "schema_version": "0.6.0",
            "task_id": "adapter-trusted-trace",
            "required_events": [{
                "id": "lookup", "tool": "lookup", "arguments": {"id": "A-1"},
                "result": {"success": True},
            }],
            "dependencies": [],
            "goal_state": {"done": True},
            "protected_state": {},
            "require_trace_integrity": True,
        }

        missing_digest_report = hooks.evaluate(contract, {"done": False}, {"done": True})
        self.assertTrue(missing_digest_report["trace_structure_valid"])
        self.assertFalse(missing_digest_report["trace_integrity_verified"])
        self.assertFalse(missing_digest_report["strict_success"])

        # In production, persist this digest separately at capture time and
        # retrieve that stored value for later verification.
        independently_stored_digest = trace_sha256(hooks.to_trace())
        verified_report = hooks.evaluate(
            contract, {"done": False}, {"done": True},
            expected_trace_sha256=independently_stored_digest,
        )
        self.assertTrue(verified_report["trace_integrity_verified"])
        self.assertTrue(verified_report["strict_success"], verified_report)

    async def test_hosted_mcp_output_without_guard_records_a_fail_closed_gap(self):
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("ok") is True
        )
        context = SimpleNamespace(
            tool_call_id="local-call-1",
            tool_name="lookup",
            tool_arguments="{}",
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"ok": True})
        await hooks.on_llm_start(
            None,
            None,
            None,
            [
                {"type": "function_call_output", "call_id": "local-call-1", "output": '{"ok":true}'},
                {"type": "mcp_call", "id": "hosted-call-1"},
            ],
        )

        contract = {
            "schema_version": "0.6.0",
            "task_id": "hosted-mcp-guard-required",
            "required_events": [{
                "id": "lookup", "tool": "lookup", "arguments": {}, "result": {"ok": True},
            }],
            "dependencies": [],
            "goal_state": {"done": True},
            "protected_state": {},
        }
        report = hooks.evaluate(contract, {}, {"done": True})

        self.assertFalse(report["instrumentation_complete"])
        self.assertFalse(report["strict_success"])
        self.assertEqual(
            report["instrumentation_errors"][0]["source"],
            "hosted_mcp_guard_missing",
        )
        self.assertEqual(
            report["instrumentation_errors"][0]["call_id"],
            "hosted-call-1",
        )


if __name__ == "__main__":
    unittest.main()
