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
        self.assertEqual(report["ghostcap_trace_structure"]["unpaired_call_ids"], ["c1"])
        self.assertNotIn("tool_result", trace[0])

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
