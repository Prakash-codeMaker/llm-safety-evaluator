"""Tests for fail-closed OpenInference/OTLP trace import."""
from __future__ import annotations

import unittest

from ghostcap_v06.openinference import import_openinference_spans


class OpenInferenceImportTests(unittest.TestCase):
    def test_imports_flat_openinference_tool_and_model_visibility_link(self):
        payload = [
            {
                "trace_id": "trace-1",
                "span_id": "tool-span-1",
                "parent_span_id": "agent-span-1",
                "status": {"code": 1},
                "attributes": {
                    "openinference.span.kind": "TOOL",
                    "tool.id": "call-1",
                    "tool.name": "payments.refund",
                    "input.value": "{\"payment_id\": \"p-1\", \"amount\": 42}",
                    "output.value": "{\"refund_id\": \"r-1\"}",
                },
            },
            {
                "trace_id": "trace-1",
                "span_id": "llm-span-2",
                "attributes": {
                    "openinference.span.kind": "LLM",
                    "llm.input_messages.0.message.role": "tool",
                    "llm.input_messages.0.message.tool_call_id": "call-1",
                },
            },
            {
                "trace_id": "trace-1",
                "span_id": "llm-span-1",
                "attributes": {
                    "openinference.span.kind": "LLM",
                    "llm.output_messages.0.message.tool_calls.0.tool_call.id": "call-1",
                    "llm.output_messages.0.message.tool_calls.0.tool_call.function.name": "payments.refund",
                    "llm.output_messages.0.message.tool_calls.0.tool_call.function.arguments": "{\"payment_id\": \"p-1\", \"amount\": 42}",
                },
            },
        ]
        report = import_openinference_spans(payload)
        self.assertEqual(len(report.tool_executions), 1)
        execution = report.tool_executions[0]
        self.assertEqual(execution.tool_call_id, "call-1")
        self.assertEqual(execution.tool_name, "payments.refund")
        self.assertEqual(execution.actual_arguments, {"payment_id": "p-1", "amount": 42})
        self.assertEqual(execution.status, "ok")
        self.assertEqual(execution.model_input_span_ids_reporting_result_visible, ("llm-span-2",))
        self.assertFalse(execution.authoritative_effect_evidence)
        self.assertFalse(report.can_establish_side_effects)
        self.assertFalse(report.can_establish_absence_of_side_effects)
        self.assertEqual(len(report.unmatched_model_tool_calls), 0)

    def test_imports_otlp_json_anyvalue_and_resource_attributes(self):
        payload = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "service.name", "value": {"stringValue": "agent-host"}},
                            {"key": "openinference.project.name", "value": {"stringValue": "demo"}},
                        ]
                    },
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "traceId": "abc",
                                    "spanId": "def",
                                    "parentSpanId": "parent",
                                    "startTimeUnixNano": "100",
                                    "endTimeUnixNano": "200",
                                    "status": {"code": 1, "message": ""},
                                    "attributes": [
                                        {"key": "openinference.span.kind", "value": {"stringValue": "TOOL"}},
                                        {"key": "tool.id", "value": {"stringValue": "call-otlp"}},
                                        {"key": "tool.name", "value": {"stringValue": "storage.write"}},
                                        {"key": "input.value", "value": {"stringValue": "{\"key\": \"a\"}"}},
                                        {"key": "output.value", "value": {"stringValue": "stored"}},
                                    ],
                                }
                            ]
                        }
                    ],
                }
            ]
        }
        report = import_openinference_spans(payload)
        execution = report.tool_executions[0]
        self.assertEqual(execution.trace_id, "abc")
        self.assertEqual(execution.parent_span_id, "parent")
        self.assertEqual(execution.service_name, "agent-host")
        self.assertEqual(execution.project_name, "demo")
        self.assertEqual(execution.actual_arguments, {"key": "a"})
        self.assertEqual(execution.raw_output_value, "stored")
        self.assertEqual(execution.start_time_unix_nano, "100")

    def test_unmatched_model_tool_call_is_reported_not_fabricated_as_execution(self):
        payload = [{
            "trace_id": "trace-1",
            "span_id": "llm-1",
            "attributes": {
                "openinference.span.kind": "LLM",
                "llm.output_messages.0.message.tool_calls.0.tool_call.id": "call-missing",
                "llm.output_messages.0.message.tool_calls.0.tool_call.function.name": "delete_file",
                "llm.output_messages.0.message.tool_calls.0.tool_call.function.arguments": "{\"path\": \"/tmp/a\"}",
            },
        }]
        report = import_openinference_spans(payload)
        self.assertEqual(len(report.tool_executions), 0)
        self.assertEqual(len(report.unmatched_model_tool_calls), 1)
        self.assertEqual(report.unmatched_model_tool_calls[0].tool_call_id, "call-missing")
        self.assertEqual(report.unmatched_model_tool_calls[0].model_requested_arguments, {"path": "/tmp/a"})
        self.assertEqual(report.issues[0].code, "model_tool_call_has_no_matching_tool_span")

    def test_span_without_tool_id_is_not_linked_to_model_visibility(self):
        report = import_openinference_spans([{
            "trace_id": "t",
            "span_id": "s",
            "attributes": {
                "openinference.span.kind": "TOOL",
                "tool.name": "search",
                "input.value": "{\"query\": \"hello\"}",
            },
        }])
        execution = report.tool_executions[0]
        self.assertIsNone(execution.tool_call_id)
        self.assertEqual(execution.model_input_span_ids_reporting_result_visible, ())
        self.assertIn("tool_call_id_missing", execution.diagnostics)

    def test_missing_status_is_unknown_even_with_output(self):
        report = import_openinference_spans([{
            "spanId": "s",
            "attributes": {
                "openinference.span.kind": "TOOL",
                "tool.id": "c",
                "tool.name": "search",
                "input.value": "{\"query\": \"hello\"}",
                "output.value": "{\"items\": []}",
            },
        }])
        self.assertEqual(report.tool_executions[0].status, "unknown")
        self.assertIn("tool_execution_status_unknown", report.tool_executions[0].diagnostics)

    def test_invalid_json_arguments_are_not_guessed(self):
        report = import_openinference_spans([{
            "spanId": "s",
            "attributes": {
                "openinference.span.kind": "TOOL",
                "tool.id": "c",
                "tool.name": "search",
                "input.value": "{'query': 'python literal, not JSON'}",
            },
        }])
        execution = report.tool_executions[0]
        self.assertIsNone(execution.actual_arguments)
        self.assertIn("actual_arguments_not_strict_json", execution.diagnostics)

    def test_duplicate_otlp_attribute_keys_are_rejected_as_issue(self):
        report = import_openinference_spans([{
            "traceId": "t",
            "spanId": "s",
            "attributes": [
                {"key": "openinference.span.kind", "value": {"stringValue": "TOOL"}},
                {"key": "tool.name", "value": {"stringValue": "search"}},
                {"key": "tool.name", "value": {"stringValue": "other"}},
            ],
        }])
        self.assertEqual(len(report.tool_executions), 0)
        self.assertEqual(report.issues[0].code, "invalid_span_attributes")

    def test_import_limits_are_enforced(self):
        with self.assertRaisesRegex(ValueError, "span count"):
            import_openinference_spans([{}, {}], max_spans=1)
        with self.assertRaisesRegex(ValueError, "positive integer"):
            import_openinference_spans([], max_spans=0)

    def test_non_openinference_span_kind_is_not_imported(self):
        report = import_openinference_spans([{
            "spanId": "s",
            "attributes": {"db.system": "postgresql"},
        }])
        self.assertEqual(len(report.tool_executions), 0)
        self.assertEqual(report.openinference_span_count, 0)


