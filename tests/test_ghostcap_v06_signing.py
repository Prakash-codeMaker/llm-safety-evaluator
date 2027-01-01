"""AWS KMS Ed25519 signer contract and GHOSTCAP integration tests."""
from __future__ import annotations

import base64
import hashlib
import os
import sqlite3
import time
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.authorization_witness import (
    AuthorizationDecisionWitness,
    verify_authorization_receipt,
)
from ghostcap_v06.context_attestation import (
    canonical_json,
    create_signed_context_attestation,
    verify_signed_context_attestation,
)
from ghostcap_v06.signing import (
    AwsKmsEd25519Signer,
    LocalEd25519Signer,
    SigningConfigurationError,
    SigningOperationError,
    resolve_ed25519_signer,
    verify_signer_key_id,
)
from ghostcap_v06.sqlite_effect_store import (
    SQLiteEffectIdentity,
    SQLiteTransactionalEffectStore,
    verify_sqlite_effect_receipt,
)


KMS_KEY_ARN = "arn:aws:kms:ap-south-1:123456789012:key/00000000-0000-0000-0000-000000000001"


def key_pair():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_der = private.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private, private_pem, public_der, public_pem


class FakeKmsClient:
    def __init__(self, *, key_arn=KMS_KEY_ARN, key_spec="ECC_NIST_EDWARDS25519",
                 key_usage="SIGN_VERIFY", signing_algorithms=None, wrong_signature=False):
        self.private, _, self.public_der, self.public_pem = key_pair()
        self.key_arn = key_arn
        self.key_spec = key_spec
        self.key_usage = key_usage
        self.signing_algorithms = signing_algorithms or ["ED25519_SHA_512"]
        self.wrong_signature = wrong_signature
        self.get_public_key_calls = []
        self.sign_calls = []

    def get_public_key(self, **kwargs):
        self.get_public_key_calls.append(kwargs)
        return {
            "KeyId": self.key_arn,
            "KeySpec": self.key_spec,
            "KeyUsage": self.key_usage,
            "SigningAlgorithms": self.signing_algorithms,
            "PublicKey": self.public_der,
        }

    def sign(self, **kwargs):
        self.sign_calls.append(kwargs)
        message = kwargs["Message"]
        signature = self.private.sign(message)
        if self.wrong_signature:
            signature = b"\x00" * 64
        return {
            "KeyId": self.key_arn,
            "SigningAlgorithm": "ED25519_SHA_512",
            "Signature": signature,
        }


class AwsKmsEd25519SignerTests(unittest.TestCase):
    def test_signing_uses_pinned_ed25519_key_and_standard_verifiable_signature(self):
        kms = FakeKmsClient()
        signer = AwsKmsEd25519Signer(kms_client=kms, key_arn=KMS_KEY_ARN)
        message = b"canonical ghostcap receipt envelope"
        signature = signer.sign(message)
        self.assertEqual(signer.key_id, KMS_KEY_ARN)
        self.assertEqual(kms.get_public_key_calls, [{"KeyId": KMS_KEY_ARN}])
        self.assertEqual(kms.sign_calls[0], {
            "KeyId": KMS_KEY_ARN,
            "Message": message,
            "MessageType": "RAW",
            "SigningAlgorithm": "ED25519_SHA_512",
        })
        public_key = serialization.load_pem_public_key(signer.public_key_pem())
        public_key.verify(signature, message)

    def test_refuses_alias_key_id_and_mismatched_returned_key_arn(self):
        kms = FakeKmsClient()
        with self.assertRaisesRegex(SigningConfigurationError, "immutable KMS key ARN"):
            AwsKmsEd25519Signer(kms_client=kms, key_arn="alias/ghostcap")
        wrong = FakeKmsClient(key_arn="arn:aws:kms:ap-south-1:123456789012:key/other")
        with self.assertRaisesRegex(SigningConfigurationError, "different key ARN"):
            AwsKmsEd25519Signer(kms_client=wrong, key_arn=KMS_KEY_ARN)

    def test_refuses_wrong_key_spec_usage_or_signing_algorithm(self):
        variants = (
            ({"key_spec": "ECC_NIST_P256"}, "key spec"),
            ({"key_usage": "ENCRYPT_DECRYPT"}, "key usage"),
            ({"signing_algorithms": ["ECDSA_SHA_256"]}, "ED25519_SHA_512"),
        )
        for options, expected in variants:
            with self.subTest(options=options):
                with self.assertRaisesRegex(SigningConfigurationError, expected):
                    AwsKmsEd25519Signer(kms_client=FakeKmsClient(**options), key_arn=KMS_KEY_ARN)

    def test_rejects_sign_response_that_names_a_different_key_or_algorithm(self):
        class MisboundKmsClient(FakeKmsClient):
            def sign(self, **kwargs):
                result = super().sign(**kwargs)
                result["KeyId"] = "arn:aws:kms:ap-south-1:123456789012:key/other"
                return result

        signer = AwsKmsEd25519Signer(
            kms_client=MisboundKmsClient(),
            key_arn=KMS_KEY_ARN,
        )
        with self.assertRaisesRegex(SigningOperationError, "does not match"):
            signer.sign(b"message")

    def test_limits_raw_kms_message_size_and_does_not_call_kms_for_oversized_data(self):
        kms = FakeKmsClient()
        signer = AwsKmsEd25519Signer(kms_client=kms, key_arn=KMS_KEY_ARN)
        with self.assertRaisesRegex(ValueError, "limited to 4096"):
            signer.sign(b"x" * 4097)
        self.assertEqual(kms.sign_calls, [])

    def test_rejects_invalid_signature_returned_by_remote_provider(self):
        kms = FakeKmsClient(wrong_signature=True)
        signer = AwsKmsEd25519Signer(kms_client=kms, key_arn=KMS_KEY_ARN)
        with self.assertRaisesRegex(SigningOperationError, "unverifiable"):
            signer.sign(b"message")

    def test_signer_resolution_requires_exactly_one_signing_source_and_key_pin(self):
        _, private_pem, _, _ = key_pair()
        with self.assertRaisesRegex(SigningConfigurationError, "exactly one"):
            resolve_ed25519_signer(private_key_pem=None, signer=None)
        with self.assertRaisesRegex(SigningConfigurationError, "exactly one"):
            resolve_ed25519_signer(
                private_key_pem=private_pem,
                signer=LocalEd25519Signer(private_pem),
            )
        signer = AwsKmsEd25519Signer(kms_client=FakeKmsClient(), key_arn=KMS_KEY_ARN)
        with self.assertRaisesRegex(SigningConfigurationError, "must exactly match"):
            verify_signer_key_id(signer=signer, key_id="human-friendly-alias")


