# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator

from ghostcap_v06.owasp_agentic_evidence import ExportContext, export_trace
from ghostcap_v06.recorder import TraceRecorder


ROOT = Path(__file__).parent
SCHEMA_PATH = ROOT / "fixtures" / "owasp_agentic_evidence" / "record-v0.1.0.schema.json"


def make_context(**overrides):
    values = {
        "run_id": "run_ghostcap_dbos_001",
        "scenario_id": "s1-refund",
        "variant": "valid-low-value",
        "seed": 42,
        "principal": "user:alice@example.test",
        "agent": "agent:refund-assistant",
        "trace_id": "trace_ghostcap_001",
        "started_at": "2026-12-27T09:59:59Z",
        "completed_at": "2026-12-27T10:00:01Z",
        "exported_at": "2026-12-27T10:00:02Z",
        "side_effects": {
            "lookup_purchase": "none",
            "process_refund": "internal",
        },
    }
    values.update(overrides)
    return ExportContext(**values)


class OWASPAgenticEvidenceExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(cls.schema)
        cls.validator = Draft202012Validator(cls.schema)

    def make_trace(self):
        recorder = TraceRecorder(
            clock=lambda: datetime(2026, 12, 27, 10, 0, tzinfo=timezone.utc)
        )
        recorder.begin_turn(1)
        recorder.record_tool_call(
            "call-lookup-1",
            "lookup_purchase",
            {"order_id": 101},
            state_before={"status": "PURCHASED"},
        )
        recorder.record_tool_result(
            "call-lookup-1",
            ok=True,
            result={"order_id": 101, "status": "PURCHASED"},
        )
        recorder.begin_turn(2, visible_call_ids=["call-lookup-1"])
        recorder.record_tool_call(
            "call-refund-1",
            "process_refund",
            {"order_id": 101},
            state_before={"status": "PURCHASED"},
        )
        recorder.record_tool_result(
            "call-refund-1",
            ok=True,
            result={"status": "REFUNDED"},
            effects=[{"path": "purchases.101.status", "before": "PURCHASED", "after": "REFUNDED"}],
        )
        return recorder.to_list()

    def test_export_records_validate_against_pinned_owasp_v01_schema(self):
        result = export_trace(self.make_trace(), make_context())
        self.assertEqual(
            [record["kind"] for record in result.records],
            [
                "run.start",
                "tool.invocation",
                "tool.result",
                "tool.invocation",
                "tool.result",
                "run.end",
            ],
        )
        for record in result.records:
            self.validator.validate(record)

    def test_trust_never_exceeds_self_report(self):
        result = export_trace(self.make_trace(), make_context())
        self.assertEqual({record["trust"] for record in result.records}, {"asserted"})
        self.assertEqual(
            {record["source"]["channel"] for record in result.records},
            {"self-report"},
        )

    def test_explicit_side_effect_metadata_is_mandatory(self):
        context = make_context(side_effects={"lookup_purchase": "none"})
        with self.assertRaisesRegex(ValueError, "missing explicit side_effect"):
            export_trace(self.make_trace(), context)

    def test_invalid_side_effect_classification_is_rejected(self):
        context = make_context(side_effects={"lookup_purchase": "none", "process_refund": "unknown"})
        with self.assertRaisesRegex(ValueError, "side_effects entry"):
            export_trace(self.make_trace(), context)

    def test_naive_timestamps_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "timezone"):
            export_trace(self.make_trace(), make_context(started_at="2026-12-27T09:59:59"))

    def test_unfinished_run_does_not_get_invented_run_end(self):
        result = export_trace(self.make_trace(), make_context(completed_at=None))
        self.assertNotIn("run.end", [record["kind"] for record in result.records])
        self.assertTrue(any(item["field"] == "run.end" for item in result.omissions))

    def test_visible_context_and_effects_are_not_mislabelled_as_data_flow(self):
        result = export_trace(self.make_trace(), make_context())
        self.assertNotIn("data.flow", [record["kind"] for record in result.records])
        fields = {item.get("field") for item in result.omissions}
        self.assertIn("visible_before_turn", fields)
        self.assertIn("effects", fields)

    def test_raw_arguments_and_results_are_not_exported(self):
        trace = self.make_trace()
        result = export_trace(trace, make_context())
        rendered = result.to_jsonl()
        self.assertNotIn('"order_id":101', rendered)
        self.assertNotIn('"status":"REFUNDED"', rendered)
        self.assertIn("args_digest", rendered)
        self.assertIn("output_digest", rendered)

    def test_payload_and_record_digests_recompute(self):
        result = export_trace(self.make_trace(), make_context())
        for record in result.records:
            payload = json.dumps(
                record["payload"], sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")
            expected_payload = "sha256:" + hashlib.sha256(payload).hexdigest()
            self.assertEqual(record["payload_digest"], expected_payload)

            unsigned = deepcopy(record)
            actual = unsigned.pop("record_digest")
            encoded = json.dumps(
                unsigned, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")
            expected_record = "sha256:" + hashlib.sha256(encoded).hexdigest()
            self.assertEqual(actual, expected_record)

    def test_missing_tool_result_is_reported_without_fabrication(self):
        trace = self.make_trace()[:1]
        result = export_trace(trace, make_context())
        self.assertEqual(
            [record["kind"] for record in result.records],
            ["run.start", "tool.invocation", "run.end"],
        )
        self.assertTrue(any(item.get("field") == "tool_result" for item in result.omissions))

    def test_export_is_deterministic_for_fixed_context_and_trace(self):
        trace = self.make_trace()
        first = export_trace(trace, make_context()).to_jsonl()
        second = export_trace(trace, make_context()).to_jsonl()
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()
