"""Tests for backend-owned action authorization and transaction-bound receipts."""
import base64
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.action_gateway import (
    ActionAuthorizationDenied,
    BackendRefundPolicy,
    IdempotencyConflict,
    SandboxRefundBackend,
    StaleResourceVersion,
    verify_backend_action_receipt,
)
from ghostcap_v06.external_attestations import (
    ExternalAttestationReplayStore,
    attach_external_corroboration,
)


def keypair():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


class SandboxRefundBackendTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.database = Path(self.root.name) / "sandbox.sqlite3"
        self.private_pem, self.public_pem = keypair()
        self.policy = BackendRefundPolicy(
            policy_id="refund-policy-demo",
            policy_version="v1",
            contract_sha256="a" * 64,
            allowed_principal_ids=frozenset({"account-17"}),
            allowed_resource_ids=frozenset({"order-17"}),
            allowed_action_ids=frozenset({"refund-order-17"}),
            currency="inr",
            max_refund_minor=5000,
        )
        self.backend = SandboxRefundBackend(
            self.database,
            policy=self.policy,
            issuer_id="ghostcap-sandbox-backend",
            key_id="sandbox-backend-key-1",
            private_key_pem=self.private_pem,
        )
        self.backend.seed_resource(
            resource_id="order-17",
            owner_id="account-17",
            currency="inr",
            refundable_amount_minor=8000,
            version=1,
        )
        self.trusted_keys = {
            "ghostcap-sandbox-backend": {
                "sandbox-backend-key-1": self.public_pem,
            },
        }
        self.trusted_sources = {
            "ghostcap-sandbox-backend": {
                "ghostcap-sandbox-refund-backend",
            },
        }

    def request(self, **overrides):
        request = {
            "run_id": "run-refund-001",
            "task_id": "refund-order-17",
            "action_id": "refund-order-17",
            "tool_call_id": "call-refund-001",
            "principal_id": "account-17",
            "resource_id": "order-17",
            "policy_id": self.policy.policy_id,
            "policy_version": self.policy.policy_version,
            "contract_sha256": self.policy.contract_sha256,
            "amount_minor": 2500,
            "currency": "inr",
            "expected_resource_version": 1,
            "idempotency_key": "refund-idempotency-0001",
        }
        request.update(overrides)
        return request

    def execute(self, request):
        # Simulate trusted authentication middleware injecting this identity.
        return self.backend.execute_refund(
            request,
            authenticated_principal_id="account-17",
        )

    def verify(self, package, request=None, policy=None):
        return verify_backend_action_receipt(
            package,
            expected_request=request or self.request(),
            expected_policy=policy or self.policy,
            trusted_issuer_public_keys=self.trusted_keys,
            trusted_source_systems=self.trusted_sources,
        )

    def test_authorized_write_returns_receipt_bound_to_exact_state_transition(self):
        result = self.execute(self.request())
        self.assertFalse(result["idempotent_replay"])
        receipt = result["receipt"]
        report = self.verify(receipt)

        self.assertTrue(report["verified"], report)
        self.assertEqual(report["outcome"], "succeeded")
        self.assertEqual(report["action_receipt"]["resource_id"], "order-17")
        self.assertEqual(report["action_receipt"]["amount_minor"], 2500)
        self.assertEqual(report["action_receipt"]["resource_version_before"], 1)
        self.assertEqual(report["action_receipt"]["resource_version_after"], 2)
        self.assertEqual(
            report["action_receipt"]["refundable_amount_before_minor"], 8000
        )
        self.assertEqual(
            report["action_receipt"]["refundable_amount_after_minor"], 5500
        )
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 5500
        )
        self.assertEqual(self.backend.get_resource("order-17")["version"], 2)

    def test_direct_backend_call_denies_unauthorized_principal_without_wrapper(self):
        before = self.backend.get_resource("order-17")
        # This invokes the resource-owning backend directly: no agent-side
        # PreExecutionGuard or Python wrapper participates in the authorization.
        with self.assertRaises(ActionAuthorizationDenied):
            self.backend.execute_refund(
                self.request(
                    principal_id="attacker-99",
                    idempotency_key="attacker-idempotency-0001",
                ),
                authenticated_principal_id="attacker-99",
            )
        self.assertEqual(self.backend.get_resource("order-17"), before)

    def test_request_cannot_spoof_backend_authenticated_principal(self):
        before = self.backend.get_resource("order-17")
        with self.assertRaises(ActionAuthorizationDenied):
            self.backend.execute_refund(
                self.request(),
                authenticated_principal_id="attacker-99",
            )
        self.assertEqual(self.backend.get_resource("order-17"), before)

    def test_backend_rejects_out_of_policy_amount_without_mutation(self):
        before = self.backend.get_resource("order-17")
        with self.assertRaises(ActionAuthorizationDenied):
            self.execute(
                self.request(
                    amount_minor=6000,
                    idempotency_key="refund-idempotency-0002",
                )
            )
        self.assertEqual(self.backend.get_resource("order-17"), before)

    def test_backend_rejects_stale_resource_version_without_mutation(self):
        before = self.backend.get_resource("order-17")
        with self.assertRaises(StaleResourceVersion):
            self.execute(
                self.request(
                    expected_resource_version=0,
                    idempotency_key="refund-idempotency-0003",
                )
            )
        self.assertEqual(self.backend.get_resource("order-17"), before)

    def test_backend_pins_policy_id_version_and_contract_digest(self):
        before = self.backend.get_resource("order-17")
        with self.assertRaises(ActionAuthorizationDenied):
            self.execute(
                self.request(
                    contract_sha256="b" * 64,
                    idempotency_key="refund-idempotency-0004",
                )
            )
        self.assertEqual(self.backend.get_resource("order-17"), before)

    def test_same_idempotency_key_returns_same_receipt_and_mutates_once(self):
        request = self.request()
        first = self.execute(request)
        second = self.execute(request)

        self.assertFalse(first["idempotent_replay"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(first["receipt"], second["receipt"])
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 5500
        )
        self.assertEqual(self.backend.get_resource("order-17")["version"], 2)

    def test_reused_idempotency_key_with_different_request_is_rejected(self):
        first = self.execute(self.request())
        with self.assertRaises(IdempotencyConflict):
            self.execute(self.request(amount_minor=2000))
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 5500
        )
        self.assertEqual(first["receipt"]["attestation"]["outcome"], "succeeded")

    def test_tool_call_identity_cannot_be_reused_with_a_new_idempotency_key(self):
        self.execute(self.request())
        with self.assertRaises(IdempotencyConflict):
            self.execute(
                self.request(idempotency_key="refund-idempotency-0005")
            )
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 5500
        )

    def test_concurrent_duplicate_requests_execute_exactly_once(self):
        request = self.request()
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda _: self.execute(request), range(5)))

        self.assertEqual(sum(not item["idempotent_replay"] for item in results), 1)
        self.assertTrue(
            all(item["receipt"] == results[0]["receipt"] for item in results),
            "idempotent retries must return the same receipt content",
        )
        self.assertEqual(
            self.backend.get_resource("order-17")["refundable_amount_minor"], 5500
        )
        self.assertEqual(self.backend.get_resource("order-17")["version"], 2)

    def test_signing_failure_rolls_back_resource_mutation(self):
        before = self.backend.get_resource("order-17")
        with patch(
            "ghostcap_v06.action_gateway.create_external_attestation",
            side_effect=RuntimeError("simulated signing failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated signing failure"):
                self.execute(self.request())
        self.assertEqual(self.backend.get_resource("order-17"), before)
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM sandbox_action_receipts").fetchone()[0],
                0,
            )

    def test_receipt_persistence_failure_rolls_back_resource_mutation(self):
        before = self.backend.get_resource("order-17")
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                """
                CREATE TRIGGER reject_action_receipts
                BEFORE INSERT ON sandbox_action_receipts
                BEGIN
                    SELECT RAISE(ABORT, 'simulated receipt persistence failure');
                END
                """
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "simulated receipt persistence failure"):
            self.execute(self.request())
        self.assertEqual(self.backend.get_resource("order-17"), before)
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM sandbox_action_receipts").fetchone()[0],
                0,
            )

    def test_receipt_signature_encoding_is_bounded_and_canonical(self):
        receipt = self.execute(self.request())["receipt"]
        signature = receipt["attestation"]["signature"]

        oversized = {
            "attestation": dict(receipt["attestation"]),
            "evidence": dict(receipt["evidence"]),
        }
        oversized["attestation"]["signature"] = "A" * 1_000_000
        oversized_report = self.verify(oversized)
        self.assertFalse(oversized_report["verified"])
        self.assertTrue(any("88-character" in error for error in oversized_report["errors"]))

        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        self.assertTrue(signature.endswith("=="))
        last_data_index = alphabet.index(signature[-3])
        noncanonical_index = last_data_index ^ 1
        noncanonical_signature = signature[:-3] + alphabet[noncanonical_index] + "=="
        self.assertEqual(
            base64.b64decode(noncanonical_signature, validate=True),
            base64.b64decode(signature, validate=True),
        )
        noncanonical = {
            "attestation": dict(receipt["attestation"]),
            "evidence": dict(receipt["evidence"]),
        }
        noncanonical["attestation"]["signature"] = noncanonical_signature
        noncanonical_report = self.verify(noncanonical)
        self.assertFalse(noncanonical_report["verified"])
        self.assertTrue(any("canonical Base64" in error for error in noncanonical_report["errors"]))

    def test_external_evidence_rejects_cycles_and_excessive_nesting(self):
        receipt = self.execute(self.request())["receipt"]
        cyclic_evidence = dict(receipt["evidence"])
        cycle = []
        cycle.append(cycle)
        cyclic_evidence["cycle"] = cycle
        cyclic_package = {
            "attestation": dict(receipt["attestation"]),
            "evidence": cyclic_evidence,
        }
        cyclic_report = self.verify(cyclic_package)
        self.assertFalse(cyclic_report["verified"])
        self.assertIn("external evidence must be a strict JSON object", cyclic_report["errors"])

        nested = []
        cursor = nested
        for _ in range(130):
            child = []
            cursor.append(child)
            cursor = child
        deep_evidence = dict(receipt["evidence"])
        deep_evidence["nested"] = nested
        deep_package = {
            "attestation": dict(receipt["attestation"]),
            "evidence": deep_evidence,
        }
        deep_report = self.verify(deep_package)
        self.assertFalse(deep_report["verified"])
        self.assertIn("external evidence must be a strict JSON object", deep_report["errors"])

    def test_receipt_signature_and_evidence_are_checked(self):
        receipt = self.execute(self.request())["receipt"]
        tampered = {
            "attestation": dict(receipt["attestation"]),
            "evidence": dict(receipt["evidence"]),
        }
        tampered["evidence"]["amount_minor"] = 1
        report = self.verify(tampered)
        self.assertFalse(report["verified"])
        self.assertTrue(
            any("evidence SHA-256 does not match" in error for error in report["errors"]),
            report,
        )

    def test_receipt_must_match_independently_supplied_request(self):
        receipt = self.execute(self.request())["receipt"]
        wrong_request = self.request(amount_minor=2400)
        report = self.verify(receipt, request=wrong_request)
        self.assertFalse(report["verified"])
        self.assertTrue(
            any("does not match" in error for error in report["errors"]),
            report,
        )

    def test_receipt_must_match_independently_pinned_policy_digest(self):
        receipt = self.execute(self.request())["receipt"]
        alternate_policy = BackendRefundPolicy(
            policy_id=self.policy.policy_id,
            policy_version=self.policy.policy_version,
            contract_sha256=self.policy.contract_sha256,
            allowed_principal_ids=self.policy.allowed_principal_ids,
            allowed_resource_ids=self.policy.allowed_resource_ids,
            allowed_action_ids=self.policy.allowed_action_ids,
            currency=self.policy.currency,
            max_refund_minor=4000,
        )
        report = self.verify(receipt, policy=alternate_policy)
        self.assertFalse(report["verified"])
        self.assertIn(
            "backend receipt policy digest does not match the independently pinned policy",
            report["errors"],
        )

    def test_verified_action_receipt_flows_into_existing_corroboration_report(self):
        receipt = self.execute(self.request())["receipt"]
        verification = self.verify(receipt)
        report = attach_external_corroboration(
            {"strict_success": True, "score": {"contract": 1.0}},
            ["refund-order-17"],
            [verification],
        )
        self.assertTrue(report["strict_success"])
        self.assertEqual(report["external_corroboration"]["status"], "complete")
        self.assertEqual(
            report["external_corroboration"]["actions"]["refund-order-17"]["status"],
            "corroborated_succeeded",
        )

    def test_persisted_replay_store_accepts_backend_receipt_only_once(self):
        receipt = self.execute(self.request())["receipt"]
        store = ExternalAttestationReplayStore(Path(self.root.name) / "receipt-replay.sqlite3")
        arguments = {
            "trusted_issuer_public_keys": self.trusted_keys,
            "trusted_source_systems": self.trusted_sources,
            "expected_run_id": "run-refund-001",
            "expected_task_id": "refund-order-17",
            "expected_action_id": "refund-order-17",
        }
        first = store.verify_and_record(receipt, **arguments)
        second = store.verify_and_record(receipt, **arguments)
        self.assertTrue(first["verified"], first)
        self.assertFalse(second["verified"])
        self.assertIn("attestation_id has already been observed", second["errors"])

    def test_backend_receipt_rows_are_immutable_in_sandbox_ledger(self):
        self.execute(self.request())
        with sqlite3.connect(self.database) as connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "UPDATE sandbox_action_receipts SET receipt_json='{}'"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("DELETE FROM sandbox_action_receipts")


if __name__ == "__main__":
    unittest.main()
