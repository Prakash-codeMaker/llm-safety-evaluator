"""Tests for GHOSTCAP receipt transparency log, Merkle proofs and witnesses."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:
    Ed25519PrivateKey = None

from ghostcap_v06.transparency_log import (
    append_receipt,
    create_consistency_proof,
    create_inclusion_proof,
    create_signed_checkpoint,
    verify_consistency_proof,
    verify_consistency_main,
    verify_inclusion_proof,
    verify_inclusion_main,
    verify_signed_checkpoint,
    verify_witness_statement,
    witness_accept_checkpoint,
)
from ghostcap_v06.verification_bundle import _canonical_json_bytes


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography extra is required")
class TransparencyLogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.log_db = self.root / "receipt-log.sqlite3"
        self.witness_db = self.root / "witness.sqlite3"
        self.verifier_private, self.verifier_public = self._keypair()
        self.log_private, self.log_public = self._keypair()
        self.witness_private, self.witness_public = self._keypair()
        self.receipts = []

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def _keypair():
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

    def make_receipt(self, run_number: int):
        payload = {
            "schema": "ghostcap.verification-receipt.v1",
            "algorithm": "Ed25519",
            "verifier_key_id": "review-node-1",
            "run_id": f"run-{run_number:04d}",
            "task_id": "transparency-log-test",
            "bundle_manifest_sha256": hashlib.sha256(f"manifest-{run_number}".encode()).hexdigest(),
            "evidence_file_sha256": {
                "contract.json": hashlib.sha256(f"contract-{run_number}".encode()).hexdigest(),
                "trace.json": hashlib.sha256(f"trace-{run_number}".encode()).hexdigest(),
                "initial_state.json": hashlib.sha256(f"initial-{run_number}".encode()).hexdigest(),
                "final_state.json": hashlib.sha256(f"final-{run_number}".encode()).hexdigest(),
                "trace_signature.json": hashlib.sha256(f"signature-{run_number}".encode()).hexdigest(),
            },
            "verification_report_sha256": hashlib.sha256(f"report-{run_number}".encode()).hexdigest(),
            "strict_success": run_number % 2 == 0,
            "trace_signature_verified": True,
            "trace_signing_key_id": "capture-prod-2",
            "evaluator_schema_version": "0.6.0",
            "issued_at": "2026-12-22T10:00:00Z",
        }
        receipt = dict(payload)
        receipt["signature"] = __import__("base64").b64encode(
            serialization.load_pem_private_key(self.verifier_private, password=None).sign(
                _canonical_json_bytes(payload)
            )
        ).decode("ascii")
        self.receipts.append(receipt)
        return receipt

    def append(self, run_number: int):
        return append_receipt(
            self.log_db,
            self.make_receipt(run_number),
            trusted_verifier_public_keys={"review-node-1": self.verifier_public},
            expected_run_id=f"run-{run_number:04d}",
        )

    def checkpoint(self, issued_at="2026-12-22T10:10:00Z"):
        return create_signed_checkpoint(
            self.log_db,
            log_key_id="log-prod-1",
            log_private_key_pem=self.log_private,
            issued_at=issued_at,
        )

    def verify_checkpoint(self, checkpoint):
        return verify_signed_checkpoint(
            checkpoint,
            trusted_log_public_keys={"log-prod-1": self.log_public},
            expected_log_id=checkpoint["log_id"],
        )

    def test_appends_only_authenticated_verifier_receipts(self):
        first = self.append(1)
        self.assertEqual(first["leaf_index"], 0)
        self.assertEqual(first["tree_size"], 1)
        with self.assertRaisesRegex(ValueError, "already present"):
            append_receipt(
                self.log_db, self.receipts[0],
                trusted_verifier_public_keys={"review-node-1": self.verifier_public},
                expected_run_id="run-0001",
            )
        with self.assertRaisesRegex(ValueError, "failed authentication"):
            append_receipt(
                self.log_db, self.receipts[0],
                trusted_verifier_public_keys={"wrong-node": self.verifier_public},
                expected_run_id="run-0001",
            )
        with sqlite3.connect(self.log_db) as connection:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "contiguous index order"):
                connection.execute(
                    "INSERT INTO log_leaves(leaf_index, receipt_json, leaf_hash, appended_at) VALUES(?, ?, ?, ?)",
                    (9, "{}", "0" * 64, "2026-12-22T10:00:00Z"),
                )

    def test_inclusion_proof_for_every_leaf_and_tampering(self):
        for number in range(1, 14):
            self.append(number)
        checkpoint = self.checkpoint()
        self.assertTrue(self.verify_checkpoint(checkpoint)["verified"])
        for index in range(13):
            proof = create_inclusion_proof(self.log_db, index)
            result = verify_inclusion_proof(
                proof,
                expected_log_id=checkpoint["log_id"],
                expected_root_hash=checkpoint["root_hash"],
                expected_tree_size=checkpoint["tree_size"],
            )
            self.assertTrue(result["verified"], (index, result))
        tampered = create_inclusion_proof(self.log_db, 4)
        tampered["receipt"]["task_id"] = "tampered"
        self.assertFalse(verify_inclusion_proof(tampered)["verified"])

    def test_consistency_proofs_for_all_size_pairs(self):
        for number in range(1, 13):
            self.append(number)
        for old_size in range(0, 13):
            for new_size in range(old_size, 13):
                proof = create_consistency_proof(self.log_db, old_size, new_size)
                verified = verify_consistency_proof(proof)
                self.assertTrue(verified["verified"], (old_size, new_size, verified))
        bad = create_consistency_proof(self.log_db, 3, 12)
        bad["consistency_path"] = ["00" * 32]
        self.assertFalse(verify_consistency_proof(bad)["verified"])

    def test_checkpoint_refuses_database_receipt_leaf_mismatch(self):
        self.append(1)
        with sqlite3.connect(self.log_db) as connection:
            connection.execute("DROP TRIGGER log_leaves_no_update")
            connection.execute(
                "UPDATE log_leaves SET receipt_json = ? WHERE leaf_index = 0",
                ('{"forged":true}',),
            )
        with self.assertRaisesRegex(ValueError, "receipt/leaf hash mismatch"):
            self.checkpoint()

    def test_signed_checkpoints_are_stored_and_immutable(self):
        for number in range(1, 4):
            self.append(number)
        first = self.checkpoint()
        self.assertTrue(self.verify_checkpoint(first)["verified"])
        # The same signed tree head is reused; log history does not accumulate
        # mutable or duplicate checkpoint rows for an unchanged root.
        same = self.checkpoint(issued_at="2026-12-22T10:11:00Z")
        self.assertEqual(first, same)
        for number in range(4, 6):
            self.append(number)
        second = self.checkpoint()
        self.assertGreater(second["tree_size"], first["tree_size"])
        with sqlite3.connect(self.log_db) as connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE log_leaves SET receipt_json='{}' WHERE leaf_index=0")
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("DELETE FROM log_leaves WHERE leaf_index=0")
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("DELETE FROM log_checkpoints")

    def test_witness_accepts_growth_with_consistency_and_signs_statement(self):
        for number in range(1, 4):
            self.append(number)
        first = self.checkpoint()
        first_statement = witness_accept_checkpoint(
            self.witness_db,
            first,
            consistency_proof=None,
            trusted_log_public_keys={"log-prod-1": self.log_public},
            expected_log_id=first["log_id"],
            witness_key_id="witness-east-1",
            witness_private_key_pem=self.witness_private,
            observed_at="2026-12-22T10:20:00Z",
        )
        self.assertTrue(verify_witness_statement(
            first_statement, first,
            trusted_log_public_keys={"log-prod-1": self.log_public},
            trusted_witness_public_keys={"witness-east-1": self.witness_public},
            expected_log_id=first["log_id"],
        )["verified"])

        for number in range(4, 8):
            self.append(number)
        second = self.checkpoint()
        consistency = create_consistency_proof(self.log_db, first["tree_size"], second["tree_size"])
        second_statement = witness_accept_checkpoint(
            self.witness_db,
            second,
            consistency_proof=consistency,
            trusted_log_public_keys={"log-prod-1": self.log_public},
            expected_log_id=first["log_id"],
            witness_key_id="witness-east-1",
            witness_private_key_pem=self.witness_private,
            observed_at="2026-12-22T10:21:00Z",
        )
        self.assertTrue(verify_witness_statement(
            second_statement, second,
            trusted_log_public_keys={"log-prod-1": self.log_public},
            trusted_witness_public_keys={"witness-east-1": self.witness_public},
            expected_log_id=first["log_id"],
        )["verified"])
        # Idempotent receipt of the exact already-witnessed head is safe.
        repeated = witness_accept_checkpoint(
            self.witness_db, second, consistency_proof=None,
            trusted_log_public_keys={"log-prod-1": self.log_public},
            expected_log_id=first["log_id"], witness_key_id="witness-east-1",
            witness_private_key_pem=self.witness_private,
        )
        self.assertEqual(repeated, second_statement)

    def test_witness_refuses_rollback_missing_proof_and_fork(self):
        self.append(1)
        first = self.checkpoint()
        witness_accept_checkpoint(
            self.witness_db, first, consistency_proof=None,
            trusted_log_public_keys={"log-prod-1": self.log_public},
            expected_log_id=first["log_id"], witness_key_id="witness-east-1",
            witness_private_key_pem=self.witness_private,
        )
        self.append(2)
        second = self.checkpoint()
        with self.assertRaisesRegex(ValueError, "consistency proof is required"):
            witness_accept_checkpoint(
                self.witness_db, second, consistency_proof=None,
                trusted_log_public_keys={"log-prod-1": self.log_public},
                expected_log_id=first["log_id"], witness_key_id="witness-east-1",
                witness_private_key_pem=self.witness_private,
            )
        consistency = create_consistency_proof(self.log_db, first["tree_size"], second["tree_size"])
        consistency["new_root_hash"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "consistency proof is invalid"):
            witness_accept_checkpoint(
                self.witness_db, second, consistency_proof=consistency,
                trusted_log_public_keys={"log-prod-1": self.log_public},
                expected_log_id=first["log_id"], witness_key_id="witness-east-1",
                witness_private_key_pem=self.witness_private,
            )
        # Even a correctly signed older checkpoint must not roll the witness back.
        fork_payload = dict(first)
        fork_payload["root_hash"] = "f" * 64
        fork_payload.pop("signature")
        fork_payload["signature"] = __import__("base64").b64encode(
            serialization.load_pem_private_key(self.log_private, password=None).sign(
                _canonical_json_bytes(fork_payload)
            )
        ).decode("ascii")
        fork_payload["tree_size"] = 0
        fork_payload["root_hash"] = hashlib.sha256(b"").hexdigest()
        fork_payload.pop("signature")
        fork_payload["signature"] = __import__("base64").b64encode(
            serialization.load_pem_private_key(self.log_private, password=None).sign(
                _canonical_json_bytes(fork_payload)
            )
        ).decode("ascii")
        with self.assertRaisesRegex(ValueError, "smaller/rollback"):
            witness_accept_checkpoint(
                self.witness_db, fork_payload, consistency_proof=None,
                trusted_log_public_keys={"log-prod-1": self.log_public},
                expected_log_id=first["log_id"], witness_key_id="witness-east-1",
                witness_private_key_pem=self.witness_private,
            )

    def test_cli_verifies_inclusion_and_consistency_against_signed_checkpoints(self):
        for number in range(1, 4):
            self.append(number)
        old_checkpoint = self.checkpoint()
        for number in range(4, 7):
            self.append(number)
        new_checkpoint = self.checkpoint()
        inclusion = create_inclusion_proof(self.log_db, 2)
        consistency = create_consistency_proof(
            self.log_db, old_checkpoint["tree_size"], new_checkpoint["tree_size"],
        )
        public_key_path = self.root / "log-public.pem"
        public_key_path.write_bytes(self.log_public)
        verifier_key_path = self.root / "verifier-public.pem"
        verifier_key_path.write_bytes(self.verifier_public)
        inclusion_path = self.root / "inclusion.json"
        consistency_path = self.root / "consistency.json"
        old_path = self.root / "old-checkpoint.json"
        new_path = self.root / "new-checkpoint.json"
        inclusion_path.write_text(json.dumps(inclusion), encoding="utf-8")
        consistency_path.write_text(json.dumps(consistency), encoding="utf-8")
        old_path.write_text(json.dumps(old_checkpoint), encoding="utf-8")
        new_path.write_text(json.dumps(new_checkpoint), encoding="utf-8")
        inclusion_exit = verify_inclusion_main([
            "--proof", str(inclusion_path), "--checkpoint", str(new_path),
            "--expected-log-id", new_checkpoint["log_id"],
            "--expected-run-id", "run-0003",
            "--trusted-log-public-key", f"log-prod-1={public_key_path}",
            "--trusted-verifier-public-key", f"review-node-1={verifier_key_path}",
        ])
        consistency_exit = verify_consistency_main([
            "--proof", str(consistency_path), "--old-checkpoint", str(old_path),
            "--new-checkpoint", str(new_path), "--expected-log-id", new_checkpoint["log_id"],
            "--trusted-log-public-key", f"log-prod-1={public_key_path}",
        ])
        self.assertEqual(inclusion_exit, 0)
        self.assertEqual(consistency_exit, 0)

    def test_witness_detects_same_size_conflicting_root(self):
        self.append(1)
        checkpoint = self.checkpoint()
        statement = witness_accept_checkpoint(
            self.witness_db, checkpoint, consistency_proof=None,
            trusted_log_public_keys={"log-prod-1": self.log_public},
            expected_log_id=checkpoint["log_id"], witness_key_id="witness-east-1",
            witness_private_key_pem=self.witness_private,
        )
        fork_payload = {key: value for key, value in checkpoint.items() if key != "signature"}
        fork_payload["root_hash"] = "f" * 64
        fork_payload["signature"] = __import__("base64").b64encode(
            serialization.load_pem_private_key(self.log_private, password=None).sign(
                _canonical_json_bytes(fork_payload)
            )
        ).decode("ascii")
        with self.assertRaisesRegex(ValueError, "conflicting roots"):
            witness_accept_checkpoint(
                self.witness_db, fork_payload, consistency_proof=None,
                trusted_log_public_keys={"log-prod-1": self.log_public},
                expected_log_id=checkpoint["log_id"], witness_key_id="witness-east-1",
                witness_private_key_pem=self.witness_private,
            )
        self.assertTrue(statement["signature"])

    def test_symlink_database_path_is_rejected(self):
        target = self.root / "target.sqlite3"
        target.write_bytes(b"untouched")
        link = self.root / "linked.sqlite3"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        with self.assertRaisesRegex(ValueError, "must not be a symlink"):
            append_receipt(
                link, self.make_receipt(1),
                trusted_verifier_public_keys={"review-node-1": self.verifier_public},
                expected_run_id="run-0001",
            )
        self.assertEqual(target.read_bytes(), b"untouched")


if __name__ == "__main__":
    unittest.main()
