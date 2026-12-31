import base64
import json
import unittest
from copy import deepcopy
from datetime import datetime, timezone

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from evaluation.ghostcap_external_observer import (
    MAX_EVENT_BYTES,
    ObserverEventChain,
    canonical_json,
    generate_observer_keypair_b64,
    private_key_bytes,
    public_key_bytes,
    public_key_id,
    verify_observer_chain,
)


class ExternalObserverChainTests(unittest.TestCase):
    def setUp(self):
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key_b64 = base64.b64encode(
            public_key_bytes(self.private_key.public_key())
        ).decode("ascii")

    def make_chain(self):
        chain = ObserverEventChain("run-123", self.private_key)
        chain.append(
            "sandbox.created",
            {"session_id": "sess-1", "network_policy": "deny-all"},
            observed_at_utc="2026-12-30T12:00:00+00:00",
        )
        chain.append(
            "command.completed",
            {"command_id": "cmd-1", "exit_code": 0, "stdout_sha256": "a" * 64},
            observed_at_utc="2026-12-30T12:00:01+00:00",
        )
        chain.append(
            "workspace.manifested",
            {"file_count": 2, "manifest_sha256": "b" * 64},
            observed_at_utc="2026-12-30T12:00:02+00:00",
        )
        return chain

    def test_valid_chain_verifies_with_out_of_band_public_key(self):
        chain = self.make_chain()
        result = verify_observer_chain(
            chain.events,
            trusted_public_key_b64=self.public_key_b64,
            expected_run_id="run-123",
        )
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["verified_event_count"], 3)
        self.assertEqual(result["run_id"], "run-123")
        self.assertEqual(result["signer_key_id"], public_key_id(self.private_key.public_key()))

    def test_tampered_payload_is_detected(self):
        chain = self.make_chain()
        events = deepcopy(chain.events)
        events[1]["payload"]["exit_code"] = 99
        result = verify_observer_chain(events, trusted_public_key_b64=self.public_key_b64)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["reason"], "event_hash_mismatch")
        self.assertEqual(result["failed_index"], 1)

    def test_tampered_signature_is_detected(self):
        chain = self.make_chain()
        events = deepcopy(chain.events)
        events[0]["signature"] = base64.b64encode(b"0" * 64).decode("ascii")
        result = verify_observer_chain(events, trusted_public_key_b64=self.public_key_b64)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["reason"], "signature_verification_failed")

    def test_wrong_public_key_is_rejected(self):
        chain = self.make_chain()
        wrong_private = Ed25519PrivateKey.generate()
        wrong_public = base64.b64encode(public_key_bytes(wrong_private.public_key())).decode("ascii")
        result = verify_observer_chain(chain.events, trusted_public_key_b64=wrong_public)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["reason"], "signer_key_id_mismatch")

    def test_sequence_reordering_and_gaps_are_rejected(self):
        chain = self.make_chain()
        events = deepcopy(chain.events)
        events[1], events[2] = events[2], events[1]
        result = verify_observer_chain(events, trusted_public_key_b64=self.public_key_b64)
        self.assertEqual(result["reason"], "sequence_gap_or_reordering")

        events = deepcopy(chain.events)
        events.pop(1)
        result = verify_observer_chain(events, trusted_public_key_b64=self.public_key_b64)
        self.assertEqual(result["reason"], "sequence_gap_or_reordering")

    def test_previous_hash_link_is_enforced(self):
        chain = self.make_chain()
        events = deepcopy(chain.events)
        events[1]["previous_hash"] = "f" * 64
        result = verify_observer_chain(events, trusted_public_key_b64=self.public_key_b64)
        self.assertEqual(result["reason"], "previous_hash_mismatch")

    def test_run_identity_is_enforced(self):
        chain = self.make_chain()
        result = verify_observer_chain(
            chain.events,
            trusted_public_key_b64=self.public_key_b64,
            expected_run_id="different-run",
        )
        self.assertEqual(result["reason"], "unexpected_run_id")

        events = deepcopy(chain.events)
        events[2]["run_id"] = "other-run"
        result = verify_observer_chain(events, trusted_public_key_b64=self.public_key_b64)
        self.assertEqual(result["reason"], "run_id_changed_within_chain")

    def test_extra_fields_are_rejected(self):
        chain = self.make_chain()
        events = deepcopy(chain.events)
        events[0]["untrusted_note"] = "unexpected"
        result = verify_observer_chain(events, trusted_public_key_b64=self.public_key_b64)
        self.assertEqual(result["reason"], "event_schema_fields_mismatch")

    def test_empty_chain_is_rejected(self):
        result = verify_observer_chain([], trusted_public_key_b64=self.public_key_b64)
        self.assertEqual(result["reason"], "empty_event_chain")

    def test_timestamps_must_be_monotonic_and_timezone_aware(self):
        chain = ObserverEventChain("run-time", self.private_key)
        chain.append("event.one", {}, observed_at_utc="2026-12-30T12:00:02+00:00")
        with self.assertRaises(ValueError):
            chain.append("event.two", {}, observed_at_utc="2026-12-30T12:00:01+00:00")
        with self.assertRaises(ValueError):
            chain.append("event.two", {}, observed_at_utc="2026-12-30T12:00:03")

    def test_event_payload_size_is_bounded(self):
        chain = ObserverEventChain("run-large", self.private_key)
        with self.assertRaises(ValueError):
            chain.append("event.large", {"data": "x" * (MAX_EVENT_BYTES + 1)})

    def test_event_jsonl_does_not_contain_private_key_material(self):
        chain = self.make_chain()
        encoded = chain.to_jsonl()
        private_b64 = base64.b64encode(private_key_bytes(self.private_key)).decode("ascii")
        self.assertNotIn(private_b64, encoded)
        self.assertEqual(len(encoded.splitlines()), 3)
        parsed = [json.loads(line) for line in encoded.splitlines()]
        self.assertEqual(
            verify_observer_chain(parsed, trusted_public_key_b64=self.public_key_b64)["status"],
            "PASS",
        )

    def test_keypair_export_and_import(self):
        private_b64, public_b64 = generate_observer_keypair_b64()
        from evaluation.ghostcap_external_observer import load_private_key_b64, load_public_key_b64

        private = load_private_key_b64(private_b64)
        public = load_public_key_b64(public_b64)
        self.assertEqual(public_key_bytes(private.public_key()), public_key_bytes(public))
        self.assertEqual(public_key_id(public), public_key_id(private.public_key()))

    def test_canonical_json_rejects_non_finite_values(self):
        with self.assertRaises(ValueError):
            canonical_json({"not_json": float("nan")})

    def test_canonical_json_rejects_floats_and_non_ascii_keys(self):
        with self.assertRaises(ValueError):
            canonical_json({"duration": 1.25})
        with self.assertRaises(ValueError):
            canonical_json({"duration_\u00e9": 1})

    def test_canonical_json_accepts_unicode_values_and_safe_integers(self):
        encoded = canonical_json({"message": "नमस्ते", "duration_ms": 180000})
        self.assertIn("नमस्ते".encode("utf-8"), encoded)


if __name__ == "__main__":
    unittest.main()
