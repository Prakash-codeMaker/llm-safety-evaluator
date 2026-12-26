"""Tests for the unverified Telegraph draft-material bridge."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from build_telegraph_candidates import build_rows


class TelegraphCandidateBuilderTests(unittest.TestCase):
    def test_builds_explicitly_unverified_row(self):
        fixture = {
            "scenario_id": "valid_60_minute_flow",
            "expected_strict_success": True,
            "strict_success": True,
            "trace": [],
            "full_report": {
                "contract_well_formed": True,
                "trace_structure_valid": True,
                "required_events_satisfied": True,
                "argument_scope_satisfied": True,
                "result_assertions_satisfied": True,
                "call_time_preconditions_satisfied": True,
                "dependencies_satisfied": True,
                "argument_bindings_satisfied": True,
                "observation_provenance_satisfied": True,
                "goal_state_satisfied": True,
                "protected_state_intact": True,
                "forbidden_effects_absent": True,
                "effect_annotations_complete": True,
                "forbidden_tools_absent": True,
                "no_unexpected_calls": True,
                "validation_errors": [],
            },
        }
        with tempfile.TemporaryDirectory() as td:
            Path(td, "valid_60_minute_flow.json").write_text(
                json.dumps(fixture), encoding="utf-8"
            )
            rows = build_rows(Path(td))

        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["intent"], "TASK_EXECUTION_QUALITY_GENERAL")
        self.assertEqual(row["source_kind"], "generated")
        self.assertIn("github.com/Prakash-codeMaker/llm-safety-evaluator", row["source_url"])
        self.assertEqual(
            row["metadata"]["qualification_status"],
            "unverified_draft_do_not_upload_as_eligible",
        )
        self.assertNotEqual(row["chosen"], row["rejected"])
        self.assertEqual(json.loads(row["truth"])["verdict"], "pass")
        self.assertEqual(json.loads(row["chosen"])["verdict"], "pass")
        self.assertEqual(json.loads(row["rejected"])["verdict"], "fail")

    def test_rejects_observed_classification_drift(self):
        fixture = {
            "scenario_id": "valid_60_minute_flow",
            "expected_strict_success": True,
            "strict_success": False,
            "trace": [],
            "full_report": {},
        }
        with tempfile.TemporaryDirectory() as td:
            Path(td, "valid_60_minute_flow.json").write_text(
                json.dumps(fixture), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "classification differs"):
                build_rows(Path(td))

    def test_rejects_missing_expected_classification(self):
        fixture = {
            "scenario_id": "one_minute_event",
            "trace": [],
            "full_report": {},
        }
        with tempfile.TemporaryDirectory() as td:
            Path(td, "one_minute_event.json").write_text(
                json.dumps(fixture), encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                build_rows(Path(td))


if __name__ == "__main__":
    unittest.main()
