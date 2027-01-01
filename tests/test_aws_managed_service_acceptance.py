"""Offline safety and arithmetic tests for the opt-in AWS acceptance harness."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "infra" / "cloudtrail-anchor" / "scripts" / "accept-aws-managed-services.py"
SPEC = importlib.util.spec_from_file_location("ghostcap_aws_acceptance", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
ACCEPTANCE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ACCEPTANCE)


class AWSManagedServiceAcceptanceHarnessTests(unittest.TestCase):
    def test_rate_slots_require_spacing(self):
        self.assertTrue(ACCEPTANCE.rate_slots_are_serialized([1.0, 1.2, 1.4], minimum_gap_seconds=0.15))
        self.assertFalse(ACCEPTANCE.rate_slots_are_serialized([1.0, 1.1, 1.4], minimum_gap_seconds=0.15))
        self.assertFalse(ACCEPTANCE.rate_slots_are_serialized([1.0], minimum_gap_seconds=0.15))
        self.assertFalse(ACCEPTANCE.rate_slots_are_serialized([1.0, "bad"], minimum_gap_seconds=0.15))

    def test_harness_refuses_to_run_without_persistent_artifact_acknowledgement(self):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--expected-account-id", "123456789012",
                "--observer-role-arn", "arn:aws:iam::123456789012:role/ghostcap-staging-observer",
                "--region", "us-east-1",
                "--bucket", "ghostcap-staging-test-bucket",
                "--table", "ghostcap-staging-test-table",
                "--retention-days", "7",
                "--namespace", "offline-test",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("--acknowledge-persistent-test-artifacts", result.stderr)
        self.assertIn("cannot be deleted before retention expiry", result.stderr)


if __name__ == "__main__":
    unittest.main()
