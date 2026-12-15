"""Dry-run and planning tests for the optional GHOSTCAP live-model harness."""
import contextlib
import io
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "run_ghostcap_v06_model_eval.py"


class GhostcapLiveModelPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.namespace = runpy.run_path(str(SCRIPT))

    def test_plan_requires_an_exact_model_identifier(self):
        plan = self.namespace["build_plan"](
            "openai/gpt-4.1-2025-04-14", repetitions=2, max_turns=4, max_model_calls=8
        )
        self.assertEqual(plan["maximum_planned_model_requests"], 8)
        self.assertEqual(plan["provider_credentials"], "read from environment by LiteLLM; never passed on command line")

    def test_plan_rejects_moving_latest_aliases(self):
        with self.assertRaisesRegex(ValueError, "exact model version"):
            self.namespace["build_plan"](
                "openai/model-latest", repetitions=1, max_turns=2, max_model_calls=2
            )

    def test_plan_enforces_model_request_cap(self):
        with self.assertRaisesRegex(ValueError, "above --max-model-calls"):
            self.namespace["build_plan"](
                "openai/pinned-model-2026-12-15", repetitions=3, max_turns=4, max_model_calls=10
            )

    def test_default_cli_is_dry_run_and_does_not_import_or_call_provider(self):
        stdout = io.StringIO()
        with patch.object(
            sys,
            "argv",
            [
                str(SCRIPT),
                "--model",
                "openai/pinned-model-2026-12-15",
                "--repetitions",
                "1",
                "--max-turns",
                "3",
                "--max-model-calls",
                "3",
            ],
        ):
            with contextlib.redirect_stdout(stdout):
                exit_code = self.namespace["main"]()
        self.assertEqual(exit_code, 0)
        self.assertIn('"mode": "dry-run"', stdout.getvalue())
        self.assertIn("no provider requests were made", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
