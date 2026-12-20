"""Regression tests for GHOSTCAP's separate synthetic task-family fixtures."""
import runpy
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parents[1] / "tools" / "run_ghostcap_v06_multifamily_ablation.py"
EXPECTED_FAMILIES = {"calendar_booking", "inventory_transfer", "support_ticket_escalation"}


class MultiFamilyProvenanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        namespace = runpy.run_path(str(RUNNER))
        cls.summary = namespace["run_experiment"]()

    def test_three_distinct_contract_families_are_present(self):
        self.assertEqual(self.summary["task_family_count"], 3)
        self.assertEqual({f["family_id"] for f in self.summary["task_families"]}, EXPECTED_FAMILIES)
        self.assertEqual(len({f["contract_task_id"] for f in self.summary["task_families"]}), 3)
        self.assertEqual(self.summary["scenario_count"], 6)
        self.assertEqual(self.summary["valid_scenario_count"], 3)
        self.assertEqual(self.summary["fault_scenario_count"], 3)

    def test_full_four_configuration_matrix_matches_predeclared_labels(self):
        configs = self.summary["configurations"]
        self.assertEqual(set(configs), {
            "outcome_only", "action_level", "contract_without_provenance", "full_provenance"
        })
        for name in ("outcome_only", "action_level", "contract_without_provenance"):
            with self.subTest(configuration=name):
                self.assertTrue(all(row["accepted"] for row in configs[name]["scenarios"]))
        for row in configs["full_provenance"]["scenarios"]:
            with self.subTest(scenario=row["scenario_id"]):
                self.assertEqual(row["accepted"], not row["is_fault"])
                for key in ("contract_well_formed", "trace_structure_valid", "argument_bindings_satisfied",
                            "goal_state_satisfied", "protected_state_intact", "effect_annotations_complete"):
                    self.assertTrue(row["details"][key], key)

    def test_only_full_provenance_rejects_each_hidden_observation_case(self):
        expected = {
            "calendar_booking__hidden_observation",
            "inventory_transfer__hidden_observation",
            "support_ticket_escalation__hidden_observation",
        }
        self.assertEqual(set(self.summary["incremental_provenance_detections"]), expected)
        for result in self.summary["configurations"].values():
            self.assertEqual(result["metrics"]["fp_valid_rejected"], 0)
            self.assertEqual(result["metrics"]["tn_valid_accepted"], 3)
        self.assertEqual(self.summary["configurations"]["full_provenance"]["metrics"]["tp_faults_rejected"], 3)

    def test_study_does_not_claim_live_model_or_customer_data(self):
        self.assertFalse(self.summary["model_inference_performed"])
        self.assertFalse(self.summary["real_customer_data_used"])
        self.assertIn("not independently annotated", self.summary["interpretation"])


if __name__ == "__main__":
    unittest.main()
