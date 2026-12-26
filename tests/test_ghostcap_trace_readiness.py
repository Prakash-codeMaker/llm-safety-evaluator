"""Tests for enriched evidence context and the 12-field readiness auditor."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from ghostcap_v06.recorder import TraceRecorder
from ghostcap_v06.trace_readiness import audit_trace_readiness
from ghostcap_v06.scorer import evaluate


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
        self.assertEqual(report["profile"], "enforcement-ready-12-field")
        self.assertEqual(report["overall_field_coverage"], 1.0)
        self.assertTrue(report["complete_profile"])
        self.assertEqual(report["counts"]["complete_call_count"], 1)
        self.assertIn("not authenticated", report["interpretation"])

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
        self.assertTrue(any("valid UTC RFC 3339" in item for item in report["validation_errors"]))


if __name__ == "__main__":
    unittest.main()
