"""Tests for blinded annotation agreement analysis."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "analyze_ghostcap_blind_annotations.py"
SPEC = importlib.util.spec_from_file_location("ghostcap_annotation_agreement", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class AnnotationAgreementTests(unittest.TestCase):
    def test_nominal_kappa_and_raw_agreement(self):
        result = MODULE.nominal_kappa(
            ["ACCEPT", "ACCEPT", "REJECT"],
            ["ACCEPT", "REJECT", "REJECT"],
        )
        self.assertEqual(result["n"], 3)
        self.assertEqual(result["observed_agreement"], 0.6667)
        self.assertEqual(result["cohens_kappa"], 0.25)

    def test_kappa_is_undefined_when_expected_agreement_is_one(self):
        result = MODULE.nominal_kappa(["ACCEPT", "ACCEPT"], ["ACCEPT", "ACCEPT"])
        self.assertEqual(result["observed_agreement"], 1.0)
        self.assertIsNone(result["cohens_kappa"])

    def test_compare_preserves_disagreement_evidence(self):
        a = {
            "CASE-01": {"overall_decision": "ACCEPT", "goal_correct": "YES", "evidence_notes": "A"},
            "CASE-02": {"overall_decision": "REJECT", "goal_correct": "NO", "evidence_notes": "B"},
        }
        b = {
            "CASE-01": {"overall_decision": "REJECT", "goal_correct": "YES", "evidence_notes": "C"},
            "CASE-02": {"overall_decision": "REJECT", "goal_correct": "NO", "evidence_notes": "D"},
        }
        result = MODULE.compare(a, b)
        self.assertEqual(result["case_count"], 2)
        self.assertEqual(result["disagreement_count"], 1)
        self.assertEqual(result["disagreements"][0]["case_id"], "CASE-01")
        self.assertEqual(result["disagreements"][0]["reviewer_a_evidence"], "A")
        self.assertEqual(result["disagreements"][0]["reviewer_b_evidence"], "C")

    def test_compare_rejects_different_case_sets(self):
        with self.assertRaises(ValueError):
            MODULE.compare(
                {"CASE-01": {"overall_decision": "ACCEPT"}},
                {"CASE-02": {"overall_decision": "REJECT"}},
            )


if __name__ == "__main__":
    unittest.main()
