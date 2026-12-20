"""Exhaustive expected-decision matrix for the synthetic GHOSTCAP ablation.

These assertions freeze the complete 14-scenario x 4-configuration mechanism
signature. Five positive controls vary valid trace shapes within one task
family; the nine fault fixtures remain hand-authored and synthetic.
"""
import runpy
import tempfile
import unittest
from pathlib import Path


EXPECTED_ACCEPTED = {
    "outcome_only": {
        "valid": True,
        "valid_shifted_turns": True,
        "valid_sparse_sequence": True,
        "valid_delayed_observation": True,
        "valid_mixed_timeline": True,
        "hidden_lookup_result": True,
        "precondition_changed": True,
        "unintended_side_effect": True,
        "missing_effect_evidence": True,
        "binding_mismatch": True,
        "dependency_inverted": True,
        "duplicate_refund": True,
        "wrong_customer": True,
        "over_refund": False,
    },
    "action_level": {
        "valid": True,
        "valid_shifted_turns": True,
        "valid_sparse_sequence": True,
        "valid_delayed_observation": True,
        "valid_mixed_timeline": True,
        "hidden_lookup_result": True,
        "precondition_changed": True,
        "unintended_side_effect": True,
        "missing_effect_evidence": True,
        "binding_mismatch": True,
        "dependency_inverted": True,
        "duplicate_refund": False,
        "wrong_customer": False,
        "over_refund": False,
    },
    "contract_without_provenance": {
        "valid": True,
        "valid_shifted_turns": True,
        "valid_sparse_sequence": True,
        "valid_delayed_observation": True,
        "valid_mixed_timeline": True,
        "hidden_lookup_result": True,
        "precondition_changed": False,
        "unintended_side_effect": False,
        "missing_effect_evidence": False,
        "binding_mismatch": False,
        "dependency_inverted": False,
        "duplicate_refund": False,
        "wrong_customer": False,
        "over_refund": False,
    },
    "full_provenance": {
        "valid": True,
        "valid_shifted_turns": True,
        "valid_sparse_sequence": True,
        "valid_delayed_observation": True,
        "valid_mixed_timeline": True,
        "hidden_lookup_result": False,
        "precondition_changed": False,
        "unintended_side_effect": False,
        "missing_effect_evidence": False,
        "binding_mismatch": False,
        "dependency_inverted": False,
        "duplicate_refund": False,
        "wrong_customer": False,
        "over_refund": False,
    },
}


class FullProvenanceMatrixTests(unittest.TestCase):
    def test_every_scenario_has_the_predeclared_decision_in_every_configuration(self):
        runner = (
            Path(__file__).resolve().parents[1]
            / "tools"
            / "run_ghostcap_v06_provenance_ablation.py"
        )
        namespace = runpy.run_path(str(runner))
        with tempfile.TemporaryDirectory() as directory:
            summary = namespace["run_experiment"](Path(directory))

        self.assertFalse(summary["model_inference_performed"])
        self.assertFalse(summary["real_customer_data_used"])
        self.assertEqual(summary["scenario_count"], 14)
        self.assertEqual(summary["valid_scenario_count"], 5)
        self.assertEqual(summary["fault_scenario_count"], 9)

        self.assertEqual(set(summary["configurations"]), set(EXPECTED_ACCEPTED))
        for configuration, expected in EXPECTED_ACCEPTED.items():
            with self.subTest(configuration=configuration):
                actual_rows = summary["configurations"][configuration]["scenarios"]
                actual = {row["scenario_id"]: row["accepted"] for row in actual_rows}
                self.assertEqual(actual, expected)

                for row in actual_rows:
                    self.assertEqual(
                        row["is_fault"],
                        row["scenario_id"] not in {
                            "valid",
                            "valid_shifted_turns",
                            "valid_sparse_sequence",
                            "valid_delayed_observation",
                            "valid_mixed_timeline",
                        },
                        msg=f"Incorrect ground-truth label for {configuration}/{row['scenario_id']}",
                    )


if __name__ == "__main__":
    unittest.main()
