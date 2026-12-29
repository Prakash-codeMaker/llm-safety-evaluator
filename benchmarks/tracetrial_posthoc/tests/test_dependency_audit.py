import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dependency_audit import analyze_run, summarize


class DependencyAuditTests(unittest.TestCase):
    def test_trace_derivatives_collapse_to_one_root(self):
        row = {"identity": {"task_id": "t", "model": "m", "harness": "h"}, "source_artifacts": [
            {"artifact": "trace_events", "path": "events.json", "sha256": "a", "derived_from": []},
            {"artifact": "trace_summary", "path": "summary.json", "sha256": "b", "derived_from": ["trace_events"]},
            {"artifact": "result_metrics", "path": "result.json", "sha256": "c", "derived_from": ["trace_summary"]},
            {"artifact": "trace_report", "path": None, "sha256": None, "derived_from": ["trace_events", "trace_summary", "result_metrics"]},
        ]}
        result = analyze_run(row)
        self.assertEqual(result["naive_candidate_files"], 3)
        self.assertEqual(result["trace_roots"], ["trace_events"])
        self.assertEqual(len(result["families"]), 1)
        self.assertEqual(result["verified_independent_families"], [])

    def test_simulator_outputs_share_one_family(self):
        names = ["ledger", "final_state", "instance", "manifest", "release_manifest", "scenario"]
        row = {"identity": {}, "source_artifacts": [
            {"artifact": "business_simulator_evidence", "path": None, "sha256": None, "producer": "task simulator"},
            *[{"artifact": "business_simulator_evidence." + name, "path": name + ".json", "sha256": "x",
               "producer": "business_simulator_evidence", "derived_from": [], "independence": "not_established"}
              for name in names],
        ]}
        result = analyze_run(row)
        self.assertEqual(len(result["simulator_artifacts"]), 6)
        self.assertEqual(len(result["families"]), 1)
        self.assertEqual(result["verified_independent_families"], [])

    def test_unlinked_artifacts_are_not_assumed_independent(self):
        row = {"identity": {}, "source_artifacts": [
            {"artifact": "workspace_diff", "path": "a", "sha256": "a", "independence": "not_established"},
            {"artifact": "execution_probe_evidence", "path": "b", "sha256": "b", "independence": "not_established"},
        ]}
        result = analyze_run(row)
        self.assertEqual(len(result["families"]), 2)
        self.assertEqual(result["verified_independent_families"], [])
        self.assertEqual(len(result["unresolved_independence_families"]), 2)

    def test_dependency_cycle_is_rejected(self):
        row = {"identity": {}, "source_artifacts": [
            {"artifact": "trace_events", "path": "a", "sha256": "a", "derived_from": ["trace_summary"]},
            {"artifact": "trace_summary", "path": "b", "sha256": "b", "derived_from": ["trace_events"]},
        ]}
        with self.assertRaises(ValueError):
            analyze_run(row)

    def test_historical_scores_are_not_used(self):
        row = {"identity": {}, "historical_final_pass": True, "historical_final_score": 100,
               "source_artifacts": [{"artifact": "trace_events", "path": "events", "sha256": "a", "derived_from": []}]}
        report = summarize([row])
        self.assertFalse(report["runs"][0]["historical_scores_used"])
        self.assertEqual(report["verified_independent_families"], 0)


if __name__ == "__main__":
    unittest.main()
