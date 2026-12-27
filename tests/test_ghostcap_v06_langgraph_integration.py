"""Optional integration tests for real LangGraph orchestration and GHOSTCAP recording."""
import importlib.util
import json
import runpy
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "tools" / "run_ghostcap_v06_langgraph_demo.py"
LANGGRAPH_AVAILABLE = importlib.util.find_spec("langgraph") is not None


@unittest.skipUnless(LANGGRAPH_AVAILABLE, "Install requirements-langgraph-test.txt to run the LangGraph integration.")
class LangGraphRuntimeIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory(prefix="ghostcap-langgraph-")
        namespace = runpy.run_path(str(RUNNER))
        cls.namespace = namespace
        cls.summary = namespace["run_demo"](Path(cls.temp_dir.name))
        cls.rows = json.loads((Path(cls.temp_dir.name) / "scenarios.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    def test_real_graph_runs_one_valid_task_per_family(self):
        self.assertEqual(self.summary["framework"], "LangGraph")
        self.assertEqual(self.summary["task_family_count"], 3)
        self.assertEqual(self.summary["scenario_count"], 3)
        self.assertTrue(self.summary["graph_compiled_and_invoked"])
        self.assertTrue(self.summary["all_graphs_completed"])
        self.assertTrue(self.summary["all_results_consumed_by_next_graph_node"])
        self.assertTrue(self.summary["all_ghostcap_contracts_passed"])
        self.assertEqual(self.summary["instrumentation_error_count"], 0)
        self.assertFalse(self.summary["model_inference_performed"])
        self.assertFalse(self.summary["external_systems_accessed"])
        self.assertFalse(self.summary["real_customer_data_used"])

    def test_model_context_boundary_is_connected_to_trace_visibility(self):
        for row in self.rows:
            with self.subTest(family=row["task_family"]):
                trace = row["trace"]
                self.assertEqual([e["kind"] for e in trace],
                                 ["tool_call", "tool_result", "tool_call", "tool_result"])
                self.assertEqual(trace[0]["turn_index"], 1)
                self.assertEqual(trace[1]["visible_before_turn"], 2)
                self.assertEqual(trace[2]["turn_index"], 2)
                self.assertEqual(trace[3]["visible_before_turn"], 3)
                self.assertEqual(trace[1]["call_id"], trace[0]["call_id"])
                self.assertEqual(trace[3]["call_id"], trace[2]["call_id"])

    def test_write_arguments_are_derived_from_graph_state_read_result(self):
        for row in self.rows:
            with self.subTest(family=row["task_family"]):
                read_result = row["trace"][1]["result"]
                write_args = row["trace"][2]["arguments"]
                if row["task_family"] == "calendar_booking":
                    self.assertEqual(write_args["slot_id"], read_result["slot_id"])
                elif row["task_family"] == "inventory_transfer":
                    self.assertEqual(write_args["sku"], read_result["sku"])
                    self.assertEqual(write_args["quantity"], read_result["available"])
                elif row["task_family"] == "support_ticket_escalation":
                    self.assertEqual(write_args["ticket_id"], read_result["ticket_id"])

    def test_graph_state_result_without_visibility_attestation_fails_closed(self):
        # The result remains in LangGraph state and the scripted dependent
        # action still uses it, but the adapter deliberately omits the
        # visible_call_ids attestation. The recorder must not infer visibility.
        for spec in self.namespace["FAMILIES"]:
            with self.subTest(family=spec["id"]):
                row = self.namespace["_run_family"](spec, attest_read_visibility=False)
                read_result = row["trace"][1]
                self.assertEqual(read_result["kind"], "tool_result")
                self.assertIsNone(read_result["visible_before_turn"])
                self.assertEqual(row["trace"][2]["kind"], "tool_call")
                self.assertFalse(row["strict_success"])
                self.assertFalse(row["score_vector"]["observation_provenance_satisfied"])
    def test_all_recorded_traces_are_accepted_by_full_ghostcap_contract(self):
        for row in self.rows:
            with self.subTest(family=row["task_family"]):
                self.assertTrue(row["strict_success"])
                self.assertEqual(row["score_vector"]["validation_errors"], [])
                self.assertEqual(row["instrumentation_errors"], [])


if __name__ == "__main__":
    unittest.main()
