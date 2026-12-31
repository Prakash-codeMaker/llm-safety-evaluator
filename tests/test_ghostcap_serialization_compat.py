# SPDX-License-Identifier: Apache-2.0
"""Provider-free serialization contract tests for GHOSTCAP adapters."""

from __future__ import annotations

import unittest
from enum import Enum
from types import SimpleNamespace

from pydantic import BaseModel

from ghostcap_v06.google_adk_adapter import (
    GoogleADKAdapter,
    _json_value as google_json_value,
    _object_value as google_object_value,
)
from ghostcap_v06.openai_agents_adapter import (
    OpenAIAgentsAdapter,
    _json_value as openai_json_value,
    _result_object as openai_result_object,
)
from ghostcap_v06.pydantic_ai_adapter import (
    _json_value as pydantic_ai_json_value,
    _result_object as pydantic_ai_result_object,
    _serialize_tool_result,
)
from ghostcap_v06.scorer import evaluate


class Permission(Enum):
    READ = "read"
    WRITE = "write"


class NestedPayload(BaseModel):
    permissions: dict[Permission, dict[Permission, str]]


class StructuredPayload(BaseModel):
    nested: NestedPayload


SERIALIZERS = (
    ("OpenAI Agents", openai_json_value),
    ("Pydantic AI", pydantic_ai_json_value),
    ("Google ADK", google_json_value),
)


def _serialization_contract() -> dict:
    return {
        "schema_version": "0.6.0",
        "task_id": "serialization-capture",
        "required_events": [
            {
                "id": "write",
                "tool": "write_record",
                "arguments": {},
                # Empty result assertions are intentional: an unscoreable
                # result must fail because capture failed, not because this
                # test happened to expect a particular result field.
                "result": {},
            }
        ],
        "goal_state": {"record.status": "written"},
    }


def _assert_failed_capture_cannot_score(trace: list[dict]) -> None:
    score = evaluate(
        _serialization_contract(),
        trace,
        initial_state={},
        final_state={"record": {"status": "written"}},
    )
    assert score["trace_structure_valid"], score
    assert score["goal_state_satisfied"], score
    assert not score["result_assertions_satisfied"], score
    assert not score["strict_success"], score


class SerializationCompatibilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.payload = StructuredPayload(
            nested=NestedPayload(
                permissions={
                    Permission.READ: {Permission.WRITE: "allowed"},
                }
            )
        )

    def test_python_dump_retains_enum_keys_but_json_dump_normalizes_them(self):
        python_dump = self.payload.model_dump(mode="python")
        json_dump = self.payload.model_dump(mode="json")

        python_key = next(iter(python_dump["nested"]["permissions"]))
        json_key = next(iter(json_dump["nested"]["permissions"]))
        self.assertIs(type(python_key), Permission)
        self.assertEqual(json_key, "read")
        self.assertIs(type(json_key), str)
        self.assertEqual(
            json_dump,
            {"nested": {"permissions": {"read": {"write": "allowed"}}}},
        )

    def test_all_adapters_use_json_mode_for_structured_pydantic_models(self):
        expected = {"nested": {"permissions": {"read": {"write": "allowed"}}}}
        for name, serializer in SERIALIZERS:
            with self.subTest(adapter=name):
                self.assertEqual(serializer(self.payload), expected)

    def test_raw_enum_mapping_keys_are_rejected_at_every_nesting_level(self):
        values = (
            {Permission.READ: "allowed"},
            {"outer": {Permission.READ: "allowed"}},
            {Permission.READ: {Permission.WRITE: "allowed"}},
        )
        for name, serializer in SERIALIZERS:
            for value in values:
                with self.subTest(adapter=name, value=value):
                    with self.assertRaisesRegex(TypeError, "built-in strings"):
                        serializer(value)

    def test_string_subclass_mapping_keys_are_rejected(self):
        class StringKey(str):
            pass

        raw_mapping = {StringKey("read"): "allowed"}
        for name, serializer in SERIALIZERS:
            with self.subTest(adapter=name):
                with self.assertRaisesRegex(TypeError, "built-in strings"):
                    serializer(raw_mapping)

    def test_result_object_helpers_reject_raw_enum_keys(self):
        raw_mapping = {"permissions": {Permission.READ: "allowed"}}
        for name, serializer in (
            ("OpenAI Agents", openai_result_object),
            ("Pydantic AI", pydantic_ai_result_object),
            ("Google ADK", google_object_value),
        ):
            with self.subTest(adapter=name):
                with self.assertRaisesRegex(TypeError, "built-in strings"):
                    serializer(raw_mapping)

    def test_model_export_exception_keeps_the_completed_tool_outcome(self):
        class BrokenExport:
            def model_dump(self, *, mode):
                raise RuntimeError("synthetic export error")

        captured, ok, error = _serialize_tool_result(BrokenExport())
        self.assertFalse(ok)
        self.assertIsInstance(error, RuntimeError)
        self.assertEqual(captured["execution_status"], "succeeded")
        self.assertEqual(captured["serialization_status"], "failed")

    def test_pydantic_ai_result_capture_returns_explicit_fail_closed_marker(self):
        raw_mapping = {"permissions": {Permission.READ: "allowed"}}
        captured, capture_ok, error = _serialize_tool_result(raw_mapping)

        self.assertFalse(capture_ok)
        self.assertIsInstance(error, TypeError)
        self.assertEqual(
            captured,
            {
                "outcome": "result_not_serialized",
                "result_type": "dict",
                "execution_status": "succeeded",
                "serialization_status": "failed",
            },
        )
        trace = [
            {
                "seq": 1,
                "kind": "tool_call",
                "call_id": "pydantic-call",
                "turn_index": 1,
                "tool": "write_record",
                "arguments": {},
            },
            {
                "seq": 2,
                "kind": "tool_result",
                "call_id": "pydantic-call",
                "ok": capture_ok,
                "result": captured,
                "visible_before_turn": None,
            },
        ]
        _assert_failed_capture_cannot_score(trace)


