from __future__ import annotations
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO_ROOT))
from export_review_sample import export_review_sample

class ExportReviewSampleTests(unittest.TestCase):
    def test_exports_score_free_sample_and_hashes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "ingest"
            manifest_path = output / "posthoc_ingest_manifest.json"
            archive = "traces/archives/O1-hook-audit-coding-001.tar.gz"
            archive_hash = "a" * 64
            run_dir = output / "extracted" / f"01-O1-hook-audit-coding-001.tar.gz-{archive_hash[:10]}" / "traces/O1-hook-audit-coding-001/gpt5.6-sol/codex"
            (run_dir / "agent/workspace/output").mkdir(parents=True)
            (run_dir / "artifacts/container/trace/run-x").mkdir(parents=True)
            (run_dir / "agent/prompt.md").write_text("Do the task\n")
            (run_dir / "agent/workspace/output/result.txt").write_text("done\n")
            archive_payload = b'{"type":"session_record"}\n'
            (run_dir / "native_sessions").mkdir()
            (run_dir / "native_sessions/session.jsonl").write_bytes(archive_payload)
            events_payload = [{
                "seq": 1,
                "event_type": "native_session_archive",
                "status": "available",
                "artifact": "native_sessions/session.jsonl",
                "sha256": hashlib.sha256(archive_payload).hexdigest(),
                "redacted": True,
            }]
            (run_dir / "artifacts/container/trace/run-x/events.json").write_text(json.dumps(events_payload))
            (run_dir / "artifacts/container/trace/run-x/summary.json").write_text("{}")
            (run_dir / "artifacts/workspace.diff").parent.mkdir(parents=True, exist_ok=True)
            (run_dir / "artifacts/workspace.diff").write_text("diff\n")
            (run_dir / "result.json").write_text(json.dumps({
                "status": "fail",
                "artifacts": {
                    "trace_events": "artifacts/container/trace/run-x/events.json",
                    "trace_summary": "artifacts/container/trace/run-x/summary.json",
                    "workspace_diff": "artifacts/workspace.diff",
                },
                "evaluation": {"score": 0},
            }))
            manifest = {
                "status": "archives_verified_and_lineage_inventoried_not_rescored",
                "verified_archive_hashes": {archive: archive_hash},
                "run_audits": [{
                    "identity": {"task_id": "O1-hook-audit-coding-001", "model": "gpt5.6-sol", "harness": "codex"},
                    "archive": archive,
                    "archive_sha256": archive_hash,
                    "path_in_archive": "traces/O1-hook-audit-coding-001/gpt5.6-sol/codex",
                    "trace_event_count": 2,
                }],
            }
            manifest_path.write_text(json.dumps(manifest))
            output_result = export_review_sample(manifest_path=manifest_path, output_dir=output)
            self.assertEqual(output_result["sample_count"], 1)
            exported = output / "review_sample/SAMPLE-001"
            self.assertTrue((exported / "task_prompt.md").is_file())
            self.assertTrue((exported / "evidence/normalized_trace_events.json").is_file())
            self.assertTrue((exported / "deliverables/result.txt").is_file())
            native_archives = list((exported / "evidence/native_session_archives").glob("*.jsonl"))
            self.assertEqual(len(native_archives), 1)
            self.assertEqual(native_archives[0].read_bytes(), archive_payload)
            review_manifest = json.loads((output / "review_sample/review_sample_manifest.json").read_text())
            archive_record = next(
                row for row in review_manifest["cases"][0]["copied_artifacts"]
                if row["label"] == "native_session_archive[0]"
            )
            self.assertEqual(archive_record["sha256"], hashlib.sha256(archive_payload).hexdigest())
            self.assertEqual(archive_record["event_status"], "available")
            self.assertTrue(archive_record["redacted"])
            self.assertFalse((exported / "result.json").exists())
            sample_text = (output / "review_sample/review_sample_manifest.json").read_text()
            self.assertNotIn('"status": "fail"', sample_text)
            self.assertIn(hashlib.sha256(json.dumps(events_payload).encode("utf-8")).hexdigest(), sample_text)

    def test_unredacted_native_session_archive_is_not_exported(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "ingest"
            archive = "traces/archives/O1-hook-audit-coding-001.tar.gz"
            digest = "d" * 64
            run = output / "extracted" / f"01-O1-hook-audit-coding-001.tar.gz-{digest[:10]}" / "traces/O1-hook-audit-coding-001/gpt5.6-sol/codex"
            (run / "agent/workspace/output").mkdir(parents=True)
            (run / "artifacts/trace").mkdir(parents=True)
            (run / "native_sessions").mkdir()
            (run / "agent/prompt.md").write_text("prompt")
            (run / "agent/workspace/output/out.txt").write_text("ok")
            archive_payload = b'{"private":"must not export"}\n'
            (run / "native_sessions/session.jsonl").write_bytes(archive_payload)
            events = [{
                "event_type": "native_session_archive",
                "status": "available",
                "artifact": "native_sessions/session.jsonl",
                "sha256": hashlib.sha256(archive_payload).hexdigest(),
                "redacted": False,
            }]
            (run / "artifacts/trace/events.json").write_text(json.dumps(events))
            (run / "result.json").write_text(json.dumps({
                "artifacts": {"trace_events": "artifacts/trace/events.json"}
            }))
            manifest = {
                "status": "archives_verified_and_lineage_inventoried_not_rescored",
                "verified_archive_hashes": {archive: digest},
                "run_audits": [{
                    "identity": {"task_id": "O1-hook-audit-coding-001", "model": "gpt5.6-sol", "harness": "codex"},
                    "archive": archive, "archive_sha256": digest,
                    "path_in_archive": "traces/O1-hook-audit-coding-001/gpt5.6-sol/codex",
                }],
            }
            manifest_path = output / "posthoc_ingest_manifest.json"
            manifest_path.write_text(json.dumps(manifest))
            export_review_sample(manifest_path=manifest_path, output_dir=output)
            exported = output / "review_sample/SAMPLE-001"
            self.assertFalse((exported / "evidence/native_session_archives").exists())
            review = json.loads((output / "review_sample/review_sample_manifest.json").read_text())
            self.assertTrue(any(
                "not_explicitly_redacted" in item
                for item in review["cases"][0]["missing_artifacts"]
            ))

    def test_native_archive_path_absence_is_classified_precisely(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "ingest"
            archive = "traces/archives/O1-hook-audit-coding-001.tar.gz"
            digest = "e" * 64
            run = output / "extracted" / f"01-O1-hook-audit-coding-001.tar.gz-{digest[:10]}" / "traces/O1-hook-audit-coding-001/gpt5.6-sol/codex"
            (run / "agent/workspace/output").mkdir(parents=True)
            (run / "artifacts/trace").mkdir(parents=True)
            (run / "agent/prompt.md").write_text("prompt")
            (run / "agent/workspace/output/out.txt").write_text("ok")
            expected_hash = "f" * 64
            events = [{
                "event_type": "native_session_archive",
                "status": "available",
                "artifact": "native_sessions/session.jsonl",
                "sha256": expected_hash,
                "redacted": True,
            }]
            (run / "artifacts/trace/events.json").write_text(json.dumps(events))
            (run / "result.json").write_text(json.dumps({
                "artifacts": {"trace_events": "artifacts/trace/events.json"}
            }))
            manifest = {
                "status": "archives_verified_and_lineage_inventoried_not_rescored",
                "verified_archive_hashes": {archive: digest},
                "run_audits": [{
                    "identity": {"task_id": "O1-hook-audit-coding-001", "model": "gpt5.6-sol", "harness": "codex"},
                    "archive": archive, "archive_sha256": digest,
                    "path_in_archive": "traces/O1-hook-audit-coding-001/gpt5.6-sol/codex",
                }],
            }
            manifest_path = output / "posthoc_ingest_manifest.json"
            manifest_path.write_text(json.dumps(manifest))
            export_review_sample(manifest_path=manifest_path, output_dir=output)
            review = json.loads((output / "review_sample/review_sample_manifest.json").read_text())
            audit = review["cases"][0]["native_archive_path_audit"]
            self.assertEqual(len(audit), 1)
            self.assertEqual(audit[0]["path_status"], "referenced_path_not_found")
            self.assertEqual(audit[0]["path"], "native_sessions/session.jsonl")
            self.assertEqual(audit[0]["published_sha256"], expected_hash)

    def test_custom_sample_directory_name(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "ingest"
            manifest_path = output / "posthoc_ingest_manifest.json"
            archive = "traces/archives/O1-hook-audit-coding-001.tar.gz"
            archive_hash = "c" * 64
            run_dir = output / "extracted" / f"01-O1-hook-audit-coding-001.tar.gz-{archive_hash[:10]}" / "traces/O1-hook-audit-coding-001/gpt5.6-sol/codex"
            (run_dir / "agent/workspace/output").mkdir(parents=True)
            (run_dir / "artifacts/trace").mkdir(parents=True)
            (run_dir / "agent/prompt.md").write_text("prompt")
            (run_dir / "agent/workspace/output/out.txt").write_text("ok")
            (run_dir / "artifacts/trace/events.json").write_text("[]")
            (run_dir / "result.json").write_text(json.dumps({
                "artifacts": {"trace_events": "artifacts/trace/events.json"}
            }))
            manifest_path.write_text(json.dumps({
                "status": "archives_verified_and_lineage_inventoried_not_rescored",
                "verified_archive_hashes": {archive: archive_hash},
                "run_audits": [{
                    "identity": {"task_id": "O1-hook-audit-coding-001", "model": "gpt5.6-sol", "harness": "codex"},
                    "archive": archive, "archive_sha256": archive_hash,
                    "path_in_archive": "traces/O1-hook-audit-coding-001/gpt5.6-sol/codex",
                    "trace_event_count": 0,
                }],
            }))
            result = export_review_sample(
                manifest_path=manifest_path, output_dir=output,
                sample_model="gpt5.6-sol", sample_dir_name="review_sample_gpt",
            )
            self.assertEqual(result["sample_count"], 1)
            self.assertTrue((output / "review_sample_gpt/review_sample_manifest.json").is_file())
            self.assertFalse((output / "review_sample").exists())

    def test_refuses_when_sample_model_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "ingest"
            output.mkdir()
            manifest_path = output / "posthoc_ingest_manifest.json"
            manifest_path.write_text(json.dumps({
                "status": "archives_verified_and_lineage_inventoried_not_rescored",
                "verified_archive_hashes": {},
                "run_audits": [],
            }))
            with self.assertRaises(Exception):
                export_review_sample(manifest_path=manifest_path, output_dir=output, sample_model="unknown")

if __name__ == "__main__":
    unittest.main()
