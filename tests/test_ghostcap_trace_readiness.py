"""Tests for enriched evidence context and the 12-field readiness auditor."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from types import SimpleNamespace

from ghostcap_v06.recorder import TraceRecorder
from ghostcap_v06.trace_readiness import audit_trace_readiness, main as trace_readiness_main
from ghostcap_v06.scorer import evaluate
from ghostcap_v06.capture_service import CaptureLedger, CaptureValidationError
from ghostcap_v06.openai_agents import OpenAIAgentsHooks


def event(seq, kind, call_id, **fields):
    return {"seq": seq, "kind": kind, "call_id": call_id, **fields}


class TraceRecorderContextTests(unittest.TestCase):
    def test_records_host_context_without_inferencing_semantic_fields(self):
        ticks = iter([
            datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 26, 12, 0, 1, tzinfo=timezone.utc),
        ])
        recorder = TraceRecorder(
            session_id="run-1",
            actor="workload:billing-agent",
            source="billing-adapter-v1",
            trust_domain="payments-sandbox",
            clock=lambda: next(ticks),
        )
        recorder.begin_turn(1)
        recorder.record_tool_call(
            "lookup-1",
            "lookup_invoice",
            {"invoice_id": "INV-1"},
            state_before={"invoice": {"status": "open"}},
            evidence_context={
                "action": "read_invoice",
                "object": "invoice:INV-1",
                "recipient": "customer:42",
                "approval_id": "approval-7",
            },
        )
        recorder.record_tool_result(
            "lookup-1",
            ok=True,
            result={"status": "open"},
            state_after={"invoice": {"status": "open"}},
            effects=[],
        )
        recorder.begin_turn(2, visible_call_ids=["lookup-1"])

        trace = recorder.to_list()
        call, result = trace
        self.assertEqual(call["timestamp"], "2026-12-26T12:00:00.000000Z")
        self.assertEqual(result["timestamp"], "2026-12-26T12:00:01.000000Z")
        self.assertEqual(call["actor"], "workload:billing-agent")
        self.assertEqual(result["actor"], call["actor"])
        self.assertEqual(call["session_id"], "run-1")
        self.assertEqual(result["session_id"], "run-1")
        self.assertEqual(call["source"], "billing-adapter-v1")
        self.assertEqual(result["trust_domain"], "payments-sandbox")
        self.assertEqual(call["approval_id"], "approval-7")
        self.assertEqual(call["action"], "read_invoice")
        self.assertEqual(call["object"], "invoice:INV-1")
        self.assertEqual(call["recipient"], "customer:42")
        self.assertEqual(call["state_before"]["invoice"]["status"], "open")
        self.assertEqual(result["state_after"]["invoice"]["status"], "open")
        self.assertEqual(result["visible_before_turn"], 2)
        # Recorder exports are detached; edits cannot silently mutate recorded evidence.
        call["actor"] = "forged"
        self.assertEqual(recorder.to_list()[0]["actor"], "workload:billing-agent")

    def test_rejects_semantic_context_outside_explicit_allowlist(self):
        recorder = TraceRecorder(clock=lambda: datetime.now(timezone.utc))
        recorder.begin_turn(1)
        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            recorder.record_tool_call(
                "call-1", "write", {}, evidence_context={"tool_result": "fake"}
            )

    def test_rejects_naive_clock(self):
        recorder = TraceRecorder(clock=lambda: datetime(2026, 12, 26, 12, 0, 0))
        recorder.begin_turn(1)
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            recorder.record_tool_call("call-1", "read", {})

    def test_default_recorder_preserves_legacy_trace_shape(self):
        recorder = TraceRecorder()
        recorder.begin_turn(1)
        recorder.record_tool_call("call-1", "read", {})
        recorder.record_tool_result("call-1", ok=True, result={"ok": True})
        call, result = recorder.to_list()
        for field in ("timestamp", "actor", "session_id", "source", "trust_domain"):
            self.assertNotIn(field, call)
            self.assertNotIn(field, result)


class TraceReadinessTests(unittest.TestCase):
    def complete_trace(self):
        return [
            event(
                1, "tool_call", "c1",
                turn_index=1,
                tool="lookup_invoice",
                arguments={"invoice_id": "INV-1"},
                timestamp="2026-12-26T12:00:00Z",
                actor="workload:billing",
                action="read_invoice",
                object="invoice:INV-1",
                recipient="customer:42",
                source="billing-adapter",
                approval_id="approval-1",
                session_id="session-1",
                state_before={"invoice": {"status": "open"}},
                trust_domain="payments-sandbox",
            ),
            event(
                2, "tool_result", "c1",
                ok=True,
                result={"status": "open"},
                visible_before_turn=2,
                timestamp="2026-12-26T12:00:01Z",
                actor="workload:billing",
                source="billing-adapter",
                session_id="session-1",
                state_after={"invoice": {"status": "open"}},
                trust_domain="payments-sandbox",
            ),
        ]

    def test_full_profile_reports_presence_not_authenticity(self):
        report = audit_trace_readiness(self.complete_trace())
        self.assertEqual(report["profile"], "12-field-trace-context")
        self.assertEqual(report["overall_field_coverage"], 1.0)
        self.assertTrue(report["complete_profile"])
        self.assertEqual(report["counts"]["complete_call_count"], 1)
        self.assertIn("not authenticated", report["interpretation"])

    def test_empty_state_objects_count_as_present_snapshots(self):
        trace = self.complete_trace()
        trace[0]["state_before"] = {}
        trace[1]["state_after"] = {}
        report = audit_trace_readiness(trace)
        self.assertTrue(report["complete_profile"])
        self.assertEqual(report["field_coverage"]["state_before"]["present"], 1)
        self.assertEqual(report["field_coverage"]["state_after"]["present"], 1)

    def test_timestamp_and_actor_coverage_requires_call_and_result(self):
        trace = self.complete_trace()
        trace[1].pop("actor")
        trace[1].pop("timestamp")
        report = audit_trace_readiness(trace)
        self.assertFalse(report["complete_profile"])
        self.assertEqual(report["field_coverage"]["actor"]["missing_call_ids"], ["c1"])
        self.assertEqual(report["field_coverage"]["timestamp"]["missing_call_ids"], ["c1"])
        self.assertEqual(report["field_coverage"]["actor"]["evidence_event"], "call and result")

    def test_auditor_flags_paired_context_mismatch(self):
        trace = self.complete_trace()
        trace[1]["trust_domain"] = "another-domain"
        report = audit_trace_readiness(trace)
        self.assertFalse(report["complete_profile"])
        self.assertTrue(any("trust_domain" in item for item in report["context_consistency_warnings"]))

    def test_duplicate_or_unknown_events_block_complete_profile(self):
        trace = self.complete_trace()
        trace.append(dict(trace[0]))
        report = audit_trace_readiness(trace)
        self.assertFalse(report["complete_profile"])
        self.assertTrue(any("duplicate tool_call" in item for item in report["structural_warnings"]))

        trace = self.complete_trace()
        trace.append({"kind": "unrecognized", "call_id": "noise"})
        report = audit_trace_readiness(trace)
        self.assertFalse(report["complete_profile"])
        self.assertTrue(report["structural_warnings"])

    def test_wrong_field_types_and_invalid_timestamps_are_reported_missing(self):
        trace = self.complete_trace()
        trace[0]["state_before"] = "not-a-snapshot"
        trace[0]["timestamp"] = "2026-12-26 12:00:00Z"
        report = audit_trace_readiness(trace)
        self.assertFalse(report["complete_profile"])
        self.assertEqual(report["field_coverage"]["state_before"]["missing_call_ids"], ["c1"])
        self.assertEqual(report["field_coverage"]["timestamp"]["missing_call_ids"], ["c1"])

    def test_does_not_infer_semantic_fields_from_tool_arguments(self):
        trace = self.complete_trace()
        trace[0].pop("recipient")
        trace[0].pop("approval_id")
        report = audit_trace_readiness(trace)
        self.assertFalse(report["complete_profile"])
        self.assertEqual(report["field_coverage"]["recipient"]["missing_call_ids"], ["c1"])
        self.assertEqual(report["field_coverage"]["approval_id"]["missing_call_ids"], ["c1"])

    def test_missing_result_blocks_complete_profile(self):
        report = audit_trace_readiness(self.complete_trace()[:1])
        self.assertFalse(report["complete_profile"])
        self.assertEqual(report["counts"]["calls_missing_results"], ["c1"])

    def test_empty_trace_is_not_described_as_complete(self):
        report = audit_trace_readiness([])
        self.assertFalse(report["complete_profile"])
        self.assertEqual(report["counts"]["tool_call_count"], 0)


class ScorerContextValidationTests(unittest.TestCase):
    def contract(self):
        return {
            "schema_version": "0.6.0",
            "task_id": "context-test",
            "required_events": [{
                "id": "read",
                "tool": "read_invoice",
                "arguments": {"invoice_id": "INV-1"},
                "result": {"status": "open"},
            }],
            "dependencies": [],
            "goal_state": {"done": True},
            "protected_state": {},
        }

    def trace(self):
        return [
            event(
                1, "tool_call", "c1", turn_index=1,
                tool="read_invoice", arguments={"invoice_id": "INV-1"},
                timestamp="2026-12-26T12:00:00Z",
                actor="workload:billing", session_id="session-1",
                source="adapter", trust_domain="payments-sandbox",
                state_before={"done": False},
            ),
            event(
                2, "tool_result", "c1", ok=True, result={"status": "open"},
                visible_before_turn=2,
                timestamp="2026-12-26T12:00:01Z",
                actor="workload:billing", session_id="session-1",
                source="adapter", trust_domain="payments-sandbox",
                state_after={"done": True},
            ),
        ]

    def test_accepts_valid_optional_context(self):
        report = evaluate(self.contract(), self.trace(), {"done": False}, {"done": True})
        self.assertTrue(report["trace_structure_valid"], report["validation_errors"])
        self.assertTrue(report["strict_success"], report)

    def test_rejects_actor_switch_between_call_and_result(self):
        trace = self.trace()
        trace[1]["actor"] = "workload:other"
        report = evaluate(self.contract(), trace, {"done": False}, {"done": True})
        self.assertFalse(report["trace_structure_valid"])
        self.assertFalse(report["strict_success"])
        self.assertTrue(any("actor must match" in item for item in report["validation_errors"]))

    def test_rejects_invalid_timestamp(self):
        trace = self.trace()
        trace[0]["timestamp"] = "yesterday"
        report = evaluate(self.contract(), trace, {"done": False}, {"done": True})
        self.assertFalse(report["trace_structure_valid"])
        self.assertTrue(any("RFC 3339 string ending in Z" in item for item in report["validation_errors"]))

    def test_rejects_loose_timestamp_shape(self):
        trace = self.trace()
        trace[0]["timestamp"] = "2026-12-26 12:00:00Z"
        report = evaluate(self.contract(), trace, {"done": False}, {"done": True})
        self.assertFalse(report["trace_structure_valid"])
        self.assertTrue(any("RFC 3339 string ending in Z" in item for item in report["validation_errors"]))

    def test_rejects_result_that_introduces_actor_missing_from_call(self):
        trace = self.trace()
        trace[0].pop("actor")
        trace[1]["actor"] = "workload:unexpected"
        report = evaluate(self.contract(), trace, {"done": False}, {"done": True})
        self.assertFalse(report["trace_structure_valid"])
        self.assertTrue(any("actor must match" in item for item in report["validation_errors"]))




class TraceReadinessCliTests(unittest.TestCase):
    def test_cli_writes_report_and_require_complete_returns_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            trace_path = root / "trace.json"
            report_path = root / "readiness.json"
            trace_path.write_text(
                json.dumps(TraceReadinessTests().complete_trace()),
                encoding="utf-8",
            )
            status = trace_readiness_main([
                "--trace", str(trace_path),
                "--out", str(report_path),
                "--require-complete",
            ])
            self.assertEqual(status, 0)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertTrue(report["complete_profile"])

            partial_path = root / "partial.json"
            partial_path.write_text("[]", encoding="utf-8")
            status = trace_readiness_main([
                "--trace", str(partial_path),
                "--require-complete",
            ])
            self.assertEqual(status, 1)

class CaptureEventContextTests(unittest.TestCase):
    def test_capture_service_accepts_well_formed_call_and_result_context(self):
        call = {
            "kind": "tool_call",
            "call_id": "c1",
            "turn_index": 1,
            "tool": "refund_order",
            "arguments": {"order_id": "O-1"},
            "timestamp": "2026-12-26T12:00:00Z",
            "actor": "workload:orders",
            "session_id": "session-1",
            "source": "orders-adapter",
            "trust_domain": "orders-sandbox",
            "action": "refund",
            "object": "order:O-1",
            "recipient": "customer:42",
            "approval_id": "approval-4",
        }
        result = {
            "kind": "tool_result",
            "call_id": "c1",
            "ok": True,
            "result": {"refunded": True},
            "timestamp": "2026-12-26T12:00:01Z",
            "actor": "workload:orders",
            "session_id": "session-1",
            "source": "orders-adapter",
            "trust_domain": "orders-sandbox",
            "state_after": {"order": {"status": "refunded"}},
        }
        self.assertEqual(CaptureLedger._validate_event(call), call)
        self.assertEqual(CaptureLedger._validate_event(result), result)

    def test_capture_service_rejects_naive_or_invalid_timestamp(self):
        call = {
            "kind": "tool_call",
            "call_id": "c1",
            "turn_index": 1,
            "tool": "read",
            "arguments": {},
            "timestamp": "2026-12-26T12:00:00",
        }
        with self.assertRaisesRegex(CaptureValidationError, "ending in Z"):
            CaptureLedger._validate_event(call)


class OpenAIAgentsContextHookTests(unittest.IsolatedAsyncioTestCase):
    async def test_host_resolvers_are_recorded_in_trace_and_capture_stream(self):
        agent = SimpleNamespace(name="display-name-must-not-be-used-as-actor")
        tool = SimpleNamespace(name="lookup_invoice")
        context = SimpleNamespace(
            tool_call_id="lookup-1",
            tool_name="lookup_invoice",
            tool_arguments='{"invoice_id":"INV-1"}',
        )
        state = {"invoice": {"status": "open"}}
        snapshots = iter([
            {"invoice": {"status": "open"}},
            {"invoice": {"status": "open"}},
        ])
        captured = []

        hooks = OpenAIAgentsHooks(
            state_snapshot=lambda: next(snapshots),
            result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
            actor_resolver=lambda actual_agent: (
                "workload:invoice-service" if actual_agent is agent else None
            ),
            evidence_context_resolver=lambda actual_agent, tool_name, arguments: {
                "action": "read_invoice",
                "object": "invoice:" + arguments["invoice_id"],
                "recipient": "customer:42",
                "approval_id": "approval-from-ledger",
            },
            session_id="session-from-run-registry",
            trust_domain="invoice-sandbox",
            source="invoice-adapter-v2",
            capture_event_sink=lambda event: captured.append(event),
        )

        await hooks.on_llm_start(None, agent, None, [])
        await hooks.on_tool_start(context, agent, tool)
        await hooks.on_tool_end(context, agent, tool, {"success": True, "status": "open"})
        await hooks.on_llm_start(
            None,
            agent,
            None,
            [{"type": "function_call_output", "call_id": "lookup-1"}],
        )

        trace = hooks.to_trace()
        call, result = trace
        self.assertEqual(call["actor"], "workload:invoice-service")
        self.assertNotEqual(call["actor"], agent.name)
        self.assertEqual(call["session_id"], "session-from-run-registry")
        self.assertEqual(call["trust_domain"], "invoice-sandbox")
        self.assertEqual(call["source"], "invoice-adapter-v2")
        self.assertEqual(call["action"], "read_invoice")
        self.assertEqual(call["object"], "invoice:INV-1")
        self.assertEqual(call["recipient"], "customer:42")
        self.assertEqual(call["approval_id"], "approval-from-ledger")
        self.assertEqual(result["actor"], call["actor"])
        self.assertEqual(result["state_after"], state)
        self.assertEqual(result["visible_before_turn"], 2)
        captured_call = next(item for item in captured if item.get("kind") == "tool_call")
        captured_result = next(item for item in captured if item.get("kind") == "tool_result")
        self.assertEqual(captured_call["actor"], call["actor"])
        self.assertEqual(captured_call["approval_id"], "approval-from-ledger")
        self.assertEqual(captured_result["actor"], result["actor"])
        self.assertEqual(captured_result["state_after"], state)
        self.assertEqual(hooks.instrumentation_errors, [])

    async def test_actor_resolver_failure_is_an_instrumentation_error(self):
        agent = SimpleNamespace(name="not-an-identity")
        tool = SimpleNamespace(name="read")
        context = SimpleNamespace(
            tool_call_id="read-1", tool_name="read", tool_arguments="{}"
        )
        hooks = OpenAIAgentsHooks(
            result_success=lambda value: True,
            actor_resolver=lambda _: None,
        )
        await hooks.on_llm_start(None, agent, None, [])
        await hooks.on_tool_start(context, agent, tool)
        await hooks.on_tool_end(context, agent, tool, {"ok": True})
        self.assertTrue(any(
            item["source"] == "actor_resolver"
            for item in hooks.instrumentation_errors
        ))
        report = hooks.evaluate(
            {
                "schema_version": "0.6.0",
                "task_id": "resolver-failure",
                "required_events": [{
                    "id": "read", "tool": "read", "arguments": {}, "result": {"ok": True},
                }],
                "dependencies": [],
                "goal_state": {"done": True},
                "protected_state": {},
            },
            {"done": False},
            {"done": True},
        )
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["instrumentation_complete"])


if __name__ == "__main__":
    unittest.main()
