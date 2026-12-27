from __future__ import annotations

import unittest

from tools.plan_ghostcap_model_matrix import build_matrix_plan


MODELS = ["qwen3:4b-instruct", "llama3.2:3b", "mistral:7b"]


class ModelMatrixPlanTests(unittest.TestCase):
    def test_three_model_two_repetition_plan_fits_180_call_budget(self):
        plan = build_matrix_plan(MODELS, repetitions=2, max_turns=6, max_total_model_calls=180)
        self.assertEqual(plan["model_count"], 3)
        self.assertEqual(plan["planned_run_count"], 6)
        self.assertEqual(plan["maximum_planned_model_calls"], 180)
        self.assertEqual(plan["max_total_model_calls"], 180)
        self.assertEqual(plan["maximum_requested_output_tokens"], 180 * 512)
        self.assertEqual(len(plan["powershell_commands"]), 6)
        self.assertFalse(plan["live_inference_performed"])

    def test_request_ceiling_is_checked_before_any_run_is_planned(self):
        with self.assertRaisesRegex(ValueError, "exceeds"):
            build_matrix_plan(MODELS, repetitions=2, max_turns=6, max_total_model_calls=179)

    def test_at_least_two_unique_model_ids_are_required(self):
        for models in ([], ["qwen3:4b-instruct"], ["qwen3:4b-instruct"] * 2):
            with self.subTest(models=models):
                with self.assertRaises(ValueError):
                    build_matrix_plan(models)

    def test_mutable_latest_tags_and_whitespace_are_rejected(self):
        for models in (
            ["qwen3:latest", "llama3.2:3b"],
            ["qwen3:4b-instruct", " model:tag"],
        ):
            with self.subTest(models=models):
                with self.assertRaises(ValueError):
                    build_matrix_plan(models)

    def test_booleans_and_out_of_range_budgets_are_rejected(self):
        for kwargs in (
            {"repetitions": True},
            {"max_turns": 1},
            {"max_output_tokens": 2049},
            {"max_total_model_calls": 251},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    build_matrix_plan(MODELS, **kwargs)

    def test_powershell_commands_are_model_specific_and_repetition_counted(self):
        plan = build_matrix_plan(MODELS, repetitions=1, max_turns=4, max_total_model_calls=60)
        self.assertIn("-Model 'qwen3:4b-instruct'", plan["powershell_commands"][0])
        self.assertIn("-Model 'llama3.2:3b'", plan["powershell_commands"][1])
        self.assertIn("-MaxModelCalls 20", plan["powershell_commands"][0])


if __name__ == "__main__":
    unittest.main()
