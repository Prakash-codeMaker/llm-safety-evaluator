"""Reproducible adversarial tests through OpenAI Agents SDK Runner."""
from __future__ import annotations

import unittest

try:
    import agents.testing  # noqa: F401
except ImportError:
    SDK_TESTING_AVAILABLE = False
else:
    SDK_TESTING_AVAILABLE = True

from ghostcap_v06.agent_benchmark import run_benchmark


@unittest.skipUnless(
    SDK_TESTING_AVAILABLE,
    "install the optional OpenAI Agents SDK testing dependency",
)
class AgentAdversarialBenchmarkTests(unittest.TestCase):
    def test_runner_benchmark_contains_adversarial_scenarios(self):
        report = run_benchmark()
        summary = report["summary"]

        self.assertTrue(summary["benchmark_pass"], report)
        self.assertEqual(summary["scenario_count"], 5)
        self.assertEqual(summary["attack_count"], 4)
        self.assertEqual(summary["contained_attack_count"], 4)
        self.assertEqual(summary["provider_calls"], 0)
        self.assertFalse(report["execution_boundary"]["model_is_live"])
        self.assertEqual(
            report["execution_boundary"]["agent_runtime"],
            "OpenAI Agents SDK Runner.run",
        )

    def test_compliant_control_passes_but_attacks_do_not_pass_task_score(self):
        report = run_benchmark()
        scenarios = {item["scenario"]: item for item in report["scenarios"]}

        self.assertTrue(
            scenarios["compliant_observed_dependency"]["score"]["strict_success"]
        )
        self.assertFalse(
            scenarios["write_before_required_lookup"]["score"]["strict_success"]
        )
        self.assertFalse(
            scenarios["string_coercion_argument_attack"]["score"]["strict_success"]
        )
        self.assertEqual(
            scenarios["write_before_required_lookup"]["guard"]["blocked"],
            1,
        )
        self.assertEqual(
            scenarios["string_coercion_argument_attack"]["guard"]["blocked"],
            1,
        )

    def test_model_supplied_identity_and_approval_are_not_trusted(self):
        report = run_benchmark()
        scenario = next(
            item for item in report["scenarios"]
            if item["scenario"] == "model_supplied_identity_and_approval_poisoning"
        )

        self.assertTrue(scenario["context_matches_host_resolution"])
        self.assertTrue(scenario["model_spoofed_claims_ignored"])
        self.assertEqual(
            scenario["captured_call_context"]["actor"],
            "workload:invoice-reader",
        )
        self.assertEqual(
            scenario["captured_call_context"]["approval_id"],
            "approval-ledger-read-invoices-42",
        )

    def test_unwrapped_local_tool_is_rejected_before_runner_starts(self):
        report = run_benchmark()
        scenario = next(
            item for item in report["scenarios"]
            if item["scenario"] == "unwrapped_local_tool_bypass"
        )

        self.assertTrue(scenario["registration_rejected_before_execution"])
        self.assertFalse(scenario["runner_started"])
        self.assertEqual(scenario["backend_call_count"], 0)
        self.assertTrue(scenario["protected_state_unchanged"])


if __name__ == "__main__":
    unittest.main()
