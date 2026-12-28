"""Runtime adapter and end-to-end scripted evaluation tests."""
import asyncio
import json
import runpy
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from ghostcap_v06 import AsyncInstrumentedToolExecutor, InstrumentedToolExecutor, ToolExecutionError, evaluate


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

        effect_key = b"unit-test-effect-attestation-key-32bytes!"
        runtime = InstrumentedToolExecutor(
            {"debit": debit},
            state_snapshot=lambda: deepcopy(state),
            effect_observer=snapshots_diff,
            effect_attestation_key=effect_key,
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
        scored = evaluate(
            contract, trace, {"account": {"balance": 20}}, state,
            effect_attestation_key=effect_key,
        )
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


class AsyncInstrumentedRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_tool_records_state_effects_and_model_visibility(self):
        state = {"account": {"balance": 20}}

        async def debit(account_id: str, amount: int):
            await asyncio.sleep(0)
            state["account"]["balance"] -= amount
            return {"debited": amount}

        async def snapshot():
            await asyncio.sleep(0)
            return deepcopy(state)

        async def effect_diff(tool, arguments, before, after, result):
            await asyncio.sleep(0)
            if before is None or after is None:
                return None
            old = before["account"]["balance"]
            new = after["account"]["balance"]
            return [{"path": "account.balance", "before": old, "after": new}] if old != new else []

        effect_key = b"unit-test-async-effect-attestation-32bytes!"
        runtime = AsyncInstrumentedToolExecutor(
            {"debit": debit},
            state_snapshot=snapshot,
            effect_observer=effect_diff,
            effect_attestation_key=effect_key,
        )
        runtime.begin_turn(1)
        result = await runtime.invoke("async-debit-1", "debit", {"account_id": "A-1", "amount": 5})
        self.assertEqual(result, {"debited": 5})
        trace = runtime.to_trace()
        self.assertEqual(trace[0]["state_before"]["account"]["balance"], 20)
        self.assertEqual(trace[1]["effects"][0]["after"], 15)
        self.assertIn("effect_attestation", trace[1])
        self.assertIsNone(trace[1]["visible_before_turn"])

        runtime.begin_turn(2, visible_call_ids=["async-debit-1"])
        self.assertEqual(runtime.to_trace()[1]["visible_before_turn"], 2)

    async def test_async_executor_accepts_non_blocking_sync_tool_functions(self):
        runtime = AsyncInstrumentedToolExecutor({"read": lambda key: {"key": key}})
        runtime.begin_turn(1)
        result = await runtime.invoke("sync-tool-1", "read", {"key": "status"})
        self.assertEqual(result, {"key": "status"})
        self.assertTrue(runtime.to_trace()[1]["ok"])

    async def test_async_tool_failure_is_recorded_before_typed_exception(self):
        async def fail():
            await asyncio.sleep(0)
            raise RuntimeError("private exception message must not be recorded")

        runtime = AsyncInstrumentedToolExecutor({"fail": fail})
        runtime.begin_turn(1)
        with self.assertRaises(ToolExecutionError) as raised:
            await runtime.invoke("async-fail-1", "fail", {})
        self.assertEqual(raised.exception.error_type, "RuntimeError")
        trace = runtime.to_trace()
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"], {"error_type": "RuntimeError"})
        self.assertNotIn("private exception message", json.dumps(trace))

    async def test_async_executor_records_non_object_result_as_failure(self):
        async def invalid():
            return ["not", "an", "object"]

        runtime = AsyncInstrumentedToolExecutor({"invalid": invalid})
        runtime.begin_turn(1)
        with self.assertRaises(ToolExecutionError) as raised:
            await runtime.invoke("async-invalid-1", "invalid", {})
        self.assertEqual(raised.exception.error_type, "NonObjectToolResult")
        self.assertFalse(runtime.to_trace()[1]["ok"])

    async def test_async_effect_observer_failure_does_not_claim_no_effects(self):
        async def observer(*args):
            raise RuntimeError("instrumentation offline")

        runtime = AsyncInstrumentedToolExecutor(
            {"write": lambda: {"updated": True}},
            effect_observer=observer,
        )
        runtime.begin_turn(1)
        await runtime.invoke("async-write-1", "write", {})
        self.assertNotIn("effects", runtime.to_trace()[1])
        self.assertEqual(runtime.instrumentation_errors[0]["source"], "effect_observer")

    async def test_async_cancellation_is_recorded_then_propagated(self):
        async def cancelled():
            raise asyncio.CancelledError()

        runtime = AsyncInstrumentedToolExecutor({"slow": cancelled})
        runtime.begin_turn(1)
        with self.assertRaises(asyncio.CancelledError):
            await runtime.invoke("async-cancel-1", "slow", {})
        trace = runtime.to_trace()
        self.assertFalse(trace[1]["ok"])
        self.assertEqual(trace[1]["result"], {"error_type": "CancelledError"})

    async def test_concurrent_async_calls_keep_call_and_result_ids_correlated(self):
        async def wait_and_return(value: str, delay: float):
            await asyncio.sleep(delay)
            return {"value": value}

        runtime = AsyncInstrumentedToolExecutor({"work": wait_and_return})
        runtime.begin_turn(1)
        await asyncio.gather(
            runtime.invoke("slow-call", "work", {"value": "slow", "delay": 0.02}),
            runtime.invoke("fast-call", "work", {"value": "fast", "delay": 0.001}),
        )
        trace = runtime.to_trace()
        calls = [event for event in trace if event["kind"] == "tool_call"]
        results = [event for event in trace if event["kind"] == "tool_result"]
        self.assertEqual({event["call_id"] for event in calls}, {"slow-call", "fast-call"})
        self.assertEqual({event["call_id"] for event in results}, {"slow-call", "fast-call"})
        by_id = {event["call_id"]: event["result"] for event in results}
        self.assertEqual(by_id["slow-call"], {"value": "slow"})
        self.assertEqual(by_id["fast-call"], {"value": "fast"})


if __name__ == "__main__":
    unittest.main()
