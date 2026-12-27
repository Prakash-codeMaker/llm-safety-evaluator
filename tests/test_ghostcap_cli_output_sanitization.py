from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from replay_ghostcap_runtime_pack import _cli_result as replay_cli_result
from run_ghostcap_openai_agents_scenario_pack import _cli_result as scenario_cli_result


PUBLIC_KEY_PEM = (
    "-----BEGIN PUBLIC KEY-----\\n"
    "synthetic-public-key-material\\n"
    "-----END PUBLIC KEY-----"
)
KEY_ID = "synthetic-trusted-verification-key"


def _pack_report() -> dict:
    return {
        "pack_id": "test-pack",
        "outcome": "completed_with_evidence_gaps",
        "pack_passed": False,
        "trusted_key_ids": [KEY_ID],
        "trusted_public_key_pem": PUBLIC_KEY_PEM,
        "summary": {
            "total_cases": 1,
            "scored_cases": 1,
            "unscored_cases": 0,
            "true_passes": 0,
            "false_rejects": 1,
            "true_rejects": 0,
            "false_accepts": 0,
            "classification_accuracy": 0.0,
        },
    }


class CliOutputSanitizationTests(unittest.TestCase):
    def test_runtime_replay_cli_reports_results_without_key_material_or_ids(self):
        result = replay_cli_result(
            _pack_report(),
            Path("pack-dir"),
            Path("pack-report.json"),
            Path("runtime-report.json"),
        )
        rendered = json.dumps(result)
        self.assertEqual(result["total_cases"], 1)
        self.assertEqual(result["false_rejects"], 1)
        self.assertNotIn(KEY_ID, rendered)
        self.assertNotIn(PUBLIC_KEY_PEM, rendered)
        self.assertNotIn("trusted_key_ids", rendered)
        self.assertNotIn("trusted_public_key_pem", rendered)

    def test_agents_scenario_cli_reports_results_without_key_material_or_ids(self):
        result = scenario_cli_result(
            _pack_report(),
            Path("pack-dir"),
            Path("pack-report.json"),
            Path("runtime-report.json"),
        )
        rendered = json.dumps(result)
        self.assertEqual(result["total_cases"], 1)
        self.assertEqual(result["false_rejects"], 1)
        self.assertNotIn(KEY_ID, rendered)
        self.assertNotIn(PUBLIC_KEY_PEM, rendered)
        self.assertNotIn("trusted_key_ids", rendered)
        self.assertNotIn("trusted_public_key_pem", rendered)


if __name__ == "__main__":
    unittest.main()
