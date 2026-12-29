from __future__ import annotations

import argparse
import hashlib
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

import sys
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from prepare_slice import (
    AuditError,
    inventory_lineage,
    load_index,
    read_sha256sums,
    safe_extract_tar,
    select_matched_rows,
    prepare,
)


def row(task="O1-hook-audit-coding-001", model="m1", harness="codex", complete=True):
    return {
        "task_id": task,
        "model": model,
        "harness": harness,
        "trace_complete": complete,
        "archive": f"archives/{task}.tar.gz",
        "path_in_archive": f"{task}/{model}/{harness}",
        "final_score": 73.0,
        "final_score_status": "available",
        "final_pass": False,
    }


class SliceTests(unittest.TestCase):
    def test_selector_keeps_only_complete_codex_matched_cells(self):
        rows = [row(harness="codex"), row(harness="claudecode"), row(harness="openclaw"),
                row(model="m2", harness="codex"), row(model="m2", harness="deepseek", complete=False),
                row(model="m3", harness="openclaw")]
        selected, summary = select_matched_rows(rows, ["O1-hook-audit-coding-001"])
        self.assertEqual({(x["model"], x["harness"]) for x in selected},
                         {("m1", "codex"), ("m1", "claudecode"), ("m1", "openclaw")})
        self.assertEqual(summary["matched_task_model_cells"], 1)
        self.assertEqual(summary["dropped_incomplete_rows"], 1)
        self.assertEqual(summary["dropped_unmatched_task_model_cells"], 2)

    def test_duplicate_index_identity_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "index.jsonl"
            path.write_text(json.dumps(row()) + "\n" + json.dumps(row()) + "\n", encoding="utf-8")
            with self.assertRaises(AuditError):
                load_index(path)

    def test_sha256sums_parses_and_rejects_duplicate(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "SHA256SUMS"
            digest = hashlib.sha256(b"x").hexdigest()
            path.write_text(f"{digest}  archives/a.tar.gz\n", encoding="utf-8")
            self.assertEqual(read_sha256sums(path)["archives/a.tar.gz"], digest)
            path.write_text(f"{digest}  archives/a.tar.gz\n{digest}  archives/a.tar.gz\n", encoding="utf-8")
            with self.assertRaises(AuditError):
                read_sha256sums(path)

    def test_safe_extractor_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "bad.tar.gz"
            source = root / "payload"
            source.write_text("not safe", encoding="utf-8")
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(source, arcname="../escape.txt")
            with self.assertRaises(AuditError):
                safe_extract_tar(archive, root / "out")
            self.assertFalse((root / "escape.txt").exists())

    def test_lineage_marks_summary_and_report_as_derived(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / "task" / "model" / "codex"
            (run / "trace").mkdir(parents=True)
            (run / "artifacts" / "llm_judge").mkdir(parents=True)
            events = [
                {"seq": 1, "run_id": "r1", "event_type": "run_started"},
                {"seq": 2, "run_id": "r1", "event_type": "run_finished"},
            ]
            (run / "trace" / "events.json").write_text(json.dumps(events), encoding="utf-8")
            (run / "trace" / "summary.json").write_text(json.dumps({"event_count": 2}), encoding="utf-8")
            (run / "artifacts" / "llm_judge" / "combined_score.json").write_text(json.dumps({"score": 72}), encoding="utf-8")
            result = {
                "status": "run_complete",
                "execution": {"trace_complete": True, "status": "completed"},
                "artifacts": {
                    "trace_events": "trace/events.json",
                    "trace_summary": "trace/summary.json",
                    "workspace_diff": None,
                    "verifier_score": None,
                    "trace_report": None,
                    "provider_request_evidence": {
                        "schema_version": "provider_request_v1",
                        "version": "1",
                        "events_path": "metadata-only-not-a-file",
                        "events": "artifacts/provider_requests/events.jsonl",
                    },
                    "model_call_budget_evidence": {
                        "max_calls": "10",
                        "state": "missing-budget-state.json",
                    },
                },
                "metrics": {"step_count": 2},
            }
            (run / "result.json").write_text(json.dumps(result), encoding="utf-8")
            audit = inventory_lineage(run, row())
            kinds = {item["artifact"]: item for item in audit["source_artifacts"]}
            self.assertEqual(kinds["trace_summary"]["independence"], "not_independent_of_trace_events")
            self.assertEqual(kinds["result_metrics"]["derived_from"], ["trace_summary"])
            self.assertEqual(kinds["trace_report"]["independence"], "not_an_independent_witness")
            self.assertEqual(audit["trace_event_count"], 2)
            artifact_names = {item["artifact"] for item in audit["source_artifacts"]}
            self.assertIn("provider_request_evidence.events", artifact_names)
            self.assertNotIn("provider_request_evidence.schema_version", artifact_names)
            self.assertNotIn("provider_request_evidence.version", artifact_names)
            self.assertNotIn("provider_request_evidence.events_path", artifact_names)
            self.assertNotIn("model_call_budget_evidence.max_calls", artifact_names)

    def test_incomplete_result_trace_rejected_even_when_index_says_complete(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp)
            (run / "result.json").write_text(json.dumps({"execution": {"trace_complete": False}}), encoding="utf-8")
            with self.assertRaises(AuditError):
                inventory_lineage(run, row())

    def test_end_to_end_checksum_gated_ingest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            traces = root / "traces"
            archives = traces / "archives"
            archives.mkdir(parents=True)
            archive_path = archives / "selected.tar.gz"
            payload = root / "payload"
            run_paths = []
            for harness in ("codex", "claudecode"):
                run = payload / "O1-hook-audit-coding-001" / "m1" / harness
                (run / "trace").mkdir(parents=True)
                events = [
                    {"seq": 1, "run_id": "r1", "event_type": "run_started"},
                    {"seq": 2, "run_id": "r1", "event_type": "run_finished"},
                ]
                (run / "trace" / "events.json").write_text(json.dumps(events), encoding="utf-8")
                (run / "trace" / "summary.json").write_text(json.dumps({"event_count": 2}), encoding="utf-8")
                (run / "artifacts" / "llm_judge").mkdir(parents=True)
                (run / "artifacts" / "llm_judge" / "combined_score.json").write_text(
                    json.dumps({"score": 73}), encoding="utf-8"
                )
                result = {
                    "status": "run_complete",
                    "execution": {"trace_complete": True, "status": "completed"},
                    "artifacts": {
                        "trace_events": "trace/events.json",
                        "trace_summary": "trace/summary.json",
                    },
                    "metrics": {"step_count": 2},
                }
                (run / "result.json").write_text(json.dumps(result), encoding="utf-8")
                run_paths.append(run)
            with tarfile.open(archive_path, "w:gz") as tar:
                tar.add(
                    payload / "O1-hook-audit-coding-001",
                    arcname="O1-hook-audit-coding-001",
                    recursive=True,
                )

            archive_hash = hashlib.sha256(archive_path.read_bytes()).hexdigest()
            archive_rel = "archives/selected.tar.gz"
            original_result_hash = hashlib.sha256(b"pre-redaction-result").hexdigest()
            original_score_hash = hashlib.sha256(b"pre-redaction-score").hexdigest()
            index_rows = [
                row(harness="codex"),
                row(harness="claudecode"),
            ]
            for item in index_rows:
                item["original_result_sha256"] = original_result_hash
                item["original_combined_score_sha256"] = original_score_hash
                item["archive"] = archive_rel
                item["path_in_archive"] = f"O1-hook-audit-coding-001/m1/{item['harness']}"
            index_path = traces / "index.jsonl"
            index_path.write_text("".join(json.dumps(item) + "\n" for item in index_rows), encoding="utf-8")
            index_hash = hashlib.sha256(index_path.read_bytes()).hexdigest()
            sums_path = traces / "SHA256SUMS"
            sums_path.write_text(
                f"{archive_hash}  {archive_rel}\n{index_hash}  index.jsonl\n",
                encoding="utf-8",
            )
            args = argparse.Namespace(
                traces_dir=traces, index=index_path, sha256sums=sums_path,
                output=root / "out", tasks=["O1-hook-audit-coding-001"],
            )
            result = prepare(args)
            self.assertEqual(result["status"], "archives_verified_and_lineage_inventoried_not_rescored")
            self.assertEqual(result["selected_archive_count"], 1)
            self.assertEqual(len(result["run_audits"]), 2)
            self.assertEqual(result["selected_run_counts_by_harness"], {"claudecode": 1, "codex": 1})
            for audit in result["run_audits"]:
                self.assertEqual(
                    audit["optional_index_hash_checks"]["result"]["status"],
                    "pre_publication_original_hash_reference_only",
                )
                self.assertFalse(audit["optional_index_hash_checks"]["result"]["comparison_performed"])
                self.assertEqual(
                    audit["optional_index_hash_checks"]["score"]["status"],
                    "pre_publication_original_hash_reference_only",
                )
            self.assertEqual(len((root / "out" / "lineage_inventory.jsonl").read_text().splitlines()), 2)

    def test_missing_result_trace_completeness_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp)
            (run / "result.json").write_text(json.dumps({"execution": {"status": "completed"}}), encoding="utf-8")
            with self.assertRaisesRegex(AuditError, "does not explicitly confirm"):
                inventory_lineage(run, row())

    def test_sequence_gap_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp)
            (run / "trace").mkdir()
            (run / "trace" / "events.json").write_text(json.dumps([
                {"seq": 1, "event_type": "run_started"},
                {"seq": 3, "event_type": "run_finished"},
            ]), encoding="utf-8")
            (run / "result.json").write_text(json.dumps({
                "execution": {"trace_complete": True},
                "artifacts": {"trace_events": "trace/events.json"},
            }), encoding="utf-8")
            with self.assertRaisesRegex(AuditError, "not contiguous"):
                inventory_lineage(run, row())

    def test_index_digest_mismatch_stops_before_output_creation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            traces = root / "traces"
            traces.mkdir()
            index_path = traces / "index.jsonl"
            index_path.write_text(json.dumps(row()) + "\n" + json.dumps(row(harness="claudecode")) + "\n", encoding="utf-8")
            sums_path = traces / "SHA256SUMS"
            sums_path.write_text(f"{'0' * 64}  index.jsonl\n", encoding="utf-8")
            args = argparse.Namespace(
                traces_dir=traces, index=index_path, sha256sums=sums_path,
                output=root / "out", tasks=["O1-hook-audit-coding-001"],
            )
            with self.assertRaisesRegex(AuditError, "index.jsonl SHA-256 mismatch"):
                prepare(args)
            self.assertFalse((root / "out").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)