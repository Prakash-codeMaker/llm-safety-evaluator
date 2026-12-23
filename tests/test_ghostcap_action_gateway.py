"""Tests for backend-owned action authorization and transaction-bound receipts."""
import json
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
    verify_backend_action_denial_receipt,
    verify_backend_action_receipt,
)
from ghostcap_v06.external_attestations import (
    ExternalAttestationReplayStore,
    attach_external_corroboration,
    create_external_attestation,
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

    def verify_denial(self, package, request, *, authenticated="account-17"):
        return verify_backend_action_denial_receipt(
            package,
            expected_request=request,
            expected_authenticated_principal_id=authenticated,
            expected_policy=self.policy,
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

    def test_policy_denial_emits_signed_receipt_without_mutating_resource(self):
        request = self.request(
            amount_minor=6000,
            idempotency_key="refund-idempotency-denied-01",
        )
        before = self.backend.get_resource("order-17")
        with self.assertRaises(ActionAuthorizationDenied) as caught:
            self.execute(request)

        denial = caught.exception.denial_receipt
        self.assertIsInstance(denial, dict)
        report = self.verify_denial(denial, request)
        self.assertTrue(report["verified"], report)
        self.assertEqual(report["outcome"], "rejected")
        self.assertEqual(report["execution_outcome"], "rejected")
        self.assertEqual(
            report["action_denial_receipt"]["reason_code"],
            "amount_or_currency_policy",
        )
        self.assertEqual(self.backend.get_resource("order-17"), before)

        # A denial is never interchangeable with a success receipt.
        success_report = self.verify(denial, request=request)
        self.assertFalse(success_report["verified"])

    def test_stale_version_denial_binds_expected_and_observed_versions(self):
        request = self.request(
            expected_resource_version=0,
            idempotency_key="refund-idempotency-denied-02",
        )
        before = self.backend.get_resource("order-17")
        with self.assertRaises(StaleResourceVersion) as caught:
            self.execute(request)

        report = self.verify_denial(caught.exception.denial_receipt, request)
        self.assertTrue(report["verified"], report)
        self.assertEqual(
            report["action_denial_receipt"]["reason_code"],
            "stale_resource_version",
        )
        self.assertEqual(report["action_denial_receipt"]["expected_resource_version"], 0)
        self.assertEqual(report["action_denial_receipt"]["observed_resource_version"], 1)
        self.assertEqual(self.backend.get_resource("order-17"), before)

    def test_authenticated_principal_mismatch_is_signed_and_bound_to_real_identity(self):
        request = self.request(
            idempotency_key="refund-idempotency-denied-03",
        )
        before = self.backend.get_resource("order-17")
        with self.assertRaises(ActionAuthorizationDenied) as caught:
            self.backend.execute_refund(
                request,
                authenticated_principal_id="attacker-99",
            )

        report = self.verify_denial(
            caught.exception.denial_receipt,
            request,
            authenticated="attacker-99",
        )
        self.assertTrue(report["verified"], report)
        self.assertEqual(
            report["action_denial_receipt"]["reason_code"],
            "authenticated_principal_mismatch",
        )
        self.assertEqual(
            report["action_denial_receipt"]["claimed_principal_id"],
            "account-17",
        )
        self.assertEqual(
            report["action_denial_receipt"]["authenticated_principal_id"],
            "attacker-99",
        )
        self.assertEqual(self.backend.get_resource("order-17"), before)

        wrong_identity = self.verify_denial(
            caught.exception.denial_receipt,
            request,
            authenticated="account-17",
        )
        self.assertFalse(wrong_identity["verified"])
        self.assertTrue(
            any("authenticated principal" in error for error in wrong_identity["errors"]),
            wrong_identity,
        )

        tampered = {
            "attestation": dict(caught.exception.denial_receipt["attestation"]),
            "evidence": dict(caught.exception.denial_receipt["evidence"]),
        }
        tampered["evidence"]["reason_code"] = "stale_resource_version"
        tampered_report = self.verify_denial(
            tampered,
            request,
            authenticated="attacker-99",
        )
        self.assertFalse(tampered_report["verified"])

    def test_signed_denial_with_non_string_reason_code_fails_closed(self):
        request = self.request(
            amount_minor=6000,
            idempotency_key="refund-idempotency-denied-invalid-reason",
        )
        with self.assertRaises(ActionAuthorizationDenied) as caught:
            self.execute(request)
        original = caught.exception.denial_receipt
        evidence = dict(original["evidence"])
        evidence["reason_code"] = {"unexpected": "mapping"}
        envelope = original["attestation"]
        malformed_signed = create_external_attestation(
            evidence,
            issuer_id=envelope["issuer_id"],
            key_id=envelope["key_id"],
            source_system=envelope["source_system"],
            attestation_id=envelope["attestation_id"],
            source_record_id=envelope["source_record_id"],
            run_id=envelope["run_id"],
            task_id=envelope["task_id"],
            action_id=envelope["action_id"],
            source_timestamp=envelope["source_timestamp"],
            source_timestamp_semantics=envelope["source_timestamp_semantics"],
            outcome="rejected",
            private_key_pem=self.private_pem,
            issued_at=envelope["issued_at"],
        )

        report = self.verify_denial(malformed_signed, request)
        self.assertFalse(report["verified"])
        self.assertTrue(
            any("reason code is unsupported" in error for error in report["errors"]),
            report,
        )

    def test_repeated_denial_returns_same_immutable_signed_record(self):
        request = self.request(
            amount_minor=6000,
            idempotency_key="refund-idempotency-denied-04",
        )
        receipts = []
        for _ in range(2):
            with self.assertRaises(ActionAuthorizationDenied) as caught:
                self.execute(request)
            receipts.append(caught.exception.denial_receipt)

        self.assertEqual(receipts[0], receipts[1])
        self.assertTrue(self.verify_denial(receipts[0], request)["verified"])
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM sandbox_action_denials").fetchone()[0],
                1,
            )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "UPDATE sandbox_action_denials SET receipt_json='{}'"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("DELETE FROM sandbox_action_denials")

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
        self.assertEqual(
            len({json.dumps(item["receipt"], sort_keys=True) for item in results}), 1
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
