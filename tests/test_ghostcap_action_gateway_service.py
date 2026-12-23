"""HTTP API tests for the authenticated GHOSTCAP sandbox action service."""
import json
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from ghostcap_v06.action_gateway import BackendRefundPolicy, SandboxRefundBackend
from ghostcap_v06.action_gateway_service import create_app
from ghostcap_v06.action_gateway import (
    verify_backend_action_denial_receipt,
    verify_backend_action_receipt,
)


class ActionGatewayHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

        private = Ed25519PrivateKey.generate()
        self.private_pem = private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        self.public_pem = private.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )

        self.policy = BackendRefundPolicy(
            policy_id="refund-policy-http",
            policy_version="v1",
            contract_sha256="c" * 64,
            allowed_principal_ids=frozenset({"account-17"}),
            allowed_resource_ids=frozenset({"order-17"}),
            allowed_action_ids=frozenset({"refund-order-17"}),
            currency="inr",
            max_refund_minor=5000,
        )
        self.backend = SandboxRefundBackend(
            self.root / "actions.sqlite3",
            policy=self.policy,
            issuer_id="ghostcap-http-backend",
            key_id="http-backend-key-1",
            private_key_pem=self.private_pem,
        )
        self.backend.seed_resource(
            resource_id="order-17",
            owner_id="account-17",
            currency="inr",
            refundable_amount_minor=8000,
            version=4,
        )

        self.agent_token = "agent-account-17-token-" + ("a" * 40)
        self.attacker_token = "attacker-account-token-" + ("b" * 40)
        self.client = TestClient(
            create_app(
                self.backend,
                principal_tokens={
                    self.agent_token: "account-17",
                    self.attacker_token: "attacker-99",
                },
            )
        )
        self.headers = {"Authorization": "Bearer " + self.agent_token}
        self.idempotency_key = "http-refund-idempotency-0001"

    def body(self, **overrides):
        request = {
            "run_id": "run-http-001",
            "task_id": "refund-order-17",
            "action_id": "refund-order-17",
            "tool_call_id": "call-http-001",
            "policy_id": self.policy.policy_id,
            "policy_version": self.policy.policy_version,
            "contract_sha256": self.policy.contract_sha256,
            "amount_minor": 2500,
            "currency": "inr",
            "expected_resource_version": 4,
        }
        request.update(overrides)
        return request

    def post_refund(self, *, headers=None, body=None):
        merged = dict(self.headers)
        merged["Idempotency-Key"] = self.idempotency_key
        if headers:
            merged.update(headers)
        return self.client.post(
            "/v1/resources/order-17/refunds",
            headers=merged,
            json=self.body() if body is None else body,
        )

    def test_health_is_available_without_authentication(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"status": "ok", "service": "ghostcap-action"})

    def test_missing_or_invalid_bearer_credential_is_rejected(self):
        missing = self.post_refund(headers={"Authorization": ""})
        self.assertEqual(missing.status_code, 401, missing.text)

        invalid = self.post_refund(
            headers={"Authorization": "Bearer " + ("z" * 48)}
        )
        self.assertEqual(invalid.status_code, 401, invalid.text)
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 8000
        )

    def test_resource_observation_requires_owner_identity(self):
        own = self.client.get("/v1/resources/order-17", headers=self.headers)
        self.assertEqual(own.status_code, 200, own.text)
        self.assertEqual(
            own.json(),
            {
                "resource_id": "order-17",
                "currency": "inr",
                "refundable_amount_minor": 8000,
                "version": 4,
            },
        )
        other = self.client.get(
            "/v1/resources/order-17",
            headers={"Authorization": "Bearer " + self.attacker_token},
        )
        self.assertEqual(other.status_code, 404, other.text)

    def test_authorized_http_action_gets_signed_receipt_and_updates_resource(self):
        response = self.post_refund()
        self.assertEqual(response.status_code, 201, response.text)
        result = response.json()
        self.assertFalse(result["idempotent_replay"])
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 5500
        )
        self.assertEqual(self.backend.get_resource("order-17")["version"], 5)

        request = self.body()
        request["principal_id"] = "account-17"
        request["resource_id"] = "order-17"
        request["idempotency_key"] = self.idempotency_key
        verification = verify_backend_action_receipt(
            result["receipt"],
            expected_request=request,
            expected_policy=self.policy,
            trusted_issuer_public_keys={
                "ghostcap-http-backend": {
                    "http-backend-key-1": self.public_pem,
                },
            },
            trusted_source_systems={
                "ghostcap-http-backend": {
                    "ghostcap-sandbox-refund-backend",
                },
            },
        )
        self.assertTrue(verification["verified"], verification)

    def test_request_body_cannot_choose_principal_or_idempotency_key(self):
        body_with_principal = self.body(principal_id="account-17")
        rejected = self.post_refund(body=body_with_principal)
        self.assertEqual(rejected.status_code, 422, rejected.text)

        body_with_key = self.body(idempotency_key=self.idempotency_key)
        rejected = self.post_refund(body=body_with_key)
        self.assertEqual(rejected.status_code, 422, rejected.text)

        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 8000
        )

    def test_authentication_identity_is_bound_to_backend_policy(self):
        response = self.post_refund(
            headers={"Authorization": "Bearer " + self.attacker_token}
        )
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 8000
        )

    def test_idempotency_header_is_mandatory(self):
        response = self.client.post(
            "/v1/resources/order-17/refunds",
            headers=self.headers,
            json=self.body(),
        )
        self.assertEqual(response.status_code, 422, response.text)

    def test_exact_retry_returns_original_receipt_without_second_mutation(self):
        first = self.post_refund()
        second = self.post_refund()
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(first.json()["receipt"], second.json()["receipt"])
        self.assertTrue(second.json()["idempotent_replay"])
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 5500
        )
        self.assertEqual(self.backend.get_resource("order-17")["version"], 5)

    def test_conflicting_request_with_same_idempotency_key_is_rejected(self):
        self.assertEqual(self.post_refund().status_code, 201)
        conflict = self.post_refund(body=self.body(amount_minor=2000))
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 5500
        )

    def test_stale_resource_version_is_conflict_and_does_not_mutate(self):
        response = self.post_refund(body=self.body(expected_resource_version=3))
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 8000
        )

    def test_out_of_policy_amount_returns_signed_denial_receipt_without_mutation(self):
        request_body = self.body(amount_minor=6000)
        response = self.post_refund(body=request_body)
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 8000
        )

        request = dict(request_body)
        request["principal_id"] = "account-17"
        request["resource_id"] = "order-17"
        request["idempotency_key"] = self.idempotency_key
        denial = response.json().get("denial_receipt")
        self.assertIsInstance(denial, dict, response.text)
        verification = verify_backend_action_denial_receipt(
            denial,
            expected_request=request,
            expected_authenticated_principal_id="account-17",
            expected_policy=self.policy,
            trusted_issuer_public_keys={
                "ghostcap-http-backend": {
                    "http-backend-key-1": self.public_pem,
                },
            },
            trusted_source_systems={
                "ghostcap-http-backend": {
                    "ghostcap-sandbox-refund-backend",
                },
            },
        )
        self.assertTrue(verification["verified"], verification)
        self.assertEqual(verification["execution_outcome"], "rejected")
        self.assertEqual(
            verification["action_denial_receipt"]["reason_code"],
            "amount_or_currency_policy",
        )

    def test_receipt_can_be_retrieved_only_by_its_authenticated_principal(self):
        response = self.post_refund()
        self.assertEqual(response.status_code, 201, response.text)
        transaction_id = response.json()["receipt"]["evidence"]["transaction_id"]

        own = self.client.get(
            f"/v1/actions/{transaction_id}/receipt",
            headers=self.headers,
        )
        self.assertEqual(own.status_code, 200, own.text)
        self.assertEqual(own.json(), response.json()["receipt"])

        other = self.client.get(
            f"/v1/actions/{transaction_id}/receipt",
            headers={"Authorization": "Bearer " + self.attacker_token},
        )
        self.assertEqual(other.status_code, 404, other.text)

    def test_unknown_receipt_does_not_leak_backend_details(self):
        response = self.client.get(
            "/v1/actions/txn_0123456789abcdef/receipt",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 404, response.text)

    def test_http_boundary_rejects_duplicate_json_keys_before_fastapi_decoding(self):
        raw = (
            b'{"run_id":"run-http-001","run_id":"attacker-run",'
            b'"task_id":"refund-order-17","action_id":"refund-order-17",'
            b'"tool_call_id":"call-http-001","policy_id":"refund-policy-http",'
            b'"policy_version":"v1","contract_sha256":"' + (b"c" * 64) +
            b'","amount_minor":2500,"currency":"inr","expected_resource_version":4}'
        )
        response = self.client.post(
            "/v1/resources/order-17/refunds",
            headers={
                **self.headers,
                "Idempotency-Key": self.idempotency_key,
                "Content-Type": "application/json",
            },
            content=raw,
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 8000
        )

    def test_http_boundary_rejects_oversized_action_body(self):
        response = self.client.post(
            "/v1/resources/order-17/refunds",
            headers={
                **self.headers,
                "Idempotency-Key": self.idempotency_key,
                "Content-Type": "application/json",
            },
            content=b" " * (64 * 1024 + 1),
        )
        self.assertEqual(response.status_code, 413, response.text)

    def test_app_rejects_weak_or_empty_credential_configuration(self):
        with self.assertRaisesRegex(ValueError, "32-4096"):
            create_app(self.backend, principal_tokens={"short": "account-17"})
        with self.assertRaisesRegex(ValueError, "non-empty"):
            create_app(self.backend, principal_tokens={})
        with self.assertRaisesRegex(ValueError, "32-4096"):
            create_app(self.backend, principal_tokens={"é" * 40: "account-17"})


if __name__ == "__main__":
    unittest.main()
