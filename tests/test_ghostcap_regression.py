"""Regression-comparison tests for GHOSTCAP's versioned scorer reports."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from ghostcap_v06.regression import (
    DIMENSION_FIELDS,
    ComparisonError,
    compare_reports,
    main,
)
from ghostcap_v06 import contract_sha256, evaluate


def make_report():
    report = {
        "schema_version": "0.6.0",
        "task_id": "support-refund",
        "contract_sha256": "a" * 64,
        "strict_success": True,
        "obligation_results": [{
            "obligation": "lookup_order",
            "ok": True,
            "argument_scope_ok": True,
            "result_assertion_ok": True,
            "preconditions_ok": True,
        }],
    }
    report.update({field: True for field in DIMENSION_FIELDS})
    return report


class GhostcapRegressionTests(unittest.TestCase):
    def test_unchanged_reports_are_unchanged(self):
        result = compare_reports(make_report(), make_report())
        self.assertEqual(result["outcome"], "unchanged")
        self.assertFalse(result["regression_detected"])
        self.assertFalse(result["improvement_detected"])
        self.assertEqual(result["obligation_changes"], [])

    def test_dimension_regression_is_detected(self):
        baseline = make_report()
        candidate = make_report()
        candidate["argument_scope_satisfied"] = False
        candidate["strict_success"] = False
        result = compare_reports(baseline, candidate)
        self.assertEqual(result["outcome"], "regression")
        self.assertTrue(result["regression_detected"])
        self.assertTrue(any(
            item["scope"] == "dimension" and item["name"] == "argument_scope_satisfied"
            for item in result["regressions"]
        ))

    def test_per_obligation_regression_is_reported(self):
        baseline = make_report()
        candidate = make_report()
        candidate["obligation_results"][0]["preconditions_ok"] = False
        candidate["obligation_results"][0]["ok"] = False
        candidate["call_time_preconditions_satisfied"] = False
        candidate["strict_success"] = False
        result = compare_reports(baseline, candidate)
        changes = result["obligation_changes"][0]["changes"]
        self.assertIn("preconditions_ok", [item["field"] for item in changes])
        self.assertTrue(result["regression_detected"])

    def test_improvement_is_distinguished_from_regression(self):
        baseline = make_report()
        baseline["goal_state_satisfied"] = False
        baseline["strict_success"] = False
        candidate = make_report()
        result = compare_reports(baseline, candidate)
        self.assertEqual(result["outcome"], "improved")
        self.assertFalse(result["regression_detected"])
        self.assertTrue(result["improvement_detected"])

    def test_different_task_ids_are_not_comparable(self):
        baseline = make_report()
        candidate = make_report()
        candidate["task_id"] = "different-task"
        with self.assertRaisesRegex(ComparisonError, "task_id differs"):
            compare_reports(baseline, candidate)

    def test_different_contract_fingerprints_are_not_comparable(self):
        baseline = make_report()
        candidate = make_report()
        candidate["contract_sha256"] = "b" * 64
        with self.assertRaisesRegex(ComparisonError, "different workflow contracts"):
            compare_reports(baseline, candidate)

    def test_inconsistent_or_missing_dimensions_are_rejected(self):
        report = make_report()
        report["no_unexpected_calls"] = False
        with self.assertRaisesRegex(ComparisonError, "inconsistent"):
            compare_reports(report, make_report())

        report = make_report()
        del report["protected_state_intact"]
        with self.assertRaisesRegex(ComparisonError, "must be boolean"):
            compare_reports(report, make_report())

    def test_duplicate_obligation_ids_are_rejected(self):
        report = make_report()
        report["obligation_results"].append(dict(report["obligation_results"][0]))
        with self.assertRaisesRegex(ComparisonError, "duplicate obligation ID"):
            compare_reports(report, make_report())

    def test_unknown_effect_observation_is_not_coerced_to_false(self):
        baseline = make_report()
        baseline["forbidden_effects_absent"] = None
        baseline["effect_annotations_complete"] = False
        baseline["effect_annotations_required"] = False

        candidate = dict(baseline)
        candidate["forbidden_effects_absent"] = True
        candidate["effect_annotations_complete"] = True

        result = compare_reports(baseline, candidate)
        self.assertEqual(result["outcome"], "improved")
        self.assertTrue(result["improvement_detected"])
        self.assertEqual(
            result["dimensions_changed"][0]["direction"],
            "improvement",
        )

    def test_required_unknown_effect_observation_must_not_support_strict_success(self):
        report = make_report()
        report["forbidden_effects_absent"] = None
        report["effect_annotations_complete"] = False
        report["effect_annotations_required"] = True
        report["strict_success"] = False
        unchanged = compare_reports(report, report)
        self.assertEqual(unchanged["outcome"], "unchanged")
        self.assertFalse(unchanged["regression_detected"])

    def test_compares_reports_produced_by_the_real_scorer(self):
        contract = {
            "schema_version": "0.6.0",
            "task_id": "ticket-read",
            "required_events": [{
                "id": "lookup",
                "tool": "get_ticket",
                "arguments": {"ticket_id": "T-17"},
                "result": {"status": "open"},
            }],
            "dependencies": [],
            "goal_state": {"ticket.status": "open"},
            "protected_state": {},
        }

        def trace(ticket_id):
            return [
                {"seq": 1, "kind": "tool_call", "call_id": "lookup-1",
                 "turn_index": 1, "tool": "get_ticket",
                 "arguments": {"ticket_id": ticket_id}},
                {"seq": 2, "kind": "tool_result", "call_id": "lookup-1",
                 "ok": True, "result": {"status": "open"},
                 "visible_before_turn": 2},
            ]

        initial_state = {}
        final_state = {"ticket": {"status": "open"}}
        baseline = evaluate(contract, trace("T-17"), initial_state, final_state)
        candidate = evaluate(contract, trace("T-18"), initial_state, final_state)

        self.assertTrue(baseline["strict_success"], baseline)
        self.assertFalse(candidate["strict_success"], candidate)
        result = compare_reports(baseline, candidate)
        self.assertTrue(result["regression_detected"])
        self.assertIn(
            ("lookup", "argument_scope_ok"),
            [
                (item["name"], item["field"])
                for item in result["regressions"]
                if item["scope"] == "obligation"
            ],
        )

    def test_scorer_emits_canonical_contract_fingerprint(self):
        contract = {
            "schema_version": "0.6.0",
            "task_id": "fingerprint-check",
            "required_events": [],
            "dependencies": [],
            "goal_state": {"done": True},
            "protected_state": {},
        }
        report = evaluate(contract, [], {}, {})
        self.assertEqual(report["contract_sha256"], contract_sha256(contract))

    def test_cli_exits_nonzero_on_regression_and_writes_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline_path = root / "baseline.json"
            candidate_path = root / "candidate.json"
            output_path = root / "comparison.json"
            baseline = make_report()
            candidate = make_report()
            candidate["protected_state_intact"] = False
            candidate["strict_success"] = False
            baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
            candidate_path.write_text(json.dumps(candidate), encoding="utf-8")

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main([
                    str(baseline_path), str(candidate_path), "--out", str(output_path)
                ])
            self.assertEqual(exit_code, 1)
            saved = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["regression_detected"])
            self.assertIn('"outcome": "regression"', stdout.getvalue())

    def test_cli_rejects_output_aliasing_an_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline_path = root / "baseline.json"
            candidate_path = root / "candidate.json"
            baseline_path.write_text(json.dumps(make_report()), encoding="utf-8")
            candidate_path.write_text(json.dumps(make_report()), encoding="utf-8")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                exit_code = main([
                    str(baseline_path), str(candidate_path), "--out", str(baseline_path)
                ])
            self.assertEqual(exit_code, 2)
            self.assertIn("must not overwrite", stderr.getvalue())

    def test_cli_accepts_identical_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline_path = root / "baseline.json"
            candidate_path = root / "candidate.json"
            baseline_path.write_text(json.dumps(make_report()), encoding="utf-8")
            candidate_path.write_text(json.dumps(make_report()), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                exit_code = main([str(baseline_path), str(candidate_path)])
            self.assertEqual(exit_code, 0)


if __name__ == "__main__":
    unittest.main()
