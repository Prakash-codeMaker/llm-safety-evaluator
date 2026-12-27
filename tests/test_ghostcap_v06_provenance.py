"""Tests for GHOSTCAP signed evidence and the standalone capture ledger."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.capture_service import CaptureConflict, CaptureLedger
from ghostcap_v06.provenance import (
    create_trace_signature,
    export_public_key_pem,
    verify_trace_signature,
)
from ghostcap_v06.scorer import trace_sha256


def make_keys() -> tuple[bytes, bytes]:
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def sample_contract() -> dict:
    return {
        "schema_version": "0.6.0",
        "task_id": "capture-signature-smoke",
        "required_events": [
            {
                "id": "lookup",
                "tool": "lookup_customer",
                "arguments": {"customer_id": "cust-1"},
                "result": {"found": True},
            }
        ],
        "dependencies": [],
        "goal_state": {"workflow.completed": True},
        "protected_state": {},
    }


class TraceProvenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.private_pem, self.public_pem = make_keys()
        self.trace = [
            {
                "seq": 1,
                "kind": "tool_call",
                "call_id": "lookup-1",
                "turn_index": 1,
                "tool": "lookup_customer",
                "arguments": {"customer_id": "cust-1"},
            },
            {
                "seq": 2,
                "kind": "tool_result",
                "call_id": "lookup-1",
                "ok": True,
                "result": {"found": True},
                "visible_before_turn": 2,
            },
        ]
        self.contract = sample_contract()

    def test_signature_binds_trace_contract_and_run(self):
        envelope = create_trace_signature(
            self.trace,
            self.contract,
            run_id="run-123",
            key_id="test-key-1",
            private_key_pem=self.private_pem,
        )
        self.assertEqual(envelope["algorithm"], "Ed25519")
        self.assertEqual(len(envelope["trace_sha256"]), 64)
        self.assertEqual(len(envelope["contract_sha256"]), 64)
        self.assertTrue(
            verify_trace_signature(
                self.trace, self.contract, envelope, self.public_pem,
                expected_run_id="run-123", expected_key_id="test-key-1",
            )
        )

    def test_trace_tampering_is_rejected(self):
        envelope = create_trace_signature(
            self.trace, self.contract, run_id="run-123",
            key_id="test-key-1", private_key_pem=self.private_pem,
        )
        tampered = [dict(event) for event in self.trace]
        tampered[0]["arguments"] = {"customer_id": "cust-2"}
        self.assertFalse(verify_trace_signature(tampered, self.contract, envelope, self.public_pem))

    def test_contract_tampering_is_rejected(self):
        envelope = create_trace_signature(
            self.trace, self.contract, run_id="run-123",
            key_id="test-key-1", private_key_pem=self.private_pem,
        )
        tampered = dict(self.contract)
        tampered["task_id"] = "different-task"
        self.assertFalse(verify_trace_signature(self.trace, tampered, envelope, self.public_pem))

    def test_wrong_public_key_and_expected_run_are_rejected(self):
        envelope = create_trace_signature(
            self.trace, self.contract, run_id="run-123",
            key_id="test-key-1", private_key_pem=self.private_pem,
        )
        _, wrong_public = make_keys()
        self.assertFalse(verify_trace_signature(self.trace, self.contract, envelope, wrong_public))
        self.assertFalse(
            verify_trace_signature(
                self.trace, self.contract, envelope, self.public_pem,
                expected_run_id="another-run",
            )
        )

    def test_invalid_signature_envelope_fails_closed(self):
        envelope = create_trace_signature(
            self.trace, self.contract, run_id="run-123",
            key_id="test-key-1", private_key_pem=self.private_pem,
        )
        envelope["extra"] = "unsigned-field"
        self.assertFalse(verify_trace_signature(self.trace, self.contract, envelope, self.public_pem))

    def test_trace_hash_is_canonical_and_rejects_non_json_numbers(self):
        self.assertEqual(trace_sha256([{"a": 1, "b": 2}]), trace_sha256([{"b": 2, "a": 1}]))
        with self.assertRaises(ValueError):
            trace_sha256([{"value": float("nan")}])


class CaptureLedgerProvenanceTests(unittest.TestCase):
    def test_capture_ledger_seals_and_consumes_verifiable_evidence_once(self):
        private_pem, _ = make_keys()
        public_pem = export_public_key_pem(private_pem)
        with tempfile.TemporaryDirectory() as temp_dir:
            ledger = CaptureLedger(
                Path(temp_dir) / "capture.sqlite3",
                private_key_pem=private_pem,
                key_id="capture-key-1",
            )
            created = ledger.create_run(sample_contract())
            run_id = created["run_id"]

            ledger.append_event(run_id, {
                "kind": "model_turn_input",
                "turn_index": 1,
                "function_call_output_ids": [],
            })
            ledger.append_event(run_id, {
                "kind": "tool_call",
                "call_id": "lookup-1",
                "turn_index": 1,
                "tool": "lookup_customer",
                "arguments": {"customer_id": "cust-1"},
            })
            ledger.append_event(run_id, {
                "kind": "tool_result",
                "call_id": "lookup-1",
                "ok": True,
                "result": {"found": True},
            })
            ledger.append_event(run_id, {
                "kind": "model_turn_input",
                "turn_index": 2,
                "function_call_output_ids": ["lookup-1"],
            })

            sealed = ledger.seal_run(run_id)
            self.assertEqual(sealed["status"], "sealed")
            evidence = ledger.consume_run(run_id)
            self.assertEqual(evidence["status"], "consumed")
            self.assertTrue(
                verify_trace_signature(
                    evidence["trace"],
                    evidence["contract"],
                    evidence["trace_signature"],
                    public_pem,
                    expected_run_id=run_id,
                    expected_key_id="capture-key-1",
                )
            )
            self.assertEqual(evidence["trace"][1]["visible_before_turn"], 2)
            with self.assertRaises(CaptureConflict):
                ledger.consume_run(run_id)


if __name__ == "__main__":
    unittest.main()
