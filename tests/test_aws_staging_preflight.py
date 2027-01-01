"""Credential-free tests for the AWS staging IAM collision preflight."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CHECKER = (
    ROOT
    / "infra"
    / "cloudtrail-anchor"
    / "scripts"
    / "check-inline-policy-name.py"
)
POLICY_NAME = "ghostcap-cloudtrail-shared-control-plane"


class StagingInlinePolicyCollisionTests(unittest.TestCase):
    def run_checker(self, response: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CHECKER), "--policy-name", POLICY_NAME],
            input=response,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_empty_inline_policy_list_passes(self):
        result = self.run_checker(json.dumps({"PolicyNames": []}))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS", result.stdout)

    def test_unrelated_inline_policies_pass(self):
        result = self.run_checker(
            json.dumps({"PolicyNames": ["ReadOnlyAudit", "PlatformGuardrail"]})
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reserved_policy_name_collision_fails(self):
        result = self.run_checker(
            json.dumps({"PolicyNames": ["ExistingPolicy", POLICY_NAME]})
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)

    def test_truncated_list_fails_closed(self):
        result = self.run_checker(
            json.dumps({"PolicyNames": ["ExistingPolicy"], "IsTruncated": True, "Marker": "next"})
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("incomplete", result.stderr)

    def test_missing_or_malformed_policy_names_fail_closed(self):
        for response in ("{}", json.dumps({"PolicyNames": None}), "not-json"):
            with self.subTest(response=response):
                result = self.run_checker(response)
                self.assertNotEqual(result.returncode, 0)

    def test_non_object_response_fails_closed(self):
        result = self.run_checker("[]")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("JSON object", result.stderr)

    def test_staging_preflight_checks_collision_before_terraform_plan(self):
        preflight = (
            ROOT
            / "infra"
            / "cloudtrail-anchor"
            / "scripts"
            / "staging-preflight.sh"
        ).read_text(encoding="utf-8")
        self.assertIn("aws iam list-role-policies", preflight)
        self.assertIn("check-inline-policy-name.py", preflight)
        self.assertLess(
            preflight.index("check-inline-policy-name.py"),
            preflight.index('terraform -chdir="$MODULE_DIR" plan'),
        )


if __name__ == "__main__":
    unittest.main()
