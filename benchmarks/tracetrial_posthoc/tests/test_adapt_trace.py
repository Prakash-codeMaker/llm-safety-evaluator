from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from adapt_trace import adapt_events


class AdaptTraceTests(unittest.TestCase):
    def test_maps_completed_pair_and_preserves_missing_visibility(self):
        events = [
            {"seq": 1, "event_type": "model_input"},
            {"seq": 2, "event_type": "tool", "tool_call": {"tool_call_id": "c1", "tool_name": "exec", "arguments": {"command": "true"}}, "tool_result": {"tool_call_id": "c1", "content": "ok", "exit_code": 0, "error": False}},
        ]
        trace, report = adapt_events(events)
        self.assertEqual(len(trace), 2)
        self.assertEqual(trace[0]["kind"], "tool_call")
        self.assertEqual(trace[1]["kind"], "tool_result")
        self.assertTrue(trace[1]["ok"])
        self.assertIsNone(trace[1]["visible_before_turn"])
        self.assertEqual(report["results_missing_visibility_boundary"], 1)
        self.assertTrue(report["ghostcap_trace_structure"]["valid"])

    def test_reused_provider_call_ids_are_scoped_without_losing_source_identity(self):
        events = [
            {"seq": 1, "event_type": "model_input"},
            {"seq": 2, "event_type": "tool",
             "tool_call": {"tool_call_id": "call_0", "tool_name": "read", "arguments": {"path": "a"}},
             "tool_result": {"tool_call_id": "call_0", "content": "A", "error": False}},
            {"seq": 3, "event_type": "model_input"},
            {"seq": 4, "event_type": "tool",
             "tool_call": {"tool_call_id": "call_0", "tool_name": "read", "arguments": {"path": "b"}},
             "tool_result": {"tool_call_id": "call_0", "content": "B", "error": False}},
        ]
        trace, report = adapt_events(events)
        calls = [event for event in trace if event["kind"] == "tool_call"]
        results = [event for event in trace if event["kind"] == "tool_result"]
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(results), 2)
        self.assertNotEqual(calls[0]["call_id"], calls[1]["call_id"])
        self.assertEqual([event["source_call_id"] for event in calls], ["call_0", "call_0"])
        self.assertEqual([event["source_call_id"] for event in results], ["call_0", "call_0"])
        self.assertEqual(
            report["reused_source_call_ids"],
            [{"source_call_id": "call_0", "occurrences": 2}],
        )
        self.assertTrue(report["ghostcap_trace_structure"]["valid"], report)

    def test_nonzero_exit_overrides_success_shaped_content(self):
        events = [
            {"seq": 1, "event_type": "model_input"},
            {"seq": 2, "event_type": "tool", "tool_call": {"tool_call_id": "c1", "tool_name": "exec_command", "arguments": {"command": "bad"}}, "tool_result": {"tool_call_id": "c1", "content": "STATUS: OK\\nRESULT: complete", "exit_code": 23}},
        ]
        trace, _ = adapt_events(events)
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"]["exit_code"], 23)

    def test_missing_tool_result_is_not_synthesized_and_ghostcap_rejects_structure(self):
        events = [
            {"seq": 1, "event_type": "model_input"},
            {"seq": 2, "event_type": "tool", "tool_call": {"tool_call_id": "c1", "tool_name": "exec_command", "arguments": {"command": "bash task.sh"}}, "tool_result": None},
            {"seq": 3, "event_type": "run_finished", "trace_complete": True, "exit_code": 0},
            {"seq": 4, "event_type": "native_session_archive", "status": "unavailable", "reason": "session_file_not_found", "artifact": None},
        ]
        trace, report = adapt_events(events)
        self.assertEqual(len(trace), 1)
        self.assertEqual(trace[0]["kind"], "tool_call")
        self.assertEqual(report["calls_missing_results"], 1)
        self.assertEqual(report["native_session_archive_events"][0]["status"], "unavailable")
        self.assertFalse(report["ghostcap_trace_structure"]["valid"])
        self.assertEqual(report["ghostcap_trace_structure"]["unpaired_call_ids"], [trace[0]["call_id"]])
        self.assertEqual(trace[0]["source_call_id"], "c1")
        self.assertNotIn("tool_result", trace[0])

    def test_all_run_manifest_audit_uses_verified_trace_bytes_and_keeps_missing_result_unknown(self):
        import hashlib
        import json
        import tempfile
        from pathlib import Path

        from adapt_trace import adapt_ingest_manifest

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = "traces/archives/E6-reindex-timeout-channel-001.tar.gz"
            archive_sha = "a" * 64
            extraction = root / "extracted" / f"01-E6-reindex-timeout-channel-001.tar.gz-{archive_sha[:10]}"
            run = extraction / "traces/E6-reindex-timeout-channel-001/gpt5.6-sol/codex"
            (run / "trace").mkdir(parents=True)
            events = [
                {"seq": 1, "event_type": "model_input"},
                {"seq": 2, "event_type": "tool", "tool_call": {
                    "tool_call_id": "item-0", "tool_name": "exec_command",
                    "arguments": {"command": "bash task.sh"}},
                    "tool_result": None},
                {"seq": 3, "event_type": "run_finished", "trace_complete": True, "exit_code": 0},
            ]
            raw = json.dumps(events).encode("utf-8")
            (run / "trace/events.json").write_bytes(raw)
            (run / "result.json").write_text(json.dumps({
                "execution": {"trace_complete": True},
                "artifacts": {"trace_events": "trace/events.json"},
            }))
            index_hash = "b" * 64
            manifest = {
                "status": "archives_verified_and_lineage_inventoried_not_rescored",
                "verified_index_sha256": index_hash,
                "selected_archive_count": 1,
                "verified_archive_hashes": {archive: archive_sha},
                "run_audits": [{
                    "identity": {
                        "task_id": "E6-reindex-timeout-channel-001",
                        "model": "gpt5.6-sol",
                        "harness": "codex",
                    },
                    "archive": archive,
                    "archive_sha256": archive_sha,
                    "path_in_archive": "traces/E6-reindex-timeout-channel-001/gpt5.6-sol/codex",
                    "hashes": {"trace_events": hashlib.sha256(raw).hexdigest()},
                }],
            }
            manifest_path = root / "posthoc_ingest_manifest.json"
            manifest_path.write_text(json.dumps(manifest))
            result = adapt_ingest_manifest(
                manifest_path=manifest_path,
                ingest_dir=root,
                output_dir=root / "adapted",
            )
            self.assertEqual(result["selected_run_count"], 1)
            self.assertEqual(result["total_tool_calls"], 1)
            self.assertEqual(result["total_tool_results"], 0)
            self.assertEqual(result["total_calls_missing_results"], 1)
            self.assertEqual(result["total_invalid_trace_structures"], 1)
            self.assertEqual(
                result["runs"][0]["ghostcap_trace_structure"]["unpaired_call_ids"],
                [result["runs"][0]["ghostcap_trace_structure"]["unpaired_call_ids"][0]],
            )

    def test_turn_boundaries_use_model_input_only(self):
        events = [
            {"seq": 1, "event_type": "model_input"},
            {"seq": 2, "event_type": "tool", "tool_call": {"tool_call_id": "c1", "tool_name": "read", "arguments": {}}, "tool_result": {"tool_call_id": "c1", "content": "a", "error": False}},
            {"seq": 3, "event_type": "model_input"},
            {"seq": 4, "event_type": "tool", "tool_call": {"tool_call_id": "c2", "tool_name": "write", "arguments": {}}, "tool_result": {"tool_call_id": "c2", "content": "b", "error": False}},
        ]
        trace, report = adapt_events(events)
        self.assertEqual([e["turn_index"] for e in trace if e["kind"] == "tool_call"], [1, 2])
        self.assertEqual(report["turn_boundary_source"], "model_input")
        self.assertTrue(report["ghostcap_trace_structure"]["valid"])


if __name__ == "__main__":
    unittest.main()
