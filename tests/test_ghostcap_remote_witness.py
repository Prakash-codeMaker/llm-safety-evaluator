"""Cryptographic and canonicalization tests for the remote GHOSTCAP witness client."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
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



class RealRekorEntryFixtureTests(unittest.TestCase):
    def test_verifies_real_historical_rekor_entry_and_merkle_proof(self) -> None:
        fixture_path = Path(__file__).parent / "fixtures" / "rekor_ghostcap_v4_anchor.json"
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        entry = fixture["entry"]
        body = json.loads(base64.b64decode(entry["body"], validate=True).decode("utf-8"))
        signature = body["spec"]["signature"]
        public_pem = base64.b64decode(
            signature["publicKey"]["content"], validate=True
        ).decode("ascii")
        self.assertTrue(public_pem.startswith("-----BEGIN PUBLIC KEY-----"))
        report = witness_client._verify_rekor_public_entry(
            fixture["entry_uuid"],
            entry,
            expected_checkpoint_hash=body["spec"]["data"]["hash"]["value"],
            expected_anchor_public_key_pem=public_pem,
            expected_anchor_signature_b64=signature["content"],
            expected_global_log_index=entry["logIndex"],
            expected_integrated_time=entry["integratedTime"],
        )
        self.assertTrue(report["signed_entry_timestamp_verified"])
        self.assertTrue(report["signed_checkpoint_verified"])
        self.assertTrue(report["merkle_inclusion_verified"])
        self.assertEqual(report["global_log_index"], 4663374352)
        self.assertEqual(report["tree_local_log_index"], entry["verification"]["inclusionProof"]["logIndex"])


class RekorV1VerificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.log_private_key = ec.generate_private_key(ec.SECP256R1())
        self.log_der = self.log_private_key.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.log_id = hashlib.sha256(self.log_der).hexdigest()
        self.anchor_private_key = ec.generate_private_key(ec.SECP256R1())
        self.anchor_public_pem = self.anchor_private_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")
        self.anchor_signature = base64.b64encode(
            self.anchor_private_key.sign(b"checkpoint", ec.ECDSA(hashes.SHA256()))
        ).decode("ascii")
        self.checkpoint_hash = "ab" * 32
        self.tree_id = 4550998590437189948
        self.integrated_time = 1798696849
        self.global_log_index = 12345
        self._make_entry()
        self.patches = (
            patch.object(
                witness_client,
                "REKOR_LOG_PUBLIC_KEY_DER_B64",
                base64.b64encode(self.log_der).decode("ascii"),
            ),
            patch.object(witness_client, "REKOR_LOG_ID_HEX", self.log_id),
        )
        for item in self.patches:
            item.start()
        self.addCleanup(self._stop_patches)

    def _stop_patches(self) -> None:
        for item in reversed(self.patches):
            item.stop()

    def _make_entry(self) -> None:
        body = {
            "apiVersion": "0.0.1",
            "kind": "hashedrekord",
            "spec": {
                "data": {
                    "hash": {"algorithm": "sha256", "value": self.checkpoint_hash}
                },
                "signature": {
                    "content": self.anchor_signature,
                    "publicKey": {
                        "content": base64.b64encode(
                            self.anchor_public_pem.encode("ascii")
                        ).decode("ascii")
                    },
                },
            },
        }
        body_bytes = witness_client._rekor_canonical_json(body)
        body_b64 = base64.b64encode(body_bytes).decode("ascii")
        leaf_hash = hashlib.sha256(b"\x00" + body_bytes).digest()
        self.entry_uuid = f"{self.tree_id:016x}{leaf_hash.hex()}"
        root_hash = leaf_hash
        root_b64 = base64.b64encode(root_hash).decode("ascii")

        note_lines = [
            f"{witness_client.REKOR_LOG_ORIGIN} - {self.tree_id}",
            "1",
            root_b64,
        ]
        note_payload = ("\n".join(note_lines) + "\n").encode("utf-8")
        key_hint = hashlib.sha256(self.log_der).digest()[:4]
        checkpoint_signature = self.log_private_key.sign(
            note_payload, ec.ECDSA(hashes.SHA256())
        )
        signed_note = (
            "\n".join(note_lines)
            + "\n\n— "
            + witness_client.REKOR_LOG_ORIGIN
            + " "
            + base64.b64encode(key_hint + checkpoint_signature).decode("ascii")
            + "\n"
        )

        unsigned_entry = {
            "body": body_b64,
            "integratedTime": self.integrated_time,
            "logID": self.log_id,
            "logIndex": self.global_log_index,
        }
        set_signature = self.log_private_key.sign(
            witness_client._rekor_canonical_json(unsigned_entry),
            ec.ECDSA(hashes.SHA256()),
        )
        self.entry = {
            **unsigned_entry,
            "verification": {
                "signedEntryTimestamp": base64.b64encode(set_signature).decode("ascii"),
                "inclusionProof": {
                    "checkpoint": signed_note,
                    "hashes": [],
                    "logIndex": 0,
                    "rootHash": root_hash.hex(),
                    "treeSize": 1,
                },
            },
        }

    def _verify(self, entry=None, entry_uuid=None):
        candidate = copy.deepcopy(self.entry if entry is None else entry)
        return witness_client._verify_rekor_public_entry(
            self.entry_uuid if entry_uuid is None else entry_uuid,
            candidate,
            expected_checkpoint_hash=self.checkpoint_hash,
            expected_anchor_public_key_pem=self.anchor_public_pem,
            expected_anchor_signature_b64=self.anchor_signature,
            expected_global_log_index=self.global_log_index,
            expected_integrated_time=self.integrated_time,
        )

    def test_verifies_set_signed_checkpoint_and_merkle_inclusion(self) -> None:
        report = self._verify()
        self.assertTrue(report["signed_entry_timestamp_verified"])
        self.assertTrue(report["signed_checkpoint_verified"])
        self.assertTrue(report["merkle_inclusion_verified"])
        self.assertEqual(report["tree_id"], self.tree_id)
        self.assertEqual(report["tree_local_log_index"], 0)
        self.assertEqual(report["global_log_index"], self.global_log_index)
        self.assertEqual(report["leaf_hash"], self.entry_uuid[16:])

    def test_verifies_multi_level_rfc6962_merkle_path(self) -> None:
        leaves = [
            hashlib.sha256(b"\x00" + f"leaf-{index}".encode()).digest()
            for index in range(7)
        ]

        def node(left: bytes, right: bytes) -> bytes:
            return hashlib.sha256(b"\x01" + left + right).digest()

        def tree_hash(items: list[bytes]) -> bytes:
            if len(items) == 1:
                return items[0]
            split = 1 << ((len(items) - 1).bit_length() - 1)
            return node(tree_hash(items[:split]), tree_hash(items[split:]))

        def audit_path(index: int, items: list[bytes]) -> list[bytes]:
            if len(items) == 1:
                return []
            split = 1 << ((len(items) - 1).bit_length() - 1)
            if index < split:
                return audit_path(index, items[:split]) + [tree_hash(items[split:])]
            return audit_path(index - split, items[split:]) + [tree_hash(items[:split])]

        index = 5
        root_hash = tree_hash(leaves)
        siblings = audit_path(index, leaves)
        tree_size = len(leaves)
        note_lines = [
            f"{witness_client.REKOR_LOG_ORIGIN} - {self.tree_id}",
            str(tree_size),
            base64.b64encode(root_hash).decode("ascii"),
        ]
        note_payload = ("\n".join(note_lines) + "\n").encode("utf-8")
        key_hint = hashlib.sha256(self.log_der).digest()[:4]
        signature = self.log_private_key.sign(note_payload, ec.ECDSA(hashes.SHA256()))
        checkpoint = (
            "\n".join(note_lines) + "\n\n— "
            + witness_client.REKOR_LOG_ORIGIN + " "
            + base64.b64encode(key_hint + signature).decode("ascii") + "\n"
        )
        proof = {
            "logIndex": index,
            "treeSize": tree_size,
            "rootHash": root_hash.hex(),
            "hashes": [item.hex() for item in siblings],
            "checkpoint": checkpoint,
        }
        body = f"leaf-{index}".encode()
        entry_uuid = f"{self.tree_id:016x}{leaves[index].hex()}"
        report = witness_client._verify_rekor_merkle_inclusion(
            entry_uuid,
            base64.b64encode(body).decode("ascii"),
            proof,
            log_der=self.log_der,
            log_key=self.log_private_key.public_key(),
        )
        self.assertEqual(report["tree_local_log_index"], index)
        self.assertEqual(report["tree_size"], tree_size)
        self.assertEqual(report["root_hash"], root_hash.hex())

    def test_rejects_modified_signed_entry_timestamp(self) -> None:
        entry = copy.deepcopy(self.entry)
        entry["verification"]["signedEntryTimestamp"] = base64.b64encode(
            b"not a valid ECDSA signature"
        ).decode("ascii")
        with self.assertRaisesRegex(RuntimeError, "signed-entry-timestamp"):
            self._verify(entry)

    def test_rejects_modified_merkle_path(self) -> None:
        entry = copy.deepcopy(self.entry)
        entry["verification"]["inclusionProof"]["hashes"] = ["00" * 32]
        with self.assertRaisesRegex(RuntimeError, "Merkle inclusion proof"):
            self._verify(entry)

    def test_rejects_modified_signed_checkpoint(self) -> None:
        entry = copy.deepcopy(self.entry)
        note = entry["verification"]["inclusionProof"]["checkpoint"]
        entry["verification"]["inclusionProof"]["checkpoint"] = note.replace(
            "rekor.sigstore.dev -", "rekor.sigstore.invalid -", 1
        )
        with self.assertRaisesRegex(RuntimeError, "checkpoint origin"):
            self._verify(entry)

    def test_rejects_entry_uuid_that_does_not_match_leaf(self) -> None:
        bad_uuid = self.entry_uuid[:-1] + (
            "0" if self.entry_uuid[-1] != "0" else "1"
        )
        with self.assertRaisesRegex(RuntimeError, "UUID leaf hash"):
            self._verify(entry_uuid=bad_uuid)

    def test_rejects_wrong_rekor_log_identity(self) -> None:
        entry = copy.deepcopy(self.entry)
        entry["logID"] = "00" * 32
        with self.assertRaisesRegex(RuntimeError, "log ID"):
            self._verify(entry)

    def test_rejects_wrong_hashedrekord_anchor_public_key(self) -> None:
        entry = copy.deepcopy(self.entry)
        body = json.loads(base64.b64decode(entry["body"]).decode("utf-8"))
        body["spec"]["signature"]["publicKey"]["content"] = base64.b64encode(
            b"-----BEGIN PRIVATE KEY-----\nNOT-A-PUBLIC-KEY\n"
        ).decode("ascii")
        entry["body"] = base64.b64encode(
            witness_client._rekor_canonical_json(body)
        ).decode("ascii")
        with self.assertRaisesRegex(RuntimeError, "public key differs"):
            self._verify(entry)


if __name__ == "__main__":
    unittest.main()
