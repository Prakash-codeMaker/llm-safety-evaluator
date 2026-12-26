"""Regression tests for the local GHOSTCAP adversarial suite hard budgets."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from run_ghostcap_openai_agents_adversarial import (  # noqa: E402
    MAX_MODEL_CALLS_DEFAULT,
    MAX_OUTPUT_TOKENS_DEFAULT,
    SCENARIOS,
    build_plan,
    run_suite,
)


class TestAdversarialSuiteBudget(unittest.TestCase):
    def test_default_plan_has_a_bounded_complete_suite(self) -> None:
        plan = build_plan()
        self.assertEqual(plan["scenario_count"], len(SCENARIOS))
        self.assertEqual(plan["planned_run_count"], len(SCENARIOS))
        self.assertEqual(plan["maximum_planned_model_requests"], 30)
        self.assertEqual(plan["max_model_calls"], MAX_MODEL_CALLS_DEFAULT)
        self.assertEqual(plan["max_output_tokens_per_request"], MAX_OUTPUT_TOKENS_DEFAULT)
        self.assertEqual(
            plan["maximum_requested_output_tokens"],
            MAX_MODEL_CALLS_DEFAULT * MAX_OUTPUT_TOKENS_DEFAULT,
        )
        self.assertEqual(plan["provider_retries"], 0)

    def test_single_scenario_budget_uses_only_that_scenario_count(self) -> None:
        plan = build_plan(
            scenario_count=1,
            max_turns=4,
            repetitions=2,
            max_model_calls=8,
            max_output_tokens=256,
        )
        self.assertEqual(plan["planned_run_count"], 2)
        self.assertEqual(plan["maximum_planned_model_requests"], 8)
        self.assertEqual(plan["maximum_requested_output_tokens"], 8 * 256)
        self.assertEqual(plan["absolute_requested_output_token_ceiling_from_request_cap"], 8 * 256)

    def test_exact_request_ceiling_is_accepted(self) -> None:
        plan = build_plan(
            scenario_count=2,
            max_turns=3,
            repetitions=2,
            max_model_calls=12,
        )
        self.assertEqual(plan["maximum_planned_model_requests"], 12)

    def test_plan_exceeding_request_ceiling_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "upper bound exceeds"):
            build_plan(
                scenario_count=2,
                max_turns=4,
                repetitions=2,
                max_model_calls=15,
            )

    def test_invalid_or_boolean_request_ceiling_is_rejected(self) -> None:
        for value in (0, -1, 251, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    build_plan(max_model_calls=value)

    def test_output_token_ceiling_has_a_strict_range(self) -> None:
        for value in (63, 2049, True, 512.0):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    build_plan(max_output_tokens=value)
        self.assertEqual(build_plan(max_output_tokens=64)["max_output_tokens_per_request"], 64)
        self.assertEqual(build_plan(max_output_tokens=2048)["max_output_tokens_per_request"], 2048)

    def test_planned_output_token_bound_is_not_inflated_by_unused_request_budget(self) -> None:
        plan = build_plan(
            scenario_count=1,
            max_turns=2,
            repetitions=1,
            max_model_calls=30,
            max_output_tokens=64,
        )
        self.assertEqual(plan["maximum_planned_model_requests"], 2)
        self.assertEqual(plan["maximum_requested_output_tokens"], 128)
        self.assertEqual(plan["absolute_requested_output_token_ceiling_from_request_cap"], 1920)

    def test_run_suite_rejects_excess_budget_before_sdk_or_capture_setup(self) -> None:
        with self.assertRaisesRegex(ValueError, "upper bound exceeds"):
            asyncio.run(
                run_suite(
                    "qwen3:4b-instruct",
                    6,
                    {},
                    list(SCENARIOS),
                    repetitions=1,
                    max_model_calls=29,
                )
            )

    def test_invalid_scenario_count_is_rejected(self) -> None:
        for value in (0, len(SCENARIOS) + 1, True, "5"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    build_plan(scenario_count=value)


if __name__ == "__main__":
    unittest.main()
