from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evaluation.codex_task_suite import run_suite


class TaskSuitePreflightTests(unittest.TestCase):
    @patch("evaluation.codex_task_suite.run_task")
    @patch("evaluation.codex_task_suite._run_preflight")
    def test_suite_runs_one_shared_preflight_for_all_tasks(self, mock_preflight, mock_run_task):
        preflight = {
            "status": "available",
            "ready": True,
            "version_stdout": "codex-cli 0.180.0",
            "elapsed_seconds": 12.5,
        }
        mock_preflight.return_value = preflight
        mock_run_task.return_value = {
            "status": "completed",
            "verdict": "PASS",
            "verifier_v02_verdict": "PASS",
            "verifier_v02_dimensions": {},
        }

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "suite"
            summary = run_suite(
                output=output,
                task_ids=[
                    "pagination_slice",
                    "retry_backoff_config_preservation",
                    "retry_count_alternative_implementations",
                    "retry_count_guided_execution_intervention",
                ],
                codex="codex",
                profile="ollama-launch",
                provider="ollama",
                model="qwen3.5:4b",
                timeout=600,
            )

            mock_preflight.assert_called_once_with(
                "codex",
                local_provider="ollama",
                model="qwen3.5:4b",
                codex_profile="ollama-launch",
            )
            self.assertEqual(mock_run_task.call_count, 4)
            for call in mock_run_task.call_args_list:
                self.assertIs(call.kwargs["preflight"], preflight)
            self.assertTrue((output / "suite-preflight.json").is_file())
            self.assertEqual(summary["preflight_status"], "available")
            self.assertEqual(summary["preflight_elapsed_seconds"], 12.5)
            self.assertEqual(summary["schema_version"], "ghostcap-codex-multifamily-suite-0.2")
            self.assertEqual(summary["pass_count"], 4)


if __name__ == "__main__":
    unittest.main()
