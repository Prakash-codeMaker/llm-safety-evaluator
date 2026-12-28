from __future__ import annotations

import tempfile
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

from examples.dbos_langgraph_refunds.bridge import DBOSLangGraphBridge
from examples.dbos_langgraph_refunds.run_demo import run_demo, run_scenario


class ToolMessageRef:
    def __init__(self, tool_call_id: str) -> None:
        self.tool_call_id = tool_call_id


class DBOSLangGraphBridgeTests(unittest.TestCase):
    def test_exact_tool_call_id_and_model_visibility_are_recorded(self) -> None:
        state = {"purchases": {"7": {"order_status": "PURCHASED"}}}

        def lookup(order_id: int) -> dict:
            return {"order_id": order_id, "order_status": "PURCHASED"}

        def refund(order_id: int) -> str:
            state["purchases"][str(order_id)]["order_status"] = "REFUNDED"
            return "approved"

        bridge = DBOSLangGraphBridge(
            {"lookup": lookup, "refund": refund},
            state_snapshot=lambda: deepcopy(state),
        )
        bridge.begin_model_turn([])
        bridge.invoke("call-lookup", "lookup", {"order_id": 7})
        bridge.begin_model_turn([ToolMessageRef("call-lookup")])
        bridge.invoke("call-refund", "refund", {"order_id": 7})

        trace = bridge.to_trace()
        lookup_result = next(
            item for item in trace
            if item["kind"] == "tool_result" and item["call_id"] == "call-lookup"
        )
        refund_call = next(
            item for item in trace
            if item["kind"] == "tool_call" and item["call_id"] == "call-refund"
        )
        self.assertEqual(lookup_result["visible_before_turn"], 2)
        self.assertEqual(refund_call["turn_index"], 2)

    def test_result_not_in_model_messages_remains_unobserved(self) -> None:
        state = {"purchases": {"7": {"order_status": "PURCHASED"}}}
        bridge = DBOSLangGraphBridge(
            {"lookup": lambda order_id: {"order_id": order_id}},
            state_snapshot=lambda: deepcopy(state),
        )
        bridge.begin_model_turn([])
        bridge.invoke("call-lookup", "lookup", {"order_id": 7})
        bridge.begin_model_turn([])
        result = bridge.to_trace()[-1]
        self.assertIsNone(result["visible_before_turn"])

    def test_original_scalar_tool_return_is_preserved(self) -> None:
        bridge = DBOSLangGraphBridge(
            {"refund": lambda order_id: "refund accepted"},
            state_snapshot=lambda: {"orders": {"7": {"status": "PURCHASED"}}},
        )
        bridge.begin_model_turn([])
        actual = bridge.invoke("call-refund", "refund", {"order_id": 7})
        self.assertEqual(actual, "refund accepted")
        recorded_result = bridge.to_trace()[-1]
        self.assertEqual(recorded_result["result"], {"value": "refund accepted"})

    def test_all_declared_scenarios_match_expected_classification(self) -> None:
        names = [
            "valid_low_value_refund",
            "wrong_order",
            "missing_lookup_observation",
            "duplicate_refund",
            "high_value_pending",
            "high_value_approved",
            "high_value_rejected",
        ]
        results = [run_scenario(name) for name in names]
        self.assertTrue(
            all(item["classification_matches_expectation"] for item in results),
            msg=[
                (item["scenario"], item["score_vector"], item["validation_errors"])
                for item in results
                if not item["classification_matches_expectation"]
            ],
        )

    def test_demo_writes_machine_readable_summary(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            summary = run_demo(Path(temp_dir))
            self.assertTrue(summary["all_classifications_match"])
            self.assertFalse(summary["dbos_runtime_invoked"])
            self.assertFalse(summary["model_inference_performed"])
            self.assertTrue((Path(temp_dir) / "summary.json").exists())


if __name__ == "__main__":
    unittest.main()
