"""Adversarial tests for signed source-system context attestations."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06 import ActionAuthorizationGate, create_signed_context_attestation, wrap_context_attestation
from ghostcap_v06.authorization_policy_verifier import create_signed_policy_bundle
from ghostcap_v06.authorization_witness import AuthorizationDecisionWitness


WITNESS_ID = "ghostcap-context-witness-test"
WITNESS_KEY_ID = "witness-key-1"
BEARER = "context-attestation-test-bearer-token-32-bytes-minimum"
SOURCE_ID = "orders-system"
SOURCE_KEY_ID = "orders-context-key-1"
POLICY_ISSUER = "policy-authority"
POLICY_KEY_ID = "policy-key-1"


def key_pair():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def policy():
    return {
        "schema_version": "1.0",
        "policy_id": "orders-context-policy-v1",
        "default_decision": "DENY",
        "rules": [{
            "id": "orders-read",
            "tool": "lookup_order",
            "principal_ids": ["support-agent"],
            "tenant_ids": ["tenant-01"],
            "allowed_argument_paths": ["order_id"],
            "required_argument_paths": ["order_id"],
            "argument_equals_context": {"order_id": "verified.order_id"},
            "approval_required": False,
        }],
    }


class SignedContextAttestationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.witness_private, self.witness_public = key_pair()
        self.source_private, self.source_public = key_pair()
        self.policy_private, self.policy_public = key_pair()
        self.policy_snapshot = policy()
        self.policy_bundle = create_signed_policy_bundle(
            self.policy_snapshot,
            issuer_id=POLICY_ISSUER,
            key_id=POLICY_KEY_ID,
            private_key_pem=self.policy_private,
        )
        self.witness = AuthorizationDecisionWitness(
            Path(self.temp.name) / "witness.sqlite3",
            private_key_pem=self.witness_private,
            witness_id=WITNESS_ID,
            key_id=WITNESS_KEY_ID,
            bearer_token=BEARER,
            trusted_policy_issuers={POLICY_ISSUER: {POLICY_KEY_ID: self.policy_public}},
            trusted_policy_bundles=[self.policy_bundle],
            trusted_context_issuers={SOURCE_ID: {SOURCE_KEY_ID: self.source_public}},
            require_signed_context=True,
        )
        self.arguments = {"order_id": "ORD-1042"}
        self.context = {"verified": {"order_id": "ORD-1042"}}

    def tearDown(self):
        self.temp.cleanup()

    def make_gate(self, *, cached_attestation=None, mutate=None, audience=WITNESS_ID, issued_at=None, expires_at=None):
        holder = {}
        cached = {"value": cached_attestation}

        def provider(run_id, principal_id, tenant_id, tool, arguments):
            if cached["value"] is None:
                gate = holder["gate"]
                attestation = create_signed_context_attestation(
                    self.context,
                    issuer_id=SOURCE_ID,
                    key_id=SOURCE_KEY_ID,
                    private_key_pem=self.source_private,
                    audience=audience,
                    run_id=run_id,
                    principal_id=principal_id,
                    tenant_id=tenant_id,
                    tool=tool,
                    arguments=arguments,
                    policy_sha256=gate.policy_sha256,
                    ttl_seconds=60,
                    issued_at=issued_at,
                    expires_at=expires_at,
                )
                if mutate is not None:
                    attestation = mutate(attestation)
                cached["value"] = attestation
            return wrap_context_attestation(cached["value"])

        gate = ActionAuthorizationGate(
            self.policy_snapshot,
            trusted_context_provider=provider,
            decision_witness=self.witness.record_decision,
        )
        holder["gate"] = gate
        return gate, cached

    def authorize(self, gate, call_id="call-1"):
        return gate.authorize(
            run_id="run-1",
            call_id=call_id,
            principal_id="support-agent",
            tenant_id="tenant-01",
            tool="lookup_order",
            arguments=self.arguments,
        )

    def test_valid_source_context_is_independently_verified_and_receipted(self):
        gate, _ = self.make_gate()
        result = self.authorize(gate)
        self.assertEqual(result.decision, "ALLOW")
        self.assertEqual(result.witness_receipt["scheme"], "ghostcap-authorization-decision-policy-verified-v2")
        self.assertEqual(self.witness.get_chain()["head_sequence"], 1)
        with self.witness._connect() as db:
            row = db.execute("SELECT issuer_id, key_id FROM authorization_context_attestation_uses").fetchone()
        self.assertEqual(tuple(row), (SOURCE_ID, SOURCE_KEY_ID))

    def test_tampered_signature_fails_closed_before_tool_execution(self):
        def tamper(attestation):
            altered = json.loads(json.dumps(attestation))
            altered["signature"] = ("A" if altered["signature"][0] != "A" else "B") + altered["signature"][1:]
            return altered

        gate, _ = self.make_gate(mutate=tamper)
        result = self.authorize(gate)
        self.assertEqual(result.decision, "DENY")
        self.assertEqual(result.reason_code, "authorization_witness_unavailable")
        self.assertEqual(self.witness.get_chain()["head_sequence"], 0)

    def test_expired_attestation_fails_closed(self):
        now = int(time.time())
        gate, _ = self.make_gate(issued_at=now - 30, expires_at=now - 1)
        result = self.authorize(gate)
        self.assertEqual(result.decision, "DENY")
        self.assertEqual(self.witness.get_chain()["head_sequence"], 0)

    def test_wrong_audience_fails_closed(self):
        gate, _ = self.make_gate(audience="another-witness")
        result = self.authorize(gate)
        self.assertEqual(result.decision, "DENY")
        self.assertEqual(self.witness.get_chain()["head_sequence"], 0)

    def test_one_time_attestation_cannot_authorize_a_second_decision(self):
        first_gate, cached = self.make_gate()
        first = self.authorize(first_gate, "call-1")
        self.assertEqual(first.decision, "ALLOW")

        second_gate, _ = self.make_gate(cached_attestation=cached["value"])
        second = self.authorize(second_gate, "call-2")
        self.assertEqual(second.decision, "DENY")
        self.assertEqual(second.reason_code, "authorization_witness_unavailable")
        self.assertEqual(self.witness.get_chain()["head_sequence"], 1)

    def test_plain_unsigned_context_is_rejected_when_signed_context_is_required(self):
        gate = ActionAuthorizationGate(
            self.policy_snapshot,
            trusted_context_provider=lambda *args: self.context,
            decision_witness=self.witness.record_decision,
        )
        result = self.authorize(gate)
        self.assertEqual(result.decision, "DENY")
        self.assertEqual(self.witness.get_chain()["head_sequence"], 0)


if __name__ == "__main__":
    unittest.main()
