from __future__ import annotations
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from reconcile_native_sessions import reconcile_case, _deepseek_source_events, _claude_source_events


class NativeSessionReconciliationTests(unittest.TestCase):
    def test_available_native_archive_reference_without_bytes_is_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp) / "SAMPLE-001"
            evidence = case / "evidence"
            evidence.mkdir(parents=True)
            trace = [
                {
                    "seq": 1,
                    "event_type": "native_session_archive",
                    "status": "available",
                    "artifact": "native_sessions/deepseek-session.trace.jsonl",
                    "sha256": "a" * 64,
                    "redacted": True,
                },
                {
                    "seq": 2, "event_type": "tool", "session_id": "s1",
                    "tool_call": {"tool_call_id": "c1", "tool_name": "exec", "arguments": {}},
                    "tool_result": None,
                },
            ]
            (evidence / "normalized_trace_events.json").write_text(json.dumps(trace))
            result = reconcile_case(case)
            self.assertEqual(
                result["status"],
                "available_native_archive_references_but_bytes_not_in_public_package",
            )
            self.assertEqual(result["native_archive_available_reference_count"], 1)
            self.assertEqual(result["available_archive_references"][0]["sha256"], "a" * 64)

    def test_deepseek_native_result_detected(self):
        records = [
            {"method": "session.event", "params": {"sessionId": "s1", "event": {
                "type": "tool/call", "data": {"callId": "c1", "name": "exec"}}}},
            {"method": "session.event", "params": {"sessionId": "s1", "event": {
                "type": "tool/result", "data": {"message": {
                    "source": {"callId": "c1"}, "content": [{"type": "text", "text": "done"}]
                }}}}},
        ]
        calls, results = _deepseek_source_events(records)
        self.assertEqual(calls, [("s1", "c1")])
        self.assertEqual(results, [("s1", "c1")])

    def test_claude_native_tool_use_and_result_detected(self):
        records = [
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {}}
            ]}},
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_1", "content": "file"}
            ]}},
        ]
        calls, results = _claude_source_events(records)
        self.assertEqual(calls, [(None, "toolu_1")])
        self.assertEqual(results, [(None, "toolu_1")])

    def test_missing_normalized_result_found_in_raw_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp) / "SAMPLE-001"
            evidence = case / "evidence"
            archive_dir = evidence / "native_session_archives"
            archive_dir.mkdir(parents=True)
            trace = [{
                "seq": 1, "event_type": "tool", "session_id": "s1",
                "tool_call": {"tool_call_id": "c1", "tool_name": "exec", "arguments": {}},
                "tool_result": None,
            }]
            (evidence / "normalized_trace_events.json").write_text(json.dumps(trace))
            raw = [
                {"method": "session.event", "params": {"sessionId": "s1", "event": {
                    "type": "tool/call", "data": {"callId": "c1"}}}},
                {"method": "session.event", "params": {"sessionId": "s1", "event": {
                    "type": "tool/result", "data": {"message": {"source": {"callId": "c1"}}}}}},
            ]
            (archive_dir / "deepseek-session.trace.jsonl").write_text("".join(json.dumps(x) + "\n" for x in raw))
            result = reconcile_case(case)
            self.assertEqual(
                result["classification_counts"]["raw_result_present_but_normalized_result_missing"], 1
            )

    def test_does_not_match_raw_events_from_different_deepseek_session(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp) / "SAMPLE-001"
            evidence = case / "evidence"
            archive_dir = evidence / "native_session_archives"
            archive_dir.mkdir(parents=True)
            trace = [{
                "seq": 1, "event_type": "tool", "session_id": "session-a",
                "tool_call": {"tool_call_id": "c1", "tool_name": "exec", "arguments": {}},
                "tool_result": None,
            }]
            (evidence / "normalized_trace_events.json").write_text(json.dumps(trace))
            raw = [
                {"method": "session.event", "params": {"sessionId": "session-b", "event": {
                    "type": "tool/call", "data": {"callId": "c1"}}}},
                {"method": "session.event", "params": {"sessionId": "session-b", "event": {
                    "type": "tool/result", "data": {"message": {"source": {"callId": "c1"}}}}}},
            ]
            (archive_dir / "deepseek-session.trace.jsonl").write_text(
                "".join(json.dumps(x) + "\n" for x in raw)
            )
            result = reconcile_case(case)
            self.assertEqual(
                result["classification_counts"]["same_call_id_exists_only_in_different_raw_session"], 1
            )
            self.assertEqual(result["missing_results"][0]["raw_result_count_for_id"], 0)
            self.assertEqual(result["missing_results"][0]["raw_result_count_any_session"], 1)
            self.assertEqual(result["missing_results"][0]["matching_basis"], "session_id_and_call_id")

    def test_raw_result_with_missing_normalized_session_is_not_overclaimed(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp) / "SAMPLE-001"
            evidence = case / "evidence"
            archive_dir = evidence / "native_session_archives"
            archive_dir.mkdir(parents=True)
            trace = [{
                "seq": 1, "event_type": "tool", "session_id": None,
                "tool_call": {"tool_call_id": "c1", "tool_name": "exec", "arguments": {}},
                "tool_result": None,
            }]
            (evidence / "normalized_trace_events.json").write_text(json.dumps(trace))
            raw = [
                {"method": "session.event", "params": {"sessionId": "session-a", "event": {
                    "type": "tool/call", "data": {"callId": "c1"}}}},
                {"method": "session.event", "params": {"sessionId": "session-a", "event": {
                    "type": "tool/result", "data": {"message": {"source": {"callId": "c1"}}}}}},
            ]
            (archive_dir / "deepseek-session.trace.jsonl").write_text(
                "".join(json.dumps(x) + "\n" for x in raw)
            )
            result = reconcile_case(case)
            self.assertEqual(
                result["classification_counts"]["raw_result_present_but_normalized_session_missing"], 1
            )
            self.assertEqual(
                result["missing_results"][0]["matching_basis"],
                "call_id_only_normalized_session_missing",
            )

    def test_missing_normalized_and_native_result_stays_unresolved(self):
        with tempfile.TemporaryDirectory() as temp:
            case = Path(temp) / "SAMPLE-001"
            evidence = case / "evidence"
            archive_dir = evidence / "native_session_archives"
            archive_dir.mkdir(parents=True)
            trace = [{
                "seq": 1, "event_type": "tool", "session_id": "s1",
                "tool_call": {"tool_call_id": "c1", "tool_name": "exec", "arguments": {}},
                "tool_result": None,
            }]
            (evidence / "normalized_trace_events.json").write_text(json.dumps(trace))
            raw = [{"method": "session.event", "params": {"sessionId": "s1", "event": {
                "type": "tool/call", "data": {"callId": "c1"}}}}]
            (archive_dir / "deepseek-session.trace.jsonl").write_text(json.dumps(raw[0]) + "\n")
            result = reconcile_case(case)
            self.assertEqual(
                result["classification_counts"]["raw_result_absent_from_archived_session"], 1
            )


if __name__ == "__main__":
    unittest.main()
