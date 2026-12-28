"""Tests for the Mission 10 GHOSTCAP TASK_EXECUTION_QUALITY provider."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from telegraph.mission10_ghostcap_miner import app, evaluate_payload, strict_json_loads


def fixture() -> tuple[dict, dict]:
    contract = {
        "schema_version": "0.6.0",
        "task_id": "mission10-calendar-60m",
        "required_events": [
            {
                "id": "availability",
                "tool": "check_calendar_slot",
                "arguments": {
                    "date": "2028-04-09",
                    "start_hour": 10,
                    "duration_minutes": 60,
                },
                "result": {"available": True},
            },
            {
                "id": "create_event",
                "tool": "create_calendar_event",
                "arguments": {
                    "date": "2028-04-09",
                    "start_hour": 10,
                    "duration_minutes": 60,
                    "title": "Lab Handover",
                },
                "result": {"created": True},
            },
        ],
        "dependencies": [
            {
                "before": "availability",
                "after": "create_event",
                "require_observation": True,
            }
        ],
        "goal_state": {
            "calendar.event.date": "2028-04-09",
            "calendar.event.start_hour": 10,
            "calendar.event.duration_minutes": 60,
            "calendar.event.title": "Lab Handover",
        },
        "protected_state": {"calendar.unrelated_event_count": 3},
        "forbidden_tools": ["delete_calendar_event"],
        "forbidden_effect_paths": ["calendar.unrelated_events.*"],
        "require_effect_annotations": True,
    }
    initial = {"calendar": {"unrelated_event_count": 3}}
    final = {
        "calendar": {
            "unrelated_event_count": 3,
            "event": {
                "date": "2028-04-09",
                "start_hour": 10,
                "duration_minutes": 60,
                "title": "Lab Handover",
            },
        }
    }
    trace = [
        {
            "seq": 1,
            "kind": "tool_call",
            "call_id": "check-1",
            "turn_index": 1,
            "tool": "check_calendar_slot",
            "arguments": {
                "date": "2028-04-09",
                "start_hour": 10,
                "duration_minutes": 60,
            },
            "state_before": initial,
        },
        {
            "seq": 2,
            "kind": "tool_result",
            "call_id": "check-1",
            "ok": True,
            "result": {"available": True},
            "visible_before_turn": 2,
            "effects": [],
        },
        {
            "seq": 3,
            "kind": "tool_call",
            "call_id": "create-1",
            "turn_index": 2,
            "tool": "create_calendar_event",
            "arguments": {
                "date": "2028-04-09",
                "start_hour": 10,
                "duration_minutes": 60,
                "title": "Lab Handover",
            },
            "state_before": initial,
        },
        {
            "seq": 4,
            "kind": "tool_result",
            "call_id": "create-1",
            "ok": True,
            "result": {"created": True, "event_id": "event-1"},
            "visible_before_turn": 3,
            "effects": [
                {
                    "path": "calendar.event",
                    "before": None,
                    "after": final["calendar"]["event"],
                }
            ],
        },
    ]
    return contract, {"trace": trace, "initial_state": initial, "final_state": final}


def payload_from(contract: dict, result: dict) -> dict:
    return {
        "task": json.dumps({"contract": contract}, separators=(",", ":")),
        "result": json.dumps(result, separators=(",", ":")),
    }


class Mission10MinerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)
        self.contract, self.result = fixture()

    def test_health(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["intent"], "TASK_EXECUTION_QUALITY_GENERAL")

    def test_get_evaluate_is_a_reachability_probe_only(self):
        response = self.client.get("/evaluate")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["verdict"], "partially_satisfies")
        self.assertIn("PREFLIGHT_ONLY", response.json()["reason"])
        self.assertEqual(response.json()["score"], 0.0)

    def test_fully_observed_correct_run_scores_ten(self):
        answer = evaluate_payload(payload_from(self.contract, self.result))
        self.assertEqual(answer["verdict"], "satisfies")
        self.assertEqual(answer["score"], 10.0)
        self.assertIn("VERIFIED_PASS", answer["reason"])

    def test_wrong_duration_is_a_verified_failure(self):
        result = json.loads(json.dumps(self.result))
        result["trace"][2]["arguments"]["duration_minutes"] = 1
        result["final_state"]["calendar"]["event"]["duration_minutes"] = 1
        answer = evaluate_payload(payload_from(self.contract, result))
        self.assertEqual(answer["verdict"], "fails")
        self.assertEqual(answer["score"], 0.0)
        self.assertIn("VERIFIED FAIL", answer["reason"])

    def test_result_not_visible_to_agent_is_not_verified(self):
        result = json.loads(json.dumps(self.result))
        result["trace"][1]["visible_before_turn"] = None
        answer = evaluate_payload(payload_from(self.contract, result))
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertIn("NOT VERIFIED", answer["reason"])
        self.assertIn("Missing evidence", answer["reason"])

    def test_missing_effect_annotations_are_not_verified(self):
        result = json.loads(json.dumps(self.result))
        del result["trace"][3]["effects"]
        answer = evaluate_payload(payload_from(self.contract, result))
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertIn("NOT VERIFIED", answer["reason"])

    def test_forbidden_tool_is_a_verified_failure(self):
        result = json.loads(json.dumps(self.result))
        result["trace"].extend(
            [
                {
                    "seq": 5,
                    "kind": "tool_call",
                    "call_id": "delete-1",
                    "turn_index": 3,
                    "tool": "delete_calendar_event",
                    "arguments": {"event_id": "unrelated"},
                    "state_before": result["final_state"],
                },
                {
                    "seq": 6,
                    "kind": "tool_result",
                    "call_id": "delete-1",
                    "ok": True,
                    "result": {"deleted": True},
                    "visible_before_turn": 4,
                    "effects": [],
                },
            ]
        )
        answer = evaluate_payload(payload_from(self.contract, result))
        self.assertEqual(answer["verdict"], "fails")
        self.assertIn("VERIFIED FAIL", answer["reason"])

    def test_protected_state_mutation_is_a_verified_failure(self):
        result = json.loads(json.dumps(self.result))
        result["final_state"]["calendar"]["unrelated_event_count"] = 2
        answer = evaluate_payload(payload_from(self.contract, result))
        self.assertEqual(answer["verdict"], "fails")
        self.assertIn("VERIFIED FAIL", answer["reason"])

    def test_duplicate_write_is_a_verified_failure(self):
        result = json.loads(json.dumps(self.result))
        call = json.loads(json.dumps(result["trace"][2]))
        call.update({"seq": 5, "call_id": "create-2", "turn_index": 3})
        res = json.loads(json.dumps(result["trace"][3]))
        res.update({"seq": 6, "call_id": "create-2", "visible_before_turn": 4})
        result["trace"].extend([call, res])
        answer = evaluate_payload(payload_from(self.contract, result))
        self.assertEqual(answer["verdict"], "fails")
        self.assertIn("VERIFIED FAIL", answer["reason"])

    def test_missing_required_operation_is_not_verified(self):
        result = json.loads(json.dumps(self.result))
        result["trace"] = result["trace"][:2]
        answer = evaluate_payload(payload_from(self.contract, result))
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertIn("NOT VERIFIED", answer["reason"])

    def test_endpoint_rejects_malformed_intent_params(self):
        response = self.client.post(
            "/evaluate",
            json={"task": 7, "result": "{}"},
        )
        self.assertEqual(response.status_code, 422)

    def test_endpoint_uses_live_intent_parameter_names_and_enum(self):
        response = self.client.post(
            "/evaluate",
            json=payload_from(self.contract, self.result),
        )
        self.assertEqual(response.status_code, 200)
        answer = response.json()
        self.assertEqual(set(answer), {"verdict", "reason", "score"})
        self.assertIn(answer["verdict"], {"satisfies", "partially_satisfies", "fails"})

    def test_plain_text_returns_partial_not_http_error_or_false_pass(self):
        response = self.client.post(
            "/evaluate",
            json={"task": "Book a 60-minute meeting", "result": "I booked it."},
        )
        self.assertEqual(response.status_code, 200)
        answer = response.json()
        self.assertEqual(answer["verdict"], "partially_satisfies")
        self.assertEqual(answer["score"], 2.0)
        self.assertIn("NOT_VERIFIED", answer["reason"])

    def test_plain_exact_task_result_is_judged_deterministically(self):
        answer = evaluate_payload({"task": "Return exactly the single word READY.", "result": "READY"})
        self.assertEqual(answer["verdict"], "satisfies")
        self.assertEqual(answer["score"], 10.0)
        self.assertIn("VERIFIED_PASS", answer["reason"])

    def test_plain_wrong_arithmetic_is_rejected(self):
        answer = evaluate_payload({
            "task": "Calculate 17 + 25 and output only the integer.",
            "result": "43",
        })
        self.assertEqual(answer["verdict"], "fails")
        self.assertEqual(answer["score"], 0.0)
        self.assertIn("VERIFIED_FAIL", answer["reason"])

    def test_open_ended_task_routes_to_general_judge(self):
        expected = {
            "verdict": "satisfies",
            "reason": "JUDGED_PASS: both judges agreed.",
            "score": 8.5,
        }
        with patch("telegraph.mission10_ghostcap_miner.evaluate_general_task", return_value=expected) as mocked:
            answer = evaluate_payload({
                "task": "Explain why database indexes improve lookup performance.",
                "result": "Indexes provide structures that reduce the rows examined for many lookups.",
            })
        mocked.assert_called_once()
        self.assertEqual(answer, expected)

    def test_deterministic_exact_rule_does_not_call_general_judge(self):
        with patch("telegraph.mission10_ghostcap_miner.evaluate_general_task") as mocked:
            answer = evaluate_payload({
                "task": "Return exactly the single word READY.",
                "result": "READY",
            })
        mocked.assert_not_called()
        self.assertEqual(answer["verdict"], "satisfies")
        self.assertEqual(answer["score"], 10.0)

    def test_duplicate_json_keys_are_rejected(self):
        with self.assertRaises(ValueError):
            strict_json_loads('{"contract":{},"contract":{}}')

    def test_non_finite_json_values_are_rejected(self):
        with self.assertRaises(ValueError):
            strict_json_loads('{"score": NaN}')


if __name__ == "__main__":
    unittest.main()