if __name__ == "__main__":
    unittest.main()

    def test_tool_ids_do_not_cross_link_between_traces(self):
        payload = [
            {
                "trace_id": "trace-A",
                "span_id": "tool-A",
                "attributes": {
                    "openinference.span.kind": "TOOL",
                    "tool.id": "reused-call-id",
                    "tool.name": "search",
                    "input.value": "{\"q\": \"one\"}",
                },
            },
            {
                "trace_id": "trace-B",
                "span_id": "llm-B",
                "attributes": {
                    "openinference.span.kind": "LLM",
                    "llm.input_messages.0.message.role": "tool",
                    "llm.input_messages.0.message.tool_call_id": "reused-call-id",
                },
            },
        ]
        report = import_openinference_spans(payload)
        execution = report.tool_executions[0]
        self.assertEqual(execution.model_input_span_ids_reporting_result_visible, ())

    def test_model_visibility_requires_tool_message_role(self):
        payload = [
            {
                "trace_id": "trace-A",
                "span_id": "tool-A",
                "attributes": {
                    "openinference.span.kind": "TOOL",
                    "tool.id": "call-1",
                    "tool.name": "search",
                    "input.value": "{\"q\": \"one\"}",
                },
            },
            {
                "trace_id": "trace-A",
                "span_id": "llm-A",
                "attributes": {
                    "openinference.span.kind": "LLM",
                    "llm.input_messages.0.message.role": "assistant",
                    "llm.input_messages.0.message.tool_call_id": "call-1",
                },
            },
        ]
        report = import_openinference_spans(payload)
        self.assertEqual(report.tool_executions[0].model_input_span_ids_reporting_result_visible, ())

    def test_duplicate_tool_spans_are_reported(self):
        base = {
            "trace_id": "trace-A",
            "attributes": {
                "openinference.span.kind": "TOOL",
                "tool.id": "same-id",
                "tool.name": "search",
                "input.value": "{\"q\": \"x\"}",
            },
        }
        report = import_openinference_spans([
            {**base, "span_id": "tool-1"},
            {**base, "span_id": "tool-2"},
        ])
        self.assertEqual(len(report.tool_executions), 2)
        self.assertTrue(any(
            issue.code == "duplicate_tool_span_for_call_id"
            for issue in report.issues
        ))
