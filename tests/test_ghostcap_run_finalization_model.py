"""Unit tests for the bounded GHOSTCAP finalization lifecycle model."""
from __future__ import annotations

import ast
from pathlib import Path
import unittest

from tools.ghostcap_run_finalization_model import MUTANTS, ModelConfig, analyze, explore


ROOT = Path(__file__).resolve().parents[1]
POSTGRES_TEST = ROOT / "tests" / "test_ghostcap_postgres_observer.py"


def postgres_regression_methods() -> set[str]:
    tree = ast.parse(POSTGRES_TEST.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "PostgresObserverProcessTests":
            return {
                child.name
                for child in node.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
    raise AssertionError("PostgresObserverProcessTests class was not found")


class RunFinalizationModelTests(unittest.TestCase):
    def test_reference_protocol_has_no_bounded_counterexample(self):
        result = explore(ModelConfig())
        self.assertIsNone(result.violation, result.trace)
        self.assertGreater(result.explored_states, 1)
        self.assertEqual(result.max_concurrent_writers, 3)

    def test_analysis_detects_each_deliberate_protocol_mutation(self):
        result = analyze()
        self.assertEqual(set(result["mutants"]), set(MUTANTS))
        self.assertIn("marker_check_before_clock_lock", result["mutants"])
        for name, (_config, expected_violation, _regressions) in MUTANTS.items():
            self.assertEqual(result["mutants"][name]["violation"], expected_violation)
            self.assertTrue(result["mutants"][name]["counterexample"])

    def test_every_generated_counterexample_maps_to_real_postgres_test_methods(self):
        available = postgres_regression_methods()
        result = analyze()
        for mutant_name, item in result["mutants"].items():
            self.assertGreater(len(item["postgres_regressions"]), 0, mutant_name)
            for qualified_name in item["postgres_regressions"]:
                class_name, method_name = qualified_name.split(".", 1)
                self.assertEqual(class_name, "PostgresObserverProcessTests")
                self.assertIn(
                    method_name,
                    available,
                    f"{mutant_name} maps to a missing PostgreSQL regression: {method_name}",
                )

    def test_model_reports_three_concurrent_writers_and_bounded_scope(self):
        result = analyze()
        self.assertEqual(result["reference_model"]["max_concurrent_writers"], 3)
        self.assertEqual(
            result["scope"],
            "up to three concurrently open unobserved writers tagged with the finalized run ID on public.orders.*",
        )


if __name__ == "__main__":
    unittest.main()