try:
    from agents import Agent, Runner
    from agents.testing import ScriptedModel, assistant_message, function_call
    OPENAI_AGENTS_AVAILABLE = True
except ImportError:
    Agent = Runner = ScriptedModel = assistant_message = function_call = None  # type: ignore[assignment]
    OPENAI_AGENTS_AVAILABLE = False


@unittest.skipUnless(OPENAI_AGENTS_AVAILABLE, "install the OpenAI Agents SDK compatibility extra")
class OpenAIAgentsSerializationCaptureTests(unittest.TestCase):
    def test_unserializable_completed_tool_result_is_not_scoreable(self):
        adapter = OpenAIAgentsAdapter()
        call_id = "enum-result-call"
        adapter.recorder.begin_turn(1)
        adapter.recorder.record_tool_call(call_id, "write_record", {})
        adapter._pending_call_ids.add(call_id)
        adapter._call_evidence[call_id] = {
            "tool": "write_record",
            "arguments": {},
            "state_before": None,
        }

        adapter._on_tool_end(
            SimpleNamespace(tool_call_id=call_id, tool_name="write_record"),
            {Permission.READ: "allowed"},
        )
        trace = adapter.to_trace()
        result = trace[1]

        self.assertFalse(result["ok"])
        self.assertEqual(result["result"]["execution_status"], "succeeded")
        self.assertEqual(result["result"]["serialization_status"], "failed")
        self.assertEqual(adapter.diagnostics[-1]["stage"], "tool_result_sanitizer")
        _assert_failed_capture_cannot_score(trace)


class GoogleADKSerializationCaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_unserializable_completed_tool_result_is_not_scoreable(self):
        adapter = GoogleADKAdapter()
        call_id = "adk-enum-result-call"
        tool = SimpleNamespace(name="write_record")
        context = SimpleNamespace(function_call_id=call_id)
        adapter.recorder.begin_turn(1)

        await adapter.before_tool_callback(tool, {}, context)
        await adapter.after_tool_callback(
            tool, {}, context, {Permission.READ: "allowed"}
        )
        trace = adapter.recorder.to_list()
        result = trace[1]

        self.assertFalse(result["ok"])
        self.assertEqual(result["result"]["execution_status"], "succeeded")
        self.assertEqual(result["result"]["serialization_status"], "failed")
        self.assertEqual(adapter.omissions[-1]["field"], "tool.result")
        _assert_failed_capture_cannot_score(trace)


if __name__ == "__main__":
    unittest.main()
