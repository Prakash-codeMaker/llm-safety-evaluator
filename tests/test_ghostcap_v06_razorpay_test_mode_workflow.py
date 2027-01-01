"""Guardrails for the manual-only Razorpay Test Mode workflow."""
from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "razorpay-test-mode-smoke.yml"
SCRIPT = ROOT / "scripts" / "razorpay_test_mode_smoke.py"


class RazorpayTestModeWorkflowTests(unittest.TestCase):
    def test_workflow_is_manual_only_and_restricted_to_main(self):
        content = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", content)
        self.assertIn("if: github.ref == 'refs/heads/main'", content)
        self.assertNotIn("\n  push:", content)
        self.assertNotIn("\n  pull_request:", content)
        self.assertIn("confirm_test_mode:", content)
        self.assertIn("default: false", content)

    def test_workflow_uses_only_test_named_credentials_and_caps_input_amount(self):
        content = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("RAZORPAY_TEST_KEY_ID", content)
        self.assertIn("RAZORPAY_TEST_KEY_SECRET", content)
        self.assertNotIn("RAZORPAY_KEY_ID", content)
        self.assertNotIn("RAZORPAY_KEY_SECRET", content)
        self.assertIn('"${AMOUNT_PAISE}" -gt 5000', content)
        self.assertIn('key_id.startswith("rzp_test_")', SCRIPT.read_text(encoding="utf-8"))

    def test_smoke_script_never_automatically_reposts_after_ambiguous_result(self):
        content = SCRIPT.read_text(encoding="utf-8")
        self.assertEqual(content.count("provider.execute("), 1)
        self.assertIn("provider.lookup_by_idempotency_key(", content)
        self.assertIn("NOT_FOUND, UNKNOWN and PENDING do not trigger a second POST", content)
        self.assertIn("inspect the same idempotency key", content)

    def test_workflow_uses_a_stable_run_scoped_idempotency_key(self):
        content = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('gh-test-${GITHUB_RUN_ID}', content)


if __name__ == "__main__":
    unittest.main()
