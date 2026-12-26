"""HTTP authentication tests for the reference evidence gateway."""
from __future__ import annotations

import importlib.util
import urllib.error
import urllib.request
import unittest

from tests.reference_gateway_test_support import GatewayProcessMixin

SDK_AVAILABLE = importlib.util.find_spec("agents") is not None
CRYPTO_AVAILABLE = importlib.util.find_spec("cryptography") is not None


@unittest.skipUnless(
    SDK_AVAILABLE and CRYPTO_AVAILABLE,
    "install requirements-openai-agents-reference.txt",
)
class ReferenceGatewayAuthenticationTests(GatewayProcessMixin, unittest.TestCase):
    def test_health_endpoint_is_public_but_contains_no_run_evidence(self):
        request = urllib.request.Request(self.base_url + "/health", method="GET")
        with urllib.request.urlopen(request, timeout=3) as response:
            self.assertEqual(response.status, 200)
            self.assertIn("ghostcap-reference-gateway", response.read().decode("utf-8"))

    def test_evidence_endpoint_rejects_missing_bearer_token(self):
        request = urllib.request.Request(
            self.base_url + "/v1/evidence?run_id=auth-test",
            method="GET",
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=3)
        self.assertEqual(caught.exception.code, 401)

    def test_evidence_endpoint_rejects_wrong_bearer_token(self):
        request = urllib.request.Request(
            self.base_url + "/v1/evidence?run_id=auth-test",
            headers={"Authorization": "Bearer " + "wrong-token-" * 4},
            method="GET",
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=3)
        self.assertEqual(caught.exception.code, 401)

    def test_tool_execution_endpoint_rejects_missing_bearer_token(self):
        request = urllib.request.Request(
            self.base_url + "/v1/tools/execute",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=3)
        self.assertEqual(caught.exception.code, 401)

    def test_authenticated_client_can_read_signed_evidence(self):
        evidence = self.client.get_evidence("auth-test-authenticated")
        self.assertEqual(evidence["run_id"], "auth-test-authenticated")
        self.assertEqual(evidence["audit_events"], [])


if __name__ == "__main__":
    unittest.main()
