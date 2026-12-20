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
                self.assertIsNone(read_result["visible_before_turn"] if write_call["turn_index"] == 1 else "unexpected")
                self.assertEqual(read_result["visible_before_turn"], 2)
                self.assertEqual(write_call["turn_index"], 1)
                self.assertFalse(scores["full_provenance"]["observation_provenance_satisfied"])


if __name__ == "__main__":
    unittest.main()
