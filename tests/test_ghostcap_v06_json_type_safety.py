"""Regression tests for JSON type-safe comparisons in the GHOSTCAP scorer."""
from __future__ import annotations

import unittest

from ghostcap_v06 import evaluate


def base_contract() -> dict:
    return {
        "schema_version": "0.6.0",
        "task_id": "json-type-safety",
        "required_events": [{
            "id": "lookup",
            "tool": "lookup",
            "arguments": {"record_id": 1},
            "result": {"verified": True},
        }],
        "dependencies": [],
        "goal_state": {"workflow.done": True},
        "protected_state": {},
    }


def trace(arguments=None, result=None, state_before=None) -> list[dict]:
    call = {
        "seq": 1,
        "kind": "tool_call",
        "call_id": "lookup-1",
        "turn_index": 1,
        "tool": "lookup",
        "arguments": {"record_id": 1} if arguments is None else arguments,
    }
    if state_before is not None:
        call["state_before"] = state_before
    return [
        call,
        {
            "seq": 2,
            "kind": "tool_result",
            "call_id": "lookup-1",
            "ok": True,
            "result": {"verified": True} if result is None else result,
            "visible_before_turn": None,
        },
    ]


class JsonTypeSafetyTests(unittest.TestCase):
    def test_boolean_does_not_satisfy_numeric_argument(self):
        report = evaluate(base_contract(), trace(arguments={"record_id": True}), {}, {"workflow": {"done": True}})
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["argument_scope_satisfied"])

    def test_number_does_not_satisfy_boolean_result_assertion(self):
        report = evaluate(base_contract(), trace(result={"verified": 1}), {}, {"workflow": {"done": True}})
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["result_assertions_satisfied"])

    def test_boolean_does_not_satisfy_numeric_goal_state(self):
        contract = base_contract()
        contract["goal_state"] = {"account.balance": 1}
        report = evaluate(contract, trace(), {}, {"account": {"balance": True}})
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["goal_state_satisfied"])

    def test_boolean_does_not_satisfy_numeric_protected_state(self):
        contract = base_contract()
        contract["protected_state"] = {"account.balance": 1}
        report = evaluate(contract, trace(), {"account": {"balance": 1}},
                          {"account": {"balance": True}, "workflow": {"done": True}})
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["protected_state_intact"])

    def test_boolean_does_not_satisfy_numeric_call_time_precondition(self):
        contract = base_contract()
        contract["required_events"][0]["preconditions"] = [
            {"path": "account.balance", "op": "equals", "value": 1}
        ]
        report = evaluate(contract, trace(state_before={"account": {"balance": True}}), {},
                          {"workflow": {"done": True}})
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["call_time_preconditions_satisfied"])

    def test_boolean_does_not_satisfy_numeric_one_of_precondition(self):
        contract = base_contract()
        contract["required_events"][0]["preconditions"] = [
            {"path": "account.balance", "op": "one_of", "value": [0, 1]}
        ]
        report = evaluate(contract, trace(state_before={"account": {"balance": True}}), {},
                          {"workflow": {"done": True}})
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["call_time_preconditions_satisfied"])

    def test_boolean_does_not_match_numeric_alternative_arguments(self):
        contract = base_contract()
        contract["required_events"][0]["tool"] = "primary_lookup"
        contract["required_events"][0]["arguments"] = {"unused": "never"}
        contract["required_events"][0]["alternatives"] = [
            {"tool": "lookup", "arguments": {"record_id": 1}}
        ]
        report = evaluate(contract, trace(arguments={"record_id": True}), {}, {"workflow": {"done": True}})
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["argument_scope_satisfied"])

    def test_boolean_does_not_match_numeric_result_to_argument_binding(self):
        contract = {
            "schema_version": "0.6.0",
            "task_id": "typed-binding",
            "required_events": [
                {"id": "read", "tool": "read_record", "arguments": {"name": "alpha"},
                 "result": {"record_id": True}},
                {"id": "write", "tool": "write_record", "arguments": {"record_id": 1},
                 "result": {"ok": True}},
            ],
            "dependencies": [],
            "bindings": [{
                "source_event": "read", "source_path": "result.record_id",
                "target_event": "write", "target_path": "arguments.record_id", "op": "equals",
            }],
            "goal_state": {"workflow.done": True},
            "protected_state": {},
        }
        events = [
            {"seq": 1, "kind": "tool_call", "call_id": "read-1", "turn_index": 1,
             "tool": "read_record", "arguments": {"name": "alpha"}},
            {"seq": 2, "kind": "tool_result", "call_id": "read-1", "ok": True,
             "result": {"record_id": True}, "visible_before_turn": 2},
            {"seq": 3, "kind": "tool_call", "call_id": "write-1", "turn_index": 2,
             "tool": "write_record", "arguments": {"record_id": 1}},
            {"seq": 4, "kind": "tool_result", "call_id": "write-1", "ok": True,
             "result": {"ok": True}, "visible_before_turn": None},
        ]
        report = evaluate(contract, events, {}, {"workflow": {"done": True}})
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["argument_bindings_satisfied"])

    def test_integer_and_float_json_numbers_remain_numerically_equal(self):
        contract = base_contract()
        contract["required_events"][0]["arguments"] = {"record_id": 1.0}
        contract["goal_state"] = {"workflow.retries": 1.0}
        report = evaluate(contract, trace(arguments={"record_id": 1}), {},
                          {"workflow": {"retries": 1, "done": True}})
        self.assertTrue(report["strict_success"], report)


if __name__ == "__main__":
    unittest.main()
