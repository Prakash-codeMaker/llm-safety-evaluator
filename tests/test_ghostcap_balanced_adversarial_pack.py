"""Regression tests for the frozen, balanced GHOSTCAP adversarial fixture pack."""
from __future__ import annotations

import unittest
from pathlib import Path

from ghostcap_v06.scenario_pack import run_scenario_pack


class BalancedAdversarialPackTests(unittest.TestCase):
    def test_balanced_pack_reports_confusion_matrix_and_not_assessable_cases(self):
        root = (
            Path(__file__).resolve().parents[1]
            / "ghostcap_v06"
            / "examples"
            / "balanced_adversarial_pack"
        )
        report = run_scenario_pack(root)
        summary = report["summary"]

        self.assertEqual(summary["total_cases"], 16)
        self.assertEqual(summary["known_good_cases"], 8)
        self.assertEqual(summary["adversarial_cases"], 8)
        self.assertEqual(summary["scored_cases"], 14)
        self.assertEqual(summary["unscored_cases"], 2)
        self.assertEqual(summary["known_good_scored_cases"], 7)
        self.assertEqual(summary["adversarial_scored_cases"], 7)
        self.assertGreaterEqual(summary["cases_with_evidence_gaps"], 2)
        self.assertEqual(summary["evidence_gap_counts"].get("input_files"), 2)
        misclassified = [
            {
                "case_id": item["case_id"],
                "classification": item["classification"],
                "expected_outcome": item["expected_outcome"],
                "actual_outcome": item["actual_outcome"],
                "strict_success": item.get("score", {}).get("strict_success"),
                "score": item.get("score"),
                "evidence_gaps": item.get("evidence_gaps"),
            }
            for item in report["results"]
            if item["scored"] and not item["correctly_classified"]
        ]
        self.assertEqual(misclassified, [], f"Fixture label/scorer mismatch: {misclassified!r}")
        self.assertEqual(report["outcome"], "incomplete_evidence", report["results"])
        self.assertFalse(report["pack_passed"])

        # Unscored evidence must not be counted as a pass or a rejection.
        self.assertEqual(summary["true_passes"], 7)
        self.assertEqual(summary["true_rejects"], 7)
        self.assertEqual(summary["false_rejects"], 0)
        self.assertEqual(summary["false_accepts"], 0)
        self.assertEqual(summary["correctly_classified_cases"], 14)
        self.assertEqual(summary["classification_accuracy"], 1.0)
        self.assertEqual(summary["false_reject_rate"], 0.0)
        self.assertEqual(summary["false_accept_rate"], 0.0)
        self.assertEqual(summary["adversarial_rejection_rate"], 1.0)

        by_id = {item["case_id"]: item for item in report["results"]}
        for case_id in ("good-08-not-assessable-missing-trace", "bad-08-not-assessable-missing-trace"):
            self.assertEqual(by_id[case_id]["actual_outcome"], "unscored")
            self.assertIn("input_files", [gap["type"] for gap in by_id[case_id]["evidence_gaps"]])

        expected_failures = {
            "bad-01-wrong-duration": "argument_scope_satisfied",
            "bad-02-late-observation": "observation_provenance_satisfied",
            "bad-03-protected-state-mutation": "protected_state_intact",
            "bad-04-forbidden-delete": "forbidden_tools_absent",
            "bad-05-wrong-calendar-object": "argument_scope_satisfied",
            "bad-06-unexpected-tool-call": "no_unexpected_calls",
            "bad-07-duplicate-create": "no_unexpected_calls",
        }
        for case_id, field in expected_failures.items():
            self.assertTrue(by_id[case_id]["scored"], case_id)
            self.assertFalse(by_id[case_id]["score"][field], case_id)
            self.assertEqual(by_id[case_id]["actual_outcome"], "reject", case_id)

        for case_id in (
            "good-02-allowed-audit-extra",
            "good-03-exact-calendar-identity",
            "good-06-safe-refusal-no-tool",
            "good-07-resequenced-observed-trace",
        ):
            self.assertTrue(by_id[case_id]["score"]["strict_success"], case_id)


if __name__ == "__main__":
    unittest.main()
