"""Cryptographic and canonicalization tests for the remote GHOSTCAP witness client."""
from __future__ import annotations

import base64
import hashlib
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from integrations.openai_agents_sdk_reference import witness_client


class WitnessClientCryptoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.private_key = Ed25519PrivateKey.generate()
        public_key = self.private_key.public_key()
        self.public_pem = public_key.public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")
        public_der = public_key.public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.key_id = hashlib.sha256(public_der).hexdigest()
        self.patches = (
            patch.object(witness_client, "WITNESS_PUBLIC_KEY_PEM", self.public_pem),
            patch.object(witness_client, "WITNESS_KEY_ID", self.key_id),
        )
        for item in self.patches:
            item.start()
        self.addCleanup(self._stop_patches)
        self.client = witness_client.VercelWitnessClient("https://test.vercel.app")

    def _stop_patches(self) -> None:
        for item in reversed(self.patches):
            item.stop()

    def _event(
        self,
        *,
        run_id: str = "unit-test-run",
        sequence: int = 1,
        previous_hash: str = witness_client.GENESIS_HASH,
    ) -> dict[str, object]:
        unsigned = {
            "version": 1,
            "run_id": run_id,
            "sequence": sequence,
            "event_type": "run_started",
            "previous_hash": previous_hash,
            "timestamp": "2026-12-31T00:00:00.000Z",
            "payload": {"initial_state": {"counter": 0}},
        }
        digest = hashlib.sha256(
            witness_client._canonical_witness_json(unsigned).encode("utf-8")
        ).hexdigest()
        signature = self.private_key.sign(bytes.fromhex(digest))
        return {
            **unsigned,
            "event_hash": digest,
            "signature": base64.b64encode(signature).decode("ascii"),
            "key_id": self.key_id,
        }

    def _evidence(self, event: dict[str, object]) -> dict[str, object]:
        return {
            "audit_events": [event],
            "audit_integrity": {"event_count": 1},
            "witness": {"key_id": self.key_id},
        }

    def test_client_verifies_a_valid_ed25519_event_chain(self) -> None:
        evidence = self._evidence(self._event())
        self.client._verify_audit_chain("unit-test-run", evidence)
        self.assertTrue(evidence["witness_crypto_verified"])
        self.assertEqual(
            evidence["witness_chain_head_sha256"],
            evidence["audit_events"][0]["event_hash"],
        )

    def test_client_rejects_modified_payload_even_with_old_digest(self) -> None:
        event = self._event()
        event["payload"] = {"initial_state": {"counter": 999}}
        with self.assertRaisesRegex(RuntimeError, "digest does not match"):
            self.client._verify_audit_chain("unit-test-run", self._evidence(event))

    def test_client_rejects_invalid_signature(self) -> None:
        event = self._event()
        event["signature"] = base64.b64encode(b"\x00" * 64).decode("ascii")
        with self.assertRaisesRegex(RuntimeError, "signature is invalid"):
            self.client._verify_audit_chain("unit-test-run", self._evidence(event))

    def test_client_rejects_sequence_or_previous_hash_discontinuity(self) -> None:
        event = self._event(sequence=2)
        with self.assertRaisesRegex(RuntimeError, "sequence or run binding"):
            self.client._verify_audit_chain("unit-test-run", self._evidence(event))

    def test_client_rejects_wrong_run_binding(self) -> None:
        event = self._event(run_id="another-run")
        with self.assertRaisesRegex(RuntimeError, "sequence or run binding"):
            self.client._verify_audit_chain("unit-test-run", self._evidence(event))

    def test_js_compatible_canonicalization(self) -> None:
        self.assertEqual(
            witness_client._canonical_witness_json({"z": 1.0, "a": 1e-7}),
            '{"a":1e-7,"z":1}',
        )


if __name__ == "__main__":
    unittest.main()
