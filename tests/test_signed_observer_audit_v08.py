"""Adversarial tests for signed GHOSTCAP observer audit chains."""
from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import unittest

CRYPTO_AVAILABLE = importlib.util.find_spec("cryptography") is not None
GENESIS_HASH = "0" * 64


RUN_ID = "run-signed-audit-test"
RUN_NONCE = "n" * 48


def build_evidence(private_key=None):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from ghostcap_v06.signed_audit_v08 import canonical_json

    key = private_key or Ed25519PrivateKey.generate()
    public_bytes = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    public_b64 = base64.b64encode(public_bytes).decode("ascii")

    records = {
        "model_requests": [{"sequence": 1, "request_id": "req-1", "run_id": RUN_ID}],
        "model_responses": [{"sequence": 2, "request_id": "req-1", "run_id": RUN_ID}],
        "tool_dispatches": [{"sequence": 3, "call_id": "call-1", "run_id": RUN_ID}],
        "tool_results": [{"sequence": 4, "call_id": "call-1", "run_id": RUN_ID}],
    }
    types = [
        ("model_request", "model_requests"),
        ("model_response", "model_responses"),
        ("tool_dispatch", "tool_dispatches"),
        ("tool_result", "tool_results"),
    ]
    events = []
    previous = GENESIS_HASH
    key_id = hashlib.sha256(public_bytes).hexdigest()
    for sequence, (event_type, field) in enumerate(types, start=1):
        unsigned = {
            "sequence": sequence,
            "event_type": event_type,
            "run_id": RUN_ID,
            "run_nonce": RUN_NONCE,
            "payload": copy.deepcopy(records[field][0]),
            "previous_hash": previous,
        }
        event_hash = hashlib.sha256(canonical_json(unsigned)).hexdigest()
        signature = key.sign(bytes.fromhex(event_hash))
        event = {
            **unsigned,
            "event_hash": event_hash,
            "signature_ed25519": base64.b64encode(signature).decode("ascii"),
            "key_id": key_id,
        }
        events.append(event)
        previous = event_hash

    evidence = {
        "run_id": RUN_ID,
        "run_nonce": RUN_NONCE,
        "audit_events": events,
        **records,
    }
    return evidence, public_b64, key


def verify(evidence, public_key_b64=None, expected_nonce=RUN_NONCE):
    from ghostcap_v06.signed_audit_v08 import verify_signed_audit_log

    if public_key_b64 is None:
        raise ValueError("test must supply a verifier-pinned public key")
    return verify_signed_audit_log(
        evidence,
        trusted_public_key_b64=public_key_b64,
        expected_run_nonce=expected_nonce,
    )


@unittest.skipUnless(CRYPTO_AVAILABLE, "install requirements-openai-agents-reference.txt")
class SignedObserverAuditV08Tests(unittest.TestCase):
    def test_complete_signed_chain_and_record_coverage_pass(self):
        evidence, public_key, _ = build_evidence()
        report = verify(evidence, public_key)
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["event_count"], 4)

    def test_payload_tampering_breaks_hash_signature_and_record_coverage(self):
        evidence, public_key, _ = build_evidence()
        evidence["audit_events"][1]["payload"]["request_id"] = "forged"
        report = verify(evidence, public_key)
        self.assertFalse(report["valid"])
        self.assertTrue(any("event_hash" in item for item in report["errors"]))
        self.assertTrue(any("signature verification failed" in item for item in report["errors"]))

    def test_missing_event_breaks_sequence_chain_and_coverage(self):
        evidence, public_key, _ = build_evidence()
        del evidence["audit_events"][1]
        report = verify(evidence, public_key)
        self.assertFalse(report["valid"])
        self.assertTrue(any("contiguous" in item for item in report["errors"]))
        self.assertTrue(any("previous_hash breaks" in item for item in report["errors"]))
        self.assertTrue(any("do not exactly cover" in item for item in report["errors"]))

    def test_reordered_events_are_rejected(self):
        evidence, public_key, _ = build_evidence()
        evidence["audit_events"][0], evidence["audit_events"][1] = (
            evidence["audit_events"][1],
            evidence["audit_events"][0],
        )
        report = verify(evidence, public_key)
        self.assertFalse(report["valid"])
        self.assertTrue(any("sequence must be contiguous" in item for item in report["errors"]))

    def test_wrong_pinned_public_key_is_rejected(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        evidence, _, _ = build_evidence()
        wrong_key = Ed25519PrivateKey.generate().public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        wrong_b64 = base64.b64encode(wrong_key).decode("ascii")
        report = verify(evidence, wrong_b64)
        self.assertFalse(report["valid"])
        self.assertTrue(any("key_id does not match" in item for item in report["errors"]))
        self.assertTrue(any("signature verification failed" in item for item in report["errors"]))

    def test_signature_bytes_tampering_is_rejected(self):
        evidence, public_key, _ = build_evidence()
        evidence["audit_events"][2]["signature_ed25519"] = base64.b64encode(b"x" * 64).decode("ascii")
        report = verify(evidence, public_key)
        self.assertFalse(report["valid"])
        self.assertTrue(any("signature verification failed" in item for item in report["errors"]))

    def test_replay_of_a_prior_run_chain_is_rejected_by_new_nonce(self):
        evidence, public_key, _ = build_evidence()
        evidence["run_nonce"] = "z" * 48
        report = verify(evidence, public_key, expected_nonce="y" * 48)
        self.assertFalse(report["valid"])
        self.assertTrue(any("out-of-band nonce" in item for item in report["errors"]))

    def test_run_nonce_is_pinned_outside_the_evidence(self):
        evidence, public_key, _ = build_evidence()
        report = verify(evidence, public_key, expected_nonce="x" * 48)
        self.assertFalse(report["valid"])
        self.assertTrue(any("out-of-band nonce" in item for item in report["errors"]))

    def test_removing_a_record_without_removing_its_signed_event_is_rejected(self):
        evidence, public_key, _ = build_evidence()
        evidence["tool_results"] = []
        report = verify(evidence, public_key)
        self.assertFalse(report["valid"])
        self.assertTrue(any("tool_result events do not exactly cover" in item for item in report["errors"]))

    def test_evidence_cannot_choose_its_own_trust_key(self):
        evidence, public_key, _ = build_evidence()
        evidence["observer_public_key_b64"] = public_key
        report = verify(evidence, "", expected_nonce=RUN_NONCE)
        self.assertFalse(report["valid"])
        self.assertTrue(any("trusted public key is invalid" in item for item in report["errors"]))


if __name__ == "__main__":
    unittest.main()
