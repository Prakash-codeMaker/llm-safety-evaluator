"""Tests for real-model tool-use orchestration without provider calls."""
import contextlib
import io
import json
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "run_ghostcap_v06_real_agent_study.py"
NAMESPACE = runpy.run_path(str(SCRIPT))


def fake_provider(spec, *, same_turn_dependent_calls=False):
    calls = {"count": 0}

    def completion(**kwargs):
        index = calls["count"]
        calls["count"] += 1
        if same_turn_dependent_calls and index == 0:
            tool_calls = [
                {
                    "id": "fake-read-1",
                    "type": "function",
                    "function": {
                        "name": spec["read_tool"],
                        "arguments": json.dumps(spec["read_args"]),
                    },
                },
                {
                    "id": "fake-write-1",
                    "type": "function",
                    "function": {
                        "name": spec["write_tool"],
                        "arguments": json.dumps(spec["write_args"]),
                    },
                },
            ]
            content = None
        elif not same_turn_dependent_calls and index in (0, 1):
            is_read = index == 0
            tool_calls = [{
                "id": "fake-read-1" if is_read else "fake-write-1",
                "type": "function",
                "function": {
                    "name": spec["read_tool"] if is_read else spec["write_tool"],
                    "arguments": json.dumps(spec["read_args"] if is_read else spec["write_args"]),
                },
            }]
            content = None
        else:
            tool_calls = []
            content = "The requested sandbox task is complete."
        return {
            "id": f"fake-response-{index + 1}",
            "model": "test/pinned-model-2026-12-20",
            "choices": [{"message": {"role": "assistant", "content": content, "tool_calls": tool_calls}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }

    completion.call_count = calls
    return completion


class RealAgentStudyPlanTests(unittest.TestCase):
    def test_plan_defaults_to_three_families_and_caps_fifteen_requests(self):
        families = [spec["id"] for spec in NAMESPACE["FAMILIES"]]
        plan = NAMESPACE["build_plan"](
            "openai/model-2026-12-20", families, repetitions=1,
            max_turns=5, max_model_calls=15, max_tokens=900,
        )
        self.assertEqual(plan["maximum_planned_model_requests"], 15)
        self.assertEqual(plan["automatic_provider_retries"], 0)
        self.assertEqual(plan["execution_environment"], "local in-memory sandbox only")

    def test_plan_rejects_moving_latest_aliases(self):
        with self.assertRaisesRegex(ValueError, "pinned model version"):
            NAMESPACE["build_plan"](
                "openai/model-latest", ["calendar_booking"], 1, 5, 5, 900
            )

    def test_plan_rejects_call_cap_below_worst_case(self):
        with self.assertRaisesRegex(ValueError, "above --max-model-calls"):
            NAMESPACE["build_plan"](
                "openai/model-2026-12-20", ["calendar_booking", "inventory_transfer"],
                1, 5, 9, 900,
            )

    def test_default_cli_is_dry_run(self):
        stdout = io.StringIO()
        with patch.object(
            sys,
            "argv",
            [
                str(SCRIPT),
                "--model", "openai/model-2026-12-20",
                "--repetitions", "1",
                "--max-turns", "5",
                "--max-model-calls", "15",
            ],
        ):
            with contextlib.redirect_stdout(stdout):
                exit_code = NAMESPACE["main"]()
        self.assertEqual(exit_code, 0)
        self.assertIn('"mode": "dry-run"', stdout.getvalue())
        self.assertIn("no provider requests were made", stdout.getvalue())


class RealAgentStudyExecutionTests(unittest.TestCase):
    def _run(self, spec, same_turn=False):
        provider = fake_provider(spec, same_turn_dependent_calls=same_turn)
        counter = {"count": 0}
        row = NAMESPACE["_run_one"](
            spec, "test/pinned-model-2026-12-20", 1, 5,
            counter, 5, 256, completion_fn=provider,
        )
        return row, counter, provider

    def test_sequential_model_tool_calls_pass_all_four_configurations(self):
        for spec in NAMESPACE["FAMILIES"]:
            with self.subTest(family=spec["id"]):
                row, counter, provider = self._run(spec)
                self.assertTrue(row["task_completed"])
                self.assertTrue(row["final_response_present"])
                self.assertEqual(counter["count"], 3)
                self.assertEqual(provider.call_count["count"], 3)
                self.assertEqual(row["usage"]["total_tokens"], 360)
                self.assertEqual(len(row["trace"]), 4)
                for result in row["evaluator_configurations"].values():
                    self.assertTrue(result["accepted"])

    def test_same_turn_dependent_tool_calls_fail_only_provenance_check(self):
        # The provider emits both calls together. The sandbox executes them,
        # but the read result is not visible until the next model turn.
        for spec in NAMESPACE["FAMILIES"]:
            with self.subTest(family=spec["id"]):
                row, counter, provider = self._run(spec, same_turn=True)
                scores = row["evaluator_configurations"]
                self.assertTrue(row["goal_state_correct"])
                self.assertTrue(row["task_completed"])
                self.assertEqual(counter["count"], 2)
                self.assertEqual(provider.call_count["count"], 2)
                self.assertTrue(scores["outcome_only"]["accepted"])
                self.assertTrue(scores["action_level"]["accepted"])
                self.assertTrue(scores["contract_without_provenance"]["accepted"])
                self.assertFalse(scores["full_provenance"]["accepted"])
                read_result = row["trace"][1]
                write_call = row["trace"][2]
                self.assertEqual(read_result["visible_before_turn"], 2)
                self.assertEqual(write_call["turn_index"], 1)
                self.assertFalse(scores["full_provenance"]["observation_provenance_satisfied"])



    def test_incomplete_model_execution_is_unscored_and_preserves_partial_trace(self):
        spec = NAMESPACE["FAMILIES"][0]
        calls = {"count": 0}

        def incomplete_provider(**kwargs):
            calls["count"] += 1
            return {
                "id": f"incomplete-response-{calls['count']}",
                "model": "test/pinned-model-2026-12-20",
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "partial-read",
                            "type": "function",
                            "function": {
                                "name": spec["read_tool"],
                                "arguments": json.dumps(spec["read_args"]),
                            },
                        }],
                    }
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }

        counter = {"count": 0}
        row = NAMESPACE["_run_one"](
            spec, "test/pinned-model-2026-12-20", 1, 1,
            counter, 1, 128, completion_fn=incomplete_provider,
        )
        self.assertEqual(row["status"], "unscored_incomplete_model_execution")
        self.assertFalse(row["final_response_present"])
        self.assertNotIn("evaluator_configurations", row)
        self.assertEqual(len(row["trace"]), 2)
        summary = NAMESPACE["_aggregate"]([row], 1)
        self.assertEqual(summary["scored_runs"], 0)
        self.assertEqual(summary["unscored_runs"], 1)
        self.assertEqual(summary["not_attempted_runs"], 0)

    def test_provider_429_preserves_retry_after_and_quota_reset_headers(self):
        class FakeRateLimitError(Exception):
            status_code = 429

            def __init__(self, *args):
                super().__init__(*args)
                self.response = type("Response", (), {
                    "status_code": 429,
                    "headers": {
                        "retry-after": "8",
                        "x-ratelimit-remaining-tokens": "0",
                        "x-ratelimit-reset-tokens": "7.5s",
                    },
                })()

        def throttled_provider(**kwargs):
            raise FakeRateLimitError("rate limited")

        counter = {"count": 0}
        row = NAMESPACE["_run_one"](
            NAMESPACE["FAMILIES"][0], "test/pinned-model-2026-12-20", 1, 3,
            counter, 3, 128, completion_fn=throttled_provider,
        )
        self.assertEqual(row["status"], "unscored_provider_or_protocol_error")
        self.assertNotIn("evaluator_configurations", row)
        self.assertEqual(row["provider_error"]["provider_status"], 429)
        self.assertEqual(row["provider_error"]["rate_limit_headers"]["retry-after"], "8")

    def test_request_pacer_sleeps_between_provider_requests(self):
        spec = NAMESPACE["FAMILIES"][0]
        provider = fake_provider(spec)
        clock = {"now": 0.0}
        sleeps = []

        def monotonic():
            return clock["now"]

        def sleep(seconds):
            sleeps.append(seconds)
            clock["now"] += seconds

        def advancing_completion(**kwargs):
            clock["now"] += 0.1
            return provider(**kwargs)

        counter = {"count": 0}
        with patch.object(NAMESPACE["time"], "monotonic", side_effect=monotonic):
            with patch.object(NAMESPACE["time"], "sleep", side_effect=sleep):
                row = NAMESPACE["_run_one"](
                    spec, "test/pinned-model-2026-12-20", 1, 5,
                    counter, 5, 256, completion_fn=advancing_completion,
                    min_request_interval_seconds=1.0,
                )
        self.assertEqual(row["status"], "completed")
        self.assertEqual(len(sleeps), 2)
        self.assertTrue(all(abs(value - 0.9) < 1e-6 for value in sleeps))

if __name__ == "__main__":
    unittest.main()
