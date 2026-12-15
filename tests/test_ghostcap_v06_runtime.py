"""Runtime adapter and end-to-end scripted evaluation tests."""
import json
import runpy
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from ghostcap_v06 import InstrumentedToolExecutor, ToolExecutionError, evaluate


class InstrumentedRuntimeTests(unittest.TestCase):
    def test_executor_records_real_call_state_effects_and_model_visibility(self):
        state = {"account": {"balance": 20}}
        calls = []

        def debit(account_id: str, amount: int):
            calls.append((account_id, amount))
            state["account"]["balance"] -= amount
            return {"debited": amount}

        def snapshots_diff(tool, arguments, before, after, result):
            self.assertEqual(tool, "debit")
            if before is None or after is None:
                return None
            old = before["account"]["balance"]
            new = after["account"]["balance"]
            return [{"path": "account.balance", "before": old, "after": new}] if old != new else []

        runtime = InstrumentedToolExecutor(
            {"debit": debit},
            state_snapshot=lambda: deepcopy(state),
            effect_observer=snapshots_diff,
        )
        runtime.begin_turn(1)
        result = runtime.invoke("debit-1", "debit", {"account_id": "A-1", "amount": 5})
        self.assertEqual(result, {"debited": 5})
        self.assertEqual(calls, [("A-1", 5)])
        trace_before_visibility = runtime.to_trace()
        self.assertIsNone(trace_before_visibility[1]["visible_before_turn"])
        runtime.begin_turn(2, visible_call_ids=["debit-1"])
        trace = runtime.to_trace()
        self.assertEqual(trace[0]["state_before"]["account"]["balance"], 20)
        self.assertEqual(trace[1]["visible_before_turn"], 2)
        self.assertEqual(trace[1]["effects"][0]["after"], 15)

        contract = {
            "schema_version": "0.6.0",
            "task_id": "debit-instrumented",
            "required_events": [{
                "id": "debit",
                "tool": "debit",
                "arguments": {"account_id": "A-1", "amount": 5},
                "result": {"debited": 5},
                "preconditions": [{"path": "account.balance", "op": "gte", "value": 5}],
            }],
            "dependencies": [],
            "goal_state": {"account.balance": 15},
            "protected_state": {},
            "require_effect_annotations": True,
        }
        scored = evaluate(contract, trace, {"account": {"balance": 20}}, state)
        self.assertTrue(scored["strict_success"], scored)

    def test_tool_failure_is_recorded_before_typed_exception_is_raised(self):
        def fail():
            raise RuntimeError("do not put exception messages in the trace")

        runtime = InstrumentedToolExecutor({"fail": fail})
        runtime.begin_turn(1)
        with self.assertRaises(ToolExecutionError) as raised:
            runtime.invoke("fail-1", "fail", {})
        self.assertEqual(raised.exception.error_type, "RuntimeError")
        trace = runtime.to_trace()
        self.assertEqual(len(trace), 2)
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"], {"error_type": "RuntimeError"})
        self.assertNotIn("do not put", json.dumps(trace))

    def test_effect_observer_failure_does_not_fabricate_empty_effect_list(self):
        def observer(*args):
            raise RuntimeError("observer unavailable")

        runtime = InstrumentedToolExecutor(
            {"read": lambda: {"ok": True}},
            effect_observer=observer,
        )
        runtime.begin_turn(1)
        runtime.invoke("read-1", "read", {})
        trace = runtime.to_trace()
        self.assertNotIn("effects", trace[1])
        self.assertEqual(runtime.instrumentation_errors[0]["source"], "effect_observer")

    def test_invalid_snapshot_prevents_tool_execution(self):
        calls = []
        runtime = InstrumentedToolExecutor(
            {"write": lambda: calls.append("executed") or {"ok": True}},
            state_snapshot=lambda: ["not", "an", "object"],
        )
        runtime.begin_turn(1)
        with self.assertRaises(TypeError):
            runtime.invoke("write-1", "write", {})
        self.assertEqual(calls, [])
        self.assertEqual(runtime.to_trace(), [])

    def test_non_object_tool_result_is_recorded_as_failure(self):
        runtime = InstrumentedToolExecutor({"bad": lambda: "not-a-dict"})
        runtime.begin_turn(1)
        with self.assertRaises(ToolExecutionError):
            runtime.invoke("bad-1", "bad", {})
        trace = runtime.to_trace()
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"]["error_type"], "NonObjectToolResult")

    def test_scripted_end_to_end_demo_classifies_all_six_scenarios(self):
        demo_path = Path(__file__).resolve().parents[1] / "tools" / "run_ghostcap_v06_runtime_demo.py"
        namespace = runpy.run_path(str(demo_path))
        with tempfile.TemporaryDirectory() as directory:
            summary = namespace["run_demo"](Path(directory))
            self.assertEqual(summary["scenario_count"], 6)
            self.assertEqual(summary["classification_matches"], 6)
            self.assertTrue(summary["all_classifications_match"])
            self.assertFalse(summary["model_inference_performed"])
            valid = json.loads((Path(directory) / "valid_60_minute_flow.json").read_text(encoding="utf-8"))
            unseen = json.loads((Path(directory) / "availability_result_not_exposed.json").read_text(encoding="utf-8"))
            self.assertTrue(valid["strict_success"])
            self.assertTrue(all("effects" in event for event in valid["trace"] if event["kind"] == "tool_result"))
            availability_result = next(
                event for event in unseen["trace"]
                if event["kind"] == "tool_result" and event["call_id"] == "availability-1"
            )
            self.assertIsNone(availability_result["visible_before_turn"])
            self.assertFalse(unseen["full_report"]["observation_provenance_satisfied"])


if __name__ == "__main__":
    unittest.main()
