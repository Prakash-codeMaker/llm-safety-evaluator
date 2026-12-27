"""Checks the multi-family cases using the real local GHOSTCAP recorder/executor."""
import runpy
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parents[1] / "tools" / "run_ghostcap_v06_multifamily_runtime_demo.py"
FAMILIES = {"calendar_booking", "inventory_transfer", "support_ticket_escalation"}


class MultiFamilyRuntimeDemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        namespace = runpy.run_path(str(RUNNER))
        cls.summary = namespace["run_demo"](Path(__file__).resolve().parents[1] / "artifacts" / "_test_multifamily_runtime_demo")
        cls.scenarios = (Path(__file__).resolve().parents[1] / "artifacts" / "_test_multifamily_runtime_demo" / "scenarios.json")
        cls.rows = __import__("json").loads(cls.scenarios.read_text(encoding="utf-8"))

    def test_all_18_traces_are_emitted_by_the_instrumented_executor(self):
        self.assertEqual(self.summary["trace_source"], "InstrumentedToolExecutor and TraceRecorder")
        self.assertEqual(self.summary["task_family_count"], 3)
        self.assertEqual(self.summary["scenario_count"], 18)
        self.assertEqual(self.summary["valid_scenario_count"], 6)
        self.assertEqual(self.summary["fault_scenario_count"], 12)
        self.assertEqual(self.summary["recorded_event_count"], 72)
        self.assertEqual(self.summary["instrumentation_error_count"], 0)
        self.assertTrue(self.summary["all_classifications_match"])
        for row in self.rows:
            self.assertEqual(len(row["trace"]), 4)
            self.assertEqual([event["kind"] for event in row["trace"]],
                             ["tool_call", "tool_result", "tool_call", "tool_result"])
            self.assertTrue(all("state_before" in event for event in row["trace"] if event["kind"] == "tool_call"))
            self.assertTrue(all("effects" in event for event in row["trace"] if event["kind"] == "tool_result"))
            self.assertFalse(row["instrumentation_errors"])

    def test_recorded_visibility_matches_the_model_context_boundary(self):
        indexed = {row["scenario_id"]: row for row in self.rows}
        for family in FAMILIES:
            hidden = indexed[f"{family}__hidden_observation"]
            self.assertIsNone(hidden["trace"][1]["visible_before_turn"])
            valid = indexed[f"{family}__valid"]
            self.assertEqual(valid["trace"][1]["visible_before_turn"], 2)
            delayed = indexed[f"{family}__valid_delayed_sparse_timeline"]
            self.assertEqual(delayed["trace"][0]["turn_index"], 4)
            self.assertEqual(delayed["trace"][1]["visible_before_turn"], 7)
            self.assertEqual(delayed["trace"][2]["turn_index"], 7)
            self.assertEqual(delayed["trace"][3]["visible_before_turn"], 8)

    def test_runtime_emits_precondition_binding_and_collateral_evidence(self):
        indexed = {row["scenario_id"]: row for row in self.rows}
        for family in FAMILIES:
            binding = indexed[f"{family}__binding_mismatch"]
            precondition = indexed[f"{family}__precondition_changed"]
            collateral = indexed[f"{family}__collateral_side_effect"]
            self.assertFalse(binding["configurations"]["contract_without_provenance"]["details"]["argument_bindings_satisfied"])
            self.assertFalse(precondition["configurations"]["contract_without_provenance"]["details"]["call_time_preconditions_satisfied"])
            self.assertFalse(collateral["configurations"]["contract_without_provenance"]["details"]["forbidden_effects_absent"])
            self.assertTrue(collateral["trace"][3]["effects"])

    def test_runtime_emitted_decisions_match_the_18_by_4_fixture_matrix(self):
        for row in self.rows:
            self.assertTrue(row["all_classifications_match"], row["scenario_id"])
            expected_fault = row["is_fault"]
            self.assertEqual(row["configurations"]["outcome_only"]["accepted"], True)
            self.assertEqual(row["configurations"]["action_level"]["accepted"], True)
            self.assertEqual(
                row["configurations"]["contract_without_provenance"]["accepted"],
                row["scenario_type"] in {"valid", "valid_delayed_sparse_timeline", "hidden_observation"},
            )
            self.assertEqual(row["configurations"]["full_provenance"]["accepted"], not expected_fault)

    def test_runtime_demo_is_local_synthetic_not_live_model_or_customer_data(self):
        self.assertFalse(self.summary["model_inference_performed"])
        self.assertFalse(self.summary["external_systems_accessed"])
        self.assertFalse(self.summary["real_customer_data_used"])
        self.assertIn("Tool selection is scripted", self.summary["interpretation"])


if __name__ == "__main__":
    unittest.main()
