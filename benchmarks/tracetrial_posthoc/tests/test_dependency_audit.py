import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dependency_audit import analyze_run, summarize, write_review_template, write_review_packet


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

    def test_reviewer_packet_pseudonymises_identifiers_and_excludes_gold(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            sample = root / "review_sample"
            case_dir = sample / "SAMPLE-001"
            (case_dir / "evidence").mkdir(parents=True)
            (case_dir / "task_prompt.md").write_text("do task", encoding="utf-8")
            (case_dir / "evidence" / "trace.json").write_text(
                "hidden-model Claude Code claude-code Claude SAMPLE-001", encoding="utf-8"
            )
            (case_dir / "gold_labels.json").write_text("{}", encoding="utf-8")
            manifest = sample / "review_sample_manifest.json"
            manifest.write_text(json.dumps({
                "sample_model_alias": "hidden-model",
                "cases": [{"case_id": "SAMPLE-001",
                           "identity": {"task_id": "task", "harness": "claudecode"}}],
            }), encoding="utf-8")
            output = root / "out"
            output.mkdir()
            entries = write_review_template([manifest], output / "blind_review_template_80.csv", source_dirs=[sample])
            write_review_packet(entries, output / "review_packet")
            self.assertTrue((output / "review_packet" / "B001" / "task_prompt.md").exists())
            self.assertTrue((output / "review_packet" / "blind_review_template_80.csv").exists())
            self.assertFalse((output / "review_packet" / "SAMPLE-001").exists())
            self.assertFalse((output / "review_packet" / "B001" / "gold_labels.json").exists())
            instructions = (output / "review_packet" / "REVIEWER_INSTRUCTIONS.md").read_text(encoding="utf-8")
            self.assertIn("not guaranteed fully blind", instructions)
            self.assertFalse((output / "review_packet" / "MODERATOR_KEY.csv").exists())
            transformed = (output / "review_packet" / "B001" / "evidence" / "trace.json").read_text(encoding="utf-8")
            self.assertNotIn("hidden-model", transformed)
            self.assertNotIn("Claude Code", transformed)
            self.assertNotIn("claude-code", transformed)
            self.assertNotIn("Claude", transformed)
            self.assertIn("B001", transformed)


if __name__ == "__main__":
    unittest.main()
