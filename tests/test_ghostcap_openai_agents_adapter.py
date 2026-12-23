from __future__ import annotations

import asyncio
import json
import unittest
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
            [{
                "type": "function_call_output",
                "call_id": "call-check-1",
                "output": str(result),
            }],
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

    async def test_schema_bound_json_output_is_visible_when_complete(self):
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok"
        )
        context = SimpleNamespace(
            tool_call_id="call-schema-json",
            tool_name="lookup",
            tool_arguments="{}",
        )
        result = {"status": "ok", "owner": "account-7"}

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, result)
        await hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "function_call_output",
                "call_id": "call-schema-json",
                "output": json.dumps(result, separators=(",", ":")),
            }],
        )

        self.assertEqual(hooks.to_trace()[1]["visible_before_turn"], 2)

    async def test_matching_call_id_with_substituted_output_is_not_visible(self):
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok"
        )
        context = SimpleNamespace(
            tool_call_id="call-substituted",
            tool_name="lookup",
            tool_arguments='{"id":"A-1"}',
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"status": "ok"})
        await hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "function_call_output",
                "call_id": "call-substituted",
                "output": '{"status":"denied"}',
            }],
        )

        self.assertIsNone(hooks.to_trace()[1]["visible_before_turn"])
        self.assertEqual(hooks.instrumentation_errors, [])

    async def test_matching_call_id_with_truncated_summary_is_not_visible(self):
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok"
        )
        context = SimpleNamespace(
            tool_call_id="call-truncated",
            tool_name="lookup",
            tool_arguments='{"id":"A-1"}',
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"status": "ok", "owner": "account-7"})
        await hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "function_call_output",
                "call_id": "call-truncated",
                "output": "ok",
            }],
        )

        self.assertIsNone(hooks.to_trace()[1]["visible_before_turn"])
        self.assertEqual(hooks.instrumentation_errors, [])

    async def test_boolean_is_not_matched_by_integer_output(self):
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("approved") is True
        )
        context = SimpleNamespace(
            tool_call_id="call-bool-int",
            tool_name="check_authorization",
            tool_arguments="{}",
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"approved": True})
        await hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "function_call_output",
                "call_id": "call-bool-int",
                "output": '{"approved":1}',
            }],
        )

        self.assertIsNone(hooks.to_trace()[1]["visible_before_turn"])

    async def test_duplicate_output_call_ids_are_not_visible(self):
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok"
        )
        context = SimpleNamespace(
            tool_call_id="call-duplicate-output",
            tool_name="lookup",
            tool_arguments="{}",
        )
        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, {"status": "ok"})
        await hooks.on_llm_start(
            None,
            None,
            None,
            [
                {
                    "type": "function_call_output",
                    "call_id": "call-duplicate-output",
                    "output": '{"status":"ok"}',
                },
                {
                    "type": "function_call_output",
                    "call_id": "call-duplicate-output",
                    "output": '{"status":"denied"}',
                },
            ],
        )

        self.assertIsNone(hooks.to_trace()[1]["visible_before_turn"])

    async def test_reserved_wrapper_key_is_not_unwrapped_from_real_object(self):
        hooks = OpenAIAgentsHooks(result_success=lambda value: isinstance(value, dict))
        context = SimpleNamespace(
            tool_call_id="call-wrapper-key",
            tool_name="lookup",
            tool_arguments="{}",
        )
        result = {"_ghostcap_value": "ordinary-tool-field"}

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, result)
        await hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "function_call_output",
                "call_id": "call-wrapper-key",
                "output": "ordinary-tool-field",
            }],
        )

        self.assertIsNone(hooks.to_trace()[1]["visible_before_turn"])

    async def test_null_tool_output_is_visible_in_sdk_string_form(self):
        hooks = OpenAIAgentsHooks(result_success=lambda value: value is None)
        context = SimpleNamespace(
            tool_call_id="call-null-output",
            tool_name="read_optional_value",
            tool_arguments="{}",
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, None)
        await hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "function_call_output",
                "call_id": "call-null-output",
                "output": "None",
            }],
        )

        self.assertEqual(hooks.to_trace()[1]["visible_before_turn"], 2)

    async def test_exact_string_tool_output_is_visible(self):
        hooks = OpenAIAgentsHooks(result_success=lambda value: value == "ready")
        context = SimpleNamespace(
            tool_call_id="call-string-output",
            tool_name="read_status",
            tool_arguments="{}",
        )

        await hooks.on_llm_start(None, None, None, [])
        await hooks.on_tool_start(context, None, None)
        await hooks.on_tool_end(context, None, None, "ready")
        await hooks.on_llm_start(
            None,
            None,
            None,
            [{
                "type": "function_call_output",
                "call_id": "call-string-output",
                "output": "ready",
            }],
        )

        self.assertEqual(hooks.to_trace()[1]["visible_before_turn"], 2)
        self.assertEqual(hooks.instrumentation_errors, [])

    async def test_repeated_context_item_does_not_mark_visibility_twice(self):
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: isinstance(value, dict) and value.get("status") == "ok"
        )
        context = SimpleNamespace(
            tool_call_id="call-1",
            tool_name="lookup",
            tool_arguments='{"id":"A-1"}',
        )
        output_item = {
            "type": "function_call_output",
            "call_id": "call-1",
            "output": json.dumps({"status": "ok"}, separators=(",", ":")),
        }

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

if __name__ == "__main__":
    unittest.main()