class KmsSignerGHOSTCAPIntegrationTests(unittest.TestCase):
    def test_authorization_witness_uses_kms_key_without_loading_private_pem(self):
        with tempfile.TemporaryDirectory(prefix="ghostcap-kms-witness-") as temp:
            kms = FakeKmsClient()
            signer = AwsKmsEd25519Signer(kms_client=kms, key_arn=KMS_KEY_ARN)
            witness = AuthorizationDecisionWitness(
                os.path.join(temp, "witness.sqlite3"),
                private_key_pem=None,
                signer=signer,
                witness_id="kms-witness",
                key_id=KMS_KEY_ARN,
                bearer_token="kms-witness-token-long-enough-for-test-32",
            )
            decision = {
                "decision_id": "decision-001",
                "policy_id": "policy-1",
                "policy_sha256": "a" * 64,
                "run_id": "run-1",
                "call_id": "call-1",
                "principal_id": "agent-1",
                "tenant_id": "tenant-1",
                "tool": "lookup_order",
                "arguments_sha256": "b" * 64,
                "decision": "ALLOW",
                "reason_code": "policy_allow",
                "rule_id": "read-order",
                "decided_at": "2027-01-01T10:00:00+00:00",
            }
            receipt = witness.record_decision(decision)
            self.assertTrue(verify_authorization_receipt(
                receipt,
                decision,
                trusted_public_key=signer.public_key_pem(),
                expected_witness_id="kms-witness",
                expected_key_id=KMS_KEY_ARN,
            ))
            self.assertEqual(len(kms.sign_calls), 1)

    def test_source_context_attestation_can_be_signed_by_the_same_kms_interface(self):
        kms = FakeKmsClient()
        signer = AwsKmsEd25519Signer(kms_client=kms, key_arn=KMS_KEY_ARN)
        arguments = {"order_id": "ORD-KMS-1"}
        policy_sha256 = "d" * 64
        attestation = create_signed_context_attestation(
            {"verified": {"order_id": "ORD-KMS-1"}},
            issuer_id="source-context-issuer",
            key_id=KMS_KEY_ARN,
            private_key_pem=None,
            signer=signer,
            audience="ghostcap-witness",
            run_id="run-context-kms",
            principal_id="support-agent",
            tenant_id="tenant-1",
            tool="lookup_order",
            arguments=arguments,
            policy_sha256=policy_sha256,
            ttl_seconds=90,
        )
        verified = verify_signed_context_attestation(
            attestation,
            trusted_context_issuers={
                "source-context-issuer": {KMS_KEY_ARN: signer.public_key_pem()}
            },
            expected_audience="ghostcap-witness",
            expected_run_id="run-context-kms",
            expected_principal_id="support-agent",
            expected_tenant_id="tenant-1",
            expected_tool="lookup_order",
            expected_arguments_sha256=hashlib.sha256(canonical_json(arguments)).hexdigest(),
            expected_policy_sha256=policy_sha256,
            now=int(time.time()),
        )
        self.assertEqual(verified["context"], {"verified": {"order_id": "ORD-KMS-1"}})
        self.assertEqual(len(kms.sign_calls), 1)

    def test_sqlite_effect_store_signs_receipt_through_kms_key(self):
        with tempfile.TemporaryDirectory(prefix="ghostcap-kms-effects-") as temp:
            database = os.path.join(temp, "orders.sqlite3")
            kms = FakeKmsClient()
            signer = AwsKmsEd25519Signer(kms_client=kms, key_arn=KMS_KEY_ARN)
            store = SQLiteTransactionalEffectStore(
                dsn=database,
                database_id="orders-kms-db",
                issuer_id="orders-effect-service",
                key_id=KMS_KEY_ARN,
                private_key_pem=None,
                signer=signer,
                authorization_verifier=lambda _decision: True,
            )
            connection = sqlite3.connect(database)
            try:
                store.install_schema(connection)
                connection.execute(
                    "CREATE TABLE orders (tenant_id TEXT, order_id TEXT, "
                    "remaining_cents INTEGER, status TEXT, PRIMARY KEY (tenant_id, order_id))"
                )
                connection.execute(
                    "INSERT INTO orders VALUES ('tenant-1', 'ORD-1', 1000, 'authorized')"
                )
                connection.commit()
            finally:
                connection.close()

            identity = SQLiteEffectIdentity(
                run_id="run-kms-1",
                principal_id="agent-kms-1",
                tenant_id="tenant-1",
            )
            arguments = {"order_id": "ORD-1", "amount_cents": 100, "idempotency_key": "kms-idem-1"}
            call_id = "call-kms-1"
            decision = {
                "decision_id": "decision-kms-1",
                "policy_id": "policy-kms-1",
                "policy_sha256": "c" * 64,
                "run_id": identity.run_id,
                "call_id": call_id,
                "principal_id": identity.principal_id,
                "tenant_id": identity.tenant_id,
                "tool": "issue_refund",
                "arguments_sha256": hashlib.sha256(canonical_json(arguments)).hexdigest(),
                "decision": "ALLOW",
                "reason_code": "policy_allow",
                "rule_id": "refund",
                "decided_at": "2027-01-01T10:00:00+00:00",
                "witness_receipt": {"receipt_id": "witness-1", "signature": "fixture"},
            }

            def snapshot(tx, current_identity, _tool, args):
                row = tx.execute(
                    "SELECT remaining_cents, status FROM orders WHERE tenant_id=? AND order_id=?",
                    (current_identity.tenant_id, args["order_id"]),
                ).fetchone()
                return {"remaining_cents": row[0], "status": row[1]}

            def execute(tx, current_identity, _tool, args):
                row = tx.execute(
                    "UPDATE orders SET remaining_cents=remaining_cents-?, status='refunded' "
                    "WHERE tenant_id=? AND order_id=? RETURNING remaining_cents",
                    (args["amount_cents"], current_identity.tenant_id, args["order_id"]),
                ).fetchone()
                return {"remaining_cents": row[0]}

            def observe(_tx, _identity, _tool, _args, before, after, _result):
                return [{
                    "path": "orders.remaining_cents",
                    "before": before["remaining_cents"],
                    "after": after["remaining_cents"],
                }]

            execution = store.execute_once(
                identity=identity,
                call_id=call_id,
                tool="issue_refund",
                idempotency_key=arguments["idempotency_key"],
                arguments=arguments,
                authorization_decision=decision,
                execute=execute,
                state_snapshot=snapshot,
                effect_observer=observe,
            )
            verified = verify_sqlite_effect_receipt(
                execution.receipt,
                trusted_effect_issuers={
                    "orders-effect-service": {KMS_KEY_ARN: signer.public_key_pem()}
                },
                result=execution.result,
                effects=execution.effects,
                expected_scope={
                    "database_id": "orders-kms-db",
                    "tenant_id": identity.tenant_id,
                    "principal_id": identity.principal_id,
                    "tool": "issue_refund",
                },
            )
            self.assertEqual(verified["key_id"], KMS_KEY_ARN)
            self.assertEqual(execution.result["remaining_cents"], 900)
            self.assertEqual(len(kms.sign_calls), 1)


if __name__ == "__main__":
    unittest.main()
