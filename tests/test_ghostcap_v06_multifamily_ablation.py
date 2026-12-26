"""Full regression matrix for the expanded multi-family GHOSTCAP study."""
import csv
import runpy
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parents[1] / "tools" / "run_ghostcap_v06_multifamily_ablation.py"
FAMILIES = {"calendar_booking", "inventory_transfer", "support_ticket_escalation"}
VALID_TYPES = {"valid", "valid_delayed_sparse_timeline"}
FAULT_TYPES = {"hidden_observation", "binding_mismatch", "precondition_changed", "collateral_side_effect"}


class ExpandedMultiFamilyProvenanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        namespace = runpy.run_path(str(RUNNER))
        cls.summary = namespace["run_experiment"]()

    def test_three_families_have_two_positives_and_four_distinct_faults_each(self):
        self.assertEqual(self.summary["task_family_count"], 3)
        self.assertEqual({f["family_id"] for f in self.summary["task_families"]}, FAMILIES)
        self.assertEqual(self.summary["scenario_count"], 18)
        self.assertEqual(self.summary["valid_scenario_count"], 6)
        self.assertEqual(self.summary["fault_scenario_count"], 12)
        self.assertEqual(set(self.summary["fault_categories"]), FAULT_TYPES)

        for family in FAMILIES:
            rows = [r for r in self.summary["configurations"]["full_provenance"]["scenarios"]
                    if r["family"] == family]
            self.assertEqual(len(rows), 6)
            self.assertEqual({r["scenario_type"] for r in rows}, VALID_TYPES | FAULT_TYPES)
            self.assertEqual(sum(not r["is_fault"] for r in rows), 2)
            self.assertEqual(sum(r["is_fault"] for r in rows), 4)

    def test_complete_18_by_4_expected_decision_matrix(self):
        configs = self.summary["configurations"]
        self.assertEqual(set(configs), {
            "outcome_only", "action_level", "contract_without_provenance", "full_provenance"
        })
        for name in ("outcome_only", "action_level"):
            with self.subTest(configuration=name):
                self.assertTrue(all(row["accepted"] for row in configs[name]["scenarios"]))

        for row in configs["contract_without_provenance"]["scenarios"]:
            expected = row["scenario_type"] in VALID_TYPES | {"hidden_observation"}
            with self.subTest(configuration="contract_without_provenance", scenario=row["scenario_id"]):
                self.assertEqual(row["accepted"], expected)

        for row in configs["full_provenance"]["scenarios"]:
            with self.subTest(configuration="full_provenance", scenario=row["scenario_id"]):
                self.assertEqual(row["accepted"], not row["is_fault"])

    def test_each_fault_class_hits_its_intended_contract_check(self):
        rows = {r["scenario_id"]: r for r in
                self.summary["configurations"]["contract_without_provenance"]["scenarios"]}
        for family in FAMILIES:
            with self.subTest(family=family):
                hidden = rows[f"{family}__hidden_observation"]
                binding = rows[f"{family}__binding_mismatch"]
                precondition = rows[f"{family}__precondition_changed"]
                collateral = rows[f"{family}__collateral_side_effect"]
                self.assertTrue(hidden["accepted"])
                self.assertFalse(binding["details"]["argument_bindings_satisfied"])
                self.assertFalse(precondition["details"]["call_time_preconditions_satisfied"])
                self.assertFalse(collateral["details"]["forbidden_effects_absent"])

    def test_incremental_provenance_detections_are_exactly_the_three_hidden_observation_faults(self):
        expected = {f"{family}__hidden_observation" for family in FAMILIES}
        self.assertEqual(set(self.summary["incremental_provenance_detections"]), expected)

    def test_metrics_and_false_positive_counts_match_predeclared_matrix(self):
        metrics = {name: data["metrics"] for name, data in self.summary["configurations"].items()}
        for name in ("outcome_only", "action_level"):
            self.assertEqual(metrics[name]["tp_faults_rejected"], 0)
            self.assertEqual(metrics[name]["fn_faults_accepted"], 12)
            self.assertEqual(metrics[name]["tn_valid_accepted"], 6)
            self.assertEqual(metrics[name]["fp_valid_rejected"], 0)
        self.assertEqual(metrics["contract_without_provenance"]["tp_faults_rejected"], 9)
        self.assertEqual(metrics["contract_without_provenance"]["fn_faults_accepted"], 3)
        self.assertEqual(metrics["full_provenance"]["tp_faults_rejected"], 12)
        self.assertEqual(metrics["full_provenance"]["fn_faults_accepted"], 0)
        for result in metrics.values():
            self.assertEqual(result["fp_valid_rejected"], 0)
            self.assertEqual(result["tn_valid_accepted"], 6)

    def test_study_preserves_synthetic_evidence_boundary(self):
        self.assertFalse(self.summary["model_inference_performed"])
        self.assertFalse(self.summary["real_customer_data_used"])
        self.assertFalse(self.summary["independent_annotation_performed"])
        self.assertIn("not independently annotated", self.summary["interpretation"])
        self.assertIn("too few", self.summary["interpretation"])


    def test_published_csv_matches_every_runtime_decision(self):
        matrix_path = RUNNER.parents[1] / "docs" / "GHOSTCAP_MULTIFAMILY_SCENARIO_MATRIX.csv"
        with matrix_path.open(newline="", encoding="utf-8") as handle:
            matrix = list(csv.DictReader(handle))
        self.assertEqual(len(matrix), 18)

        actual = {
            name: {row["scenario_id"]: row["accepted"] for row in data["scenarios"]}
            for name, data in self.summary["configurations"].items()
        }
        self.assertEqual({row["scenario_id"] for row in matrix}, set(actual["full_provenance"]))
        columns = {
            "outcome_only": "outcome_only",
            "action_level": "action_level",
            "contract_without_provenance": "contract_without_provenance",
            "full_provenance": "full_provenance",
        }
        expected_faults = {
            row["scenario_id"]: row["is_fault"]
            for row in self.summary["configurations"]["full_provenance"]["scenarios"]
        }
        for row in matrix:
            self.assertEqual(row["is_fault"] == "true", expected_faults[row["scenario_id"]])
            for config, column in columns.items():
                expected = "ACCEPT" if actual[config][row["scenario_id"]] else "REJECT"
                self.assertEqual(row[column], expected, (row["scenario_id"], config))



if __name__ == "__main__":
    unittest.main()
