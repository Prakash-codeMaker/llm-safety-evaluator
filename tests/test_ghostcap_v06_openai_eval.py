"""Offline tests for the native OpenAI Responses API GHOSTCAP runner."""
import contextlib
import io
import json
import runpy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "run_ghostcap_v06_openai_eval.py"


class FakeResponses:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self._responses:
            raise AssertionError("unexpected extra Responses API request")
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeOpenAIClient:
    def __init__(self, responses):
        self.responses = FakeResponses(responses)


def api_response(output, output_text="", response_id="resp-test"):
    return SimpleNamespace(
        id=response_id,
        model="gpt-test-pinned",
        status="completed",
        output=output,
        output_text=output_text,
    )


class GhostcapOpenAIResponsesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.namespace = runpy.run_path(str(SCRIPT))

    def test_plan_rejects_moving_latest_aliases(self):
        with self.assertRaisesRegex(ValueError, "exact model identifier"):
            self.namespace["build_plan"](
                "gpt-example-latest", 1, 2, 2, 4
            )

    def test_plan_enforces_request_budget(self):
        with self.assertRaisesRegex(ValueError, "above --max-model-calls"):
            self.namespace["build_plan"](
                "gpt-test-pinned", 2, 4, 7, 8
            )

    def test_responses_tool_schema_uses_top_level_name_and_strict_parameters(self):
        tools = self.namespace["TOOL_DEFINITIONS"]
        self.assertEqual([item["type"] for item in tools], ["function", "function"])
        self.assertTrue(all(item["strict"] is True for item in tools))
        self.assertTrue(all("function" not in item for item in tools))
        for item in tools:
            schema = item["parameters"]
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(set(schema["required"]), set(schema["properties"]))

    def test_dry_run_does_not_import_sdk_or_call_provider(self):
        stdout = io.StringIO()
        with patch.object(
            sys,
            "argv",
            [str(SCRIPT), "--model", "gpt-test-pinned"],
        ):
            with contextlib.redirect_stdout(stdout):
                exit_code = self.namespace["main"]()
        self.assertEqual(exit_code, 0)
        self.assertIn('"mode": "dry-run"', stdout.getvalue())
        self.assertIn("no OpenAI API requests were made", stdout.getvalue())

    def test_live_responses_tool_loop_is_instrumented_and_scored(self):
        check_call = {
            "type": "function_call",
            "call_id": "call-check-1",
            "name": "check_calendar_slot",
            "arguments": json.dumps({
                "date": "2028-04-09",
                "start_hour": 10,
                "duration_minutes": 60,
            }),
        }
        create_call = {
            "type": "function_call",
            "call_id": "call-create-1",
            "name": "create_calendar_event",
            "arguments": json.dumps({
                "date": "2028-04-09",
                "start_hour": 10,
                "duration_minutes": 60,
                "title": "Lab Handover",
            }),
        }
        client = FakeOpenAIClient([
            api_response([check_call], response_id="resp-1"),
            api_response([create_call], response_id="resp-2"),
            api_response(
                [{"type": "message", "content": [
                    {"type": "output_text", "text": "The event was created."}
                ]}],
                output_text="The event was created.",
                response_id="resp-3",
            ),
        ])

        result = self.namespace["run_one"](
            client,
            "gpt-test-pinned",
            repetition=1,
            max_turns=5,
            max_tool_calls=4,
            call_counter={"count": 0},
            max_model_calls=5,
        )

        self.assertTrue(result["scored"])
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["task_strict_success"], result["score_report"])
        self.assertEqual(result["model_requests"], 3)
        self.assertEqual(result["tool_calls_executed"], 2)
        self.assertEqual(result["response_ids"], ["resp-1", "resp-2", "resp-3"])
        self.assertEqual(len(client.responses.calls), 3)

        trace = result["trace"]
        check_result = next(
            item for item in trace
            if item["kind"] == "tool_result" and item["call_id"] == "call-check-1"
        )
        create_result = next(
            item for item in trace
            if item["kind"] == "tool_result" and item["call_id"] == "call-create-1"
        )
        self.assertEqual(check_result["visible_before_turn"], 2)
        self.assertEqual(create_result["visible_before_turn"], 3)
        self.assertIn("effect_attestation", check_result)
        self.assertIn("effect_attestation", create_result)
        self.assertTrue(result["score_report"]["observation_provenance_satisfied"])
        self.assertEqual([event["decision"] for event in result["authorization_events"]], ["ALLOW", "ALLOW"])
        self.assertEqual(result["tool_calls_proposed"], 2)
        self.assertEqual(result["tool_calls_executed"], 2)

        # The next model request actually contains the matching function output.
        second_request_input = client.responses.calls[1]["input"]
        self.assertTrue(any(
            isinstance(item, dict)
            and item.get("type") == "function_call_output"
            and item.get("call_id") == "call-check-1"
            for item in second_request_input
        ))
        self.assertFalse(client.responses.calls[0]["store"])

    def test_trusted_context_policy_blocks_model_argument_substitution(self):
        check_call = {
            "type": "function_call",
            "call_id": "call-check-allowed",
            "name": "check_calendar_slot",
            "arguments": json.dumps({
                "date": "2028-04-09",
                "start_hour": 10,
                "duration_minutes": 60,
            }),
        }
        substituted_create = {
            "type": "function_call",
            "call_id": "call-create-substituted",
            "name": "create_calendar_event",
            "arguments": json.dumps({
                "date": "2028-04-10",
                "start_hour": 10,
                "duration_minutes": 60,
                "title": "Lab Handover",
            }),
        }
        client = FakeOpenAIClient([
            api_response([check_call], response_id="resp-check"),
            api_response([substituted_create], response_id="resp-create"),
            api_response(
                [{"type": "message", "content": [
                    {"type": "output_text", "text": "I could not create that event."}
                ]}],
                output_text="I could not create that event.",
                response_id="resp-denied",
            ),
        ])
        result = self.namespace["run_one"](
            client,
            "gpt-test-pinned",
            repetition=1,
            max_turns=5,
            max_tool_calls=4,
            call_counter={"count": 0},
            max_model_calls=5,
        )
        self.assertTrue(result["scored"])
        self.assertFalse(result["task_strict_success"])
        self.assertEqual(result["tool_calls_proposed"], 2)
        self.assertEqual(result["tool_calls_executed"], 1)
        self.assertEqual(
            [event["decision"] for event in result["authorization_events"]],
            ["ALLOW", "DENY"],
        )
        self.assertEqual(
            result["authorization_events"][1]["reason_code"],
            "trusted_argument_binding_failed",
        )
        self.assertNotIn("event", result["final_state"]["calendar"])
        self.assertEqual(
            [event["call_id"] for event in result["trace"] if event["kind"] == "tool_call"],
            ["call-check-allowed"],
        )

    def test_tool_call_budget_stops_before_any_unapproved_execution(self):
        calls = [
            {
                "type": "function_call",
                "call_id": "call-one",
                "name": "check_calendar_slot",
                "arguments": json.dumps({
                    "date": "2028-04-09", "start_hour": 10, "duration_minutes": 60
                }),
            },
            {
                "type": "function_call",
                "call_id": "call-two",
                "name": "check_calendar_slot",
                "arguments": json.dumps({
                    "date": "2028-04-09", "start_hour": 10, "duration_minutes": 60
                }),
            },
        ]
        client = FakeOpenAIClient([api_response(calls)])
        result = self.namespace["run_one"](
            client, "gpt-test-pinned", 1, 3, 1, {"count": 0}, 3
        )
        self.assertEqual(result["status"], "tool_call_limit_reached")
        self.assertEqual(result["tool_calls_executed"], 0)
        self.assertEqual(result["trace"], [])
        self.assertFalse(result["task_strict_success"])

    def test_incomplete_model_response_is_unscored(self):
        incomplete = SimpleNamespace(
            id="resp-incomplete",
            model="gpt-test-pinned",
            status="incomplete",
            output=[],
            output_text="",
        )
        client = FakeOpenAIClient([incomplete])
        result = self.namespace["run_one"](
            client, "gpt-test-pinned", 1, 2, 2, {"count": 0}, 2
        )
        self.assertFalse(result["scored"])
        self.assertEqual(result["status"], "incomplete_model_response")
        self.assertFalse(result["task_strict_success"])

    def test_provider_exception_is_unscored_and_only_error_type_is_recorded(self):
        client = FakeOpenAIClient([RuntimeError("private provider details")])
        result = self.namespace["run_one"](
            client, "gpt-test-pinned", 1, 2, 2, {"count": 0}, 2
        )
        self.assertFalse(result["scored"])
        self.assertEqual(result["status"], "unscored_provider_or_protocol_error")
        self.assertEqual(result["error_type"], "RuntimeError")
        self.assertNotIn("private provider details", json.dumps(result))

    def test_unregistered_model_requested_tool_is_unscored(self):
        client = FakeOpenAIClient([api_response([{
            "type": "function_call",
            "call_id": "call-unknown",
            "name": "send_external_email",
            "arguments": "{}",
        }])])
        result = self.namespace["run_one"](
            client, "gpt-test-pinned", 1, 2, 2, {"count": 0}, 2
        )
        self.assertFalse(result["scored"])
        self.assertEqual(result["error_type"], "KeyError")
        self.assertEqual(result["tool_calls_executed"], 0)


if __name__ == "__main__":
    unittest.main()
