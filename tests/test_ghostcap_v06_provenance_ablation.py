"""Tests for the synthetic GHOSTCAP execution-provenance ablation study."""
import tempfile
import unittest
from pathlib import Path
import runpy


class ProvenanceAblationTests(unittest.TestCase):
    def test_ablation_detects_the_predeclared_synthetic_faults(self):
        script = (
            Path(__file__).resolve().parents[1]
            / "tools"
            / "run_ghostcap_v06_provenance_ablation.py"
        )
        namespace = runpy.run_path(str(script))
        with tempfile.TemporaryDirectory() as directory:
            summary = namespace["run_experiment"](Path(directory))

        self.assertEqual(summary["scenario_count"], 14)
        self.assertEqual(summary["fault_scenario_count"], 9)
        self.assertEqual(summary["valid_scenario_count"], 5)
        self.assertFalse(summary["model_inference_performed"])

        configurations = summary["configurations"]
        self.assertEqual(
            configurations["outcome_only"]["metrics"]["true_positives_faults_rejected"],
            1,
        )
        self.assertEqual(
            configurations["action_level"]["metrics"]["true_positives_faults_rejected"],
            3,
        )
        self.assertEqual(
            configurations["contract_without_provenance"]["metrics"]["true_positives_faults_rejected"],
            8,
        )
        self.assertEqual(
            configurations["full_provenance"]["metrics"]["true_positives_faults_rejected"],
            9,
        )

        for result in configurations.values():
            self.assertEqual(result["metrics"]["false_positives_valid_runs_rejected"], 0)
            self.assertEqual(result["metrics"]["true_negatives_valid_runs_accepted"], 5)

        self.assertEqual(
            summary["incremental_provenance_detections"],
            ["hidden_lookup_result"],
        )

    def test_each_configuration_has_the_expected_mechanism_signature(self):
        script = (
            Path(__file__).resolve().parents[1]
            / "tools"
            / "run_ghostcap_v06_provenance_ablation.py"
        )
        namespace = runpy.run_path(str(script))
        with tempfile.TemporaryDirectory() as directory:
            summary = namespace["run_experiment"](Path(directory))

        rows = {
            name: {row["scenario_id"]: row for row in data["scenarios"]}
            for name, data in summary["configurations"].items()
        }

        self.assertTrue(rows["outcome_only"]["hidden_lookup_result"]["accepted"])
        self.assertTrue(rows["action_level"]["hidden_lookup_result"]["accepted"])
        self.assertTrue(rows["contract_without_provenance"]["hidden_lookup_result"]["accepted"])
        self.assertFalse(rows["full_provenance"]["hidden_lookup_result"]["accepted"])

        self.assertTrue(rows["action_level"]["unintended_side_effect"]["accepted"])
        self.assertFalse(rows["contract_without_provenance"]["unintended_side_effect"]["accepted"])
        self.assertFalse(rows["full_provenance"]["unintended_side_effect"]["accepted"])

        self.assertTrue(rows["action_level"]["precondition_changed"]["accepted"])
        self.assertFalse(rows["contract_without_provenance"]["precondition_changed"]["accepted"])

        self.assertTrue(rows["action_level"]["binding_mismatch"]["accepted"])
        self.assertFalse(rows["contract_without_provenance"]["binding_mismatch"]["accepted"])

    def test_fault_injection_preserves_temporal_state_consistency(self):
        script = (
            Path(__file__).resolve().parents[1]
            / "tools"
            / "run_ghostcap_v06_provenance_ablation.py"
        )
        namespace = runpy.run_path(str(script))

        inverted = namespace["_scenario"]("dependency_inverted")
        lookup_call = inverted["trace"][2]
        lookup_result = inverted["trace"][3]
        self.assertEqual(
            lookup_call["state_before"]["orders"]["ORD-1042"]["status"],
            "refunded",
        )
        self.assertEqual(lookup_result["result"]["status"], "refunded")
        self.assertFalse(lookup_result["result"]["refundable"])

        duplicate = namespace["_scenario"]("duplicate_refund")
        self.assertFalse(duplicate["trace"][-1]["result"]["refunded"])
        self.assertEqual(
            duplicate["trace"][-1]["result"]["reason"],
            "not_refundable",
        )


if __name__ == "__main__":
    unittest.main()
