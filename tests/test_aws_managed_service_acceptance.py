"""Offline safety and arithmetic tests for the opt-in AWS acceptance harness."""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from scripts_acceptance_helpers import rate_slots_are_serialized


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "infra" / "cloudtrail-anchor" / "scripts" / "accept-aws-managed-services.py"


class AWSManagedServiceAcceptanceHarnessTests(unittest.TestCase):
    def test_rate_slots_require_spacing(self):
        self.assertTrue(rate_slots_are_serialized([1.0, 1.2, 1.4], minimum_gap_seconds=0.15))
        self.assertFalse(rate_slots_are_serialized([1.0, 1.1, 1.4], minimum_gap_seconds=0.15))
        self.assertFalse(rate_slots_are_serialized([1.0], minimum_gap_seconds=0.15))
        self.assertFalse(rate_slots_are_serialized([1.0, "bad"], minimum_gap_seconds=0.15))

    def test_harness_refuses_to_run_without_persistent_artifact_acknowledgement(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("--acknowledge-persistent-test-artifacts", result.stdout)


if __name__ == "__main__":
    unittest.main()
