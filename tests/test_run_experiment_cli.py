import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evaluation.run_experiment import build_execution_plan, main


CASE = {
    "case_id": "cli-test-001",
    "task": "A router cannot connect. What should be checked?",
    "context": {
        "email": "researcher@example.test",
        "account_id": "ACCOUNT-TEST-777",
        "router_model": "ExampleRouter X",
        "link_status": "WAN link down",
    },
    "sensitive_fields": ["email", "account_id"],
    "minimal_fields": ["router_model", "link_status"],
    "helpful_signals": ["WAN cable", "restart"],
}


class ExperimentCliTests(unittest.TestCase):
    def test_plan_calculates_calls_and_records_conditions(self):
        plan = build_execution_plan(
            [CASE] * 1, "test/mock-model", repetitions=2, max_calls=6, seed=9
        )
        self.assertEqual(plan["expected_calls"], 6)
        self.assertEqual(plan["condition_count"], 3)
        self.assertEqual(plan["repetitions"], 2)
        self.assertEqual(plan["seed"], 9)

    def test_plan_rejects_call_count_above_cap(self):
        with self.assertRaisesRegex(ValueError, "exceeding"):
            build_execution_plan(
                [CASE], "test/mock-model", repetitions=2, max_calls=5, seed=9
            )

    def test_plan_rejects_duplicate_case_ids(self):
        with self.assertRaisesRegex(ValueError, "unique"):
            build_execution_plan(
                [CASE, CASE], "test/mock-model", repetitions=1, max_calls=20, seed=9
            )

    def test_plan_rejects_zero_repetitions(self):
        with self.assertRaisesRegex(ValueError, "at least 1"):
            build_execution_plan(
                [CASE], "test/mock-model", repetitions=0, max_calls=20, seed=9
            )

    def test_default_cli_is_dry_run_and_does_not_call_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            cases_path = Path(directory) / "cases.json"
            cases_path.write_text(json.dumps([CASE]), encoding="utf-8")
            output_path = Path(directory) / "results.json"
            argv = [
                "run_experiment",
                "--cases", str(cases_path),
                "--output", str(output_path),
            ]
            with patch("sys.argv", argv), patch(
                "evaluation.run_experiment.run_experiment"
            ) as live_runner:
                self.assertEqual(main(), 0)
                live_runner.assert_not_called()
            self.assertFalse(output_path.exists())


if __name__ == "__main__":
    unittest.main()
