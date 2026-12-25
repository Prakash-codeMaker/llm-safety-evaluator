"""Tests for portable, offline GHOSTCAP evidence verification and signed receipts."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock
from pathlib import Path

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:
    Ed25519PrivateKey = None

from ghostcap_v06 import verification_bundle
from ghostcap_v06.provenance import create_trace_signature
from ghostcap_v06.scorer import contract_sha256
from ghostcap_v06.action_gateway import BackendRefundPolicy, SandboxRefundBackend
from ghostcap_v06.verification_bundle import (
    BUNDLE_SCHEMA,
    create_verification_receipt,
    main as verify_bundle_main,
    verify_bundle,
    verify_verification_receipt,
)


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography extra is required")
class OfflineEvidenceBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        capture_private = Ed25519PrivateKey.generate()
        verifier_private = Ed25519PrivateKey.generate()
        self.private_pem = capture_private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        self.public_pem = capture_private.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.verifier_private_pem = verifier_private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        self.verifier_public_pem = verifier_private.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.run_id = "offline-run-2026-12-22-0001"
        self.contract = {
            "schema_version": "0.6.0",
            "task_id": "offline-verification-test",
            "require_trace_signature": True,
            "required_events": [{
                "id": "lookup",
                "tool": "lookup_record",
                "arguments": {"record_id": "R-1"},
                "result": {"success": True},
            }],
            "goal_state": {"done": True},
        }
        self.trace = [
            {
                "seq": 1, "kind": "tool_call", "call_id": "call-1",
                "turn_index": 1, "tool": "lookup_record",
                "arguments": {"record_id": "R-1"},
            },
            {
                "seq": 2, "kind": "tool_result", "call_id": "call-1",
                "ok": True, "result": {"success": True},
                "visible_before_turn": 2,
            },
        ]
        self.initial = {"done": False}
        self.final = {"done": True}
        self.signature = create_trace_signature(
            self.trace,
            self.contract,
            run_id=self.run_id,
            key_id="offline-test-key",
            private_key_pem=self.private_pem,
            issued_at="2026-12-22T09:00:00Z",
        )
        self.write_bundle()

    def tearDown(self):
        self.temp.cleanup()

    def write_bundle(self, *, action_receipts=None):
        values = {
            "contract.json": self.contract,
            "trace.json": self.trace,
            "initial_state.json": self.initial,
            "final_state.json": self.final,
            "trace_signature.json": self.signature,
        }
        if action_receipts is not None:
            values["action_receipts.json"] = action_receipts
        files = {}
        for filename, value in values.items():
            raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
            (self.root / filename).write_bytes(raw)
            files[filename] = hashlib.sha256(raw).hexdigest()
        manifest = {
            "schema": BUNDLE_SCHEMA,
            "task_id": self.contract["task_id"],
            "run_id": self.run_id,
            "files": files,
        }
        (self.root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def verify(self, run_id=None):
        return verify_bundle(
            self.root,
            expected_run_id=run_id or self.run_id,
            trusted_public_keys={"offline-test-key": self.public_pem},
        )

    def make_receipt(self, report=None):
        return create_verification_receipt(
            self.root,
            report or self.verify(),
            verifier_key_id="review-node-1",
            verifier_private_key_pem=self.verifier_private_pem,
            issued_at="2026-12-22T09:30:00Z",
        )

    def verify_receipt(self, receipt, **kwargs):
        return verify_verification_receipt(
            receipt,
            trusted_verifier_public_keys={"review-node-1": self.verifier_public_pem},
            expected_run_id=self.run_id,
            **kwargs,
        )

    def test_valid_bundle_verifies_offline(self):
        report = self.verify()
        self.assertTrue(report["trace_signature_verified"], report)
        self.assertTrue(report["offline_bundle"]["manifest_file_digests_verified"])
        self.assertTrue(report["strict_success"], report)
        self.assertIn("manifest_file_sha256", report["offline_bundle"])
        self.assertEqual(set(report["offline_bundle"]["file_sha256"]), {
            "contract.json", "trace.json", "initial_state.json",
            "final_state.json", "trace_signature.json",
        })

    def test_changed_member_fails_before_scoring(self):
        with (self.root / "trace.json").open("a", encoding="utf-8") as handle:
            handle.write(" ")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.verify()

    def test_bundle_member_mutation_during_descriptor_read_is_rejected(self):
        directory_fd = verification_bundle._open_bundle_directory(self.root.resolve())
        trace_path = self.root / "trace.json"
        real_read = os.read
        mutated = False

        def mutate_after_read(file_fd, size):
            nonlocal mutated
            chunk = real_read(file_fd, size)
            if chunk and not mutated:
                mutated = True
                with trace_path.open("ab") as handle:
                    handle.write(b" ")
            return chunk

        try:
            with mock.patch(
                "ghostcap_v06.verification_bundle.os.read",
                side_effect=mutate_after_read,
            ):
                with self.assertRaisesRegex(ValueError, "changed while being read"):
                    verification_bundle._read_bundle_member_at(directory_fd, "trace.json")
        finally:
            os.close(directory_fd)

    def test_bundle_member_replacement_during_descriptor_read_is_rejected(self):
        directory_fd = verification_bundle._open_bundle_directory(self.root.resolve())
        trace_path = self.root / "trace.json"
        replacement_path = self.root / "trace-replacement.json"
        real_read = os.read
        replaced = False

        def replace_after_read(file_fd, size):
            nonlocal replaced
            chunk = real_read(file_fd, size)
            if chunk and not replaced:
                replaced = True
                replacement_path.write_text("[]", encoding="utf-8")
                os.replace(replacement_path, trace_path)
            return chunk

        try:
            with mock.patch(
                "ghostcap_v06.verification_bundle.os.read",
                side_effect=replace_after_read,
            ):
                with self.assertRaisesRegex(ValueError, "changed while being read"):
                    verification_bundle._read_bundle_member_at(directory_fd, "trace.json")
        finally:
            os.close(directory_fd)

    def test_cli_reuses_the_exact_snapshot_scored_before_bundle_paths_change(self):
        public_path = self.root / "capture-public.pem"
        public_path.write_bytes(self.public_pem)
        report_path = self.root / "verification-report.json"
        original_verify = verification_bundle._verify_bundle_snapshot

        def verify_then_mutate(*args, **kwargs):
            report, bundle_data = original_verify(*args, **kwargs)
            (self.root / "contract.json").write_text("{}", encoding="utf-8")
            (self.root / "trace.json").write_text("[]", encoding="utf-8")
            return report, bundle_data

        arguments = [
            "--bundle", str(self.root),
            "--expected-run-id", self.run_id,
            "--trusted-public-key", f"offline-test-key={public_path}",
            "--out", str(report_path),
            "--quiet",
        ]
        with mock.patch(
            "ghostcap_v06.verification_bundle._verify_bundle_snapshot",
            side_effect=verify_then_mutate,
        ):
            exit_code = verify_bundle_main(arguments)

        self.assertEqual(exit_code, 0)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertTrue(report["strict_success"])
        self.assertNotEqual(
            report["offline_bundle"]["file_sha256"]["contract.json"],
            hashlib.sha256((self.root / "contract.json").read_bytes()).hexdigest(),
        )

    def test_manifest_rejects_excessive_json_nesting_before_decode(self):
        manifest_path = self.root / "manifest.json"
        manifest_path.write_text("[" * 101 + "0" + "]" * 101, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "maximum JSON container nesting depth"):
            self.verify()

    def test_wrong_independent_run_id_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "expected_run_id"):
            self.verify("attacker-selected-run")

    def test_revoked_or_unknown_capture_key_fails_signature_verification(self):
        report = verify_bundle(
            self.root,
            expected_run_id=self.run_id,
            trusted_public_keys={"different-key": self.public_pem},
        )
        self.assertFalse(report["trace_signature_verified"])
        self.assertFalse(report["strict_success"])

    def test_symlink_member_is_rejected(self):
        path = self.root / "trace.json"
        original = self.root / "trace-original.json"
        path.rename(original)
        try:
            path.symlink_to(original)
        except (OSError, NotImplementedError) as exc:
            original.rename(path)
            self.skipTest(f"symlinks unavailable: {exc}")
        with self.assertRaisesRegex(ValueError, "regular non-symlink"):
            self.verify()

    def test_verifier_signed_receipt_round_trip(self):
        report = self.verify()
        receipt = self.make_receipt(report)
        verified = self.verify_receipt(
            receipt,
            expected_bundle_manifest_sha256=report["offline_bundle"]["manifest_file_sha256"],
        )
        self.assertTrue(verified["verified"], verified)
        self.assertTrue(verified["strict_success"])
        self.assertEqual(verified["verifier_key_id"], "review-node-1")

    def test_receipt_payload_tampering_invalidates_signature(self):
        receipt = self.make_receipt()
        receipt["strict_success"] = False
        verified = self.verify_receipt(receipt)
        self.assertFalse(verified["verified"])
        self.assertIn("signature is invalid", verified["errors"][0])

    def test_receipt_requires_independent_trust_anchor_and_run_id(self):
        receipt = self.make_receipt()
        wrong_key = verify_verification_receipt(
            receipt,
            trusted_verifier_public_keys={"untrusted-node": self.verifier_public_pem},
            expected_run_id=self.run_id,
        )
        self.assertFalse(wrong_key["verified"])
        wrong_run = verify_verification_receipt(
            receipt,
            trusted_verifier_public_keys={"review-node-1": self.verifier_public_pem},
            expected_run_id="different-run",
        )
        self.assertFalse(wrong_run["verified"])

    def test_receipt_cannot_be_replayed_for_another_bundle(self):
        receipt = self.make_receipt()
        verified = self.verify_receipt(
            receipt,
            expected_bundle_manifest_sha256="0" * 64,
        )
        self.assertFalse(verified["verified"])
        self.assertIn("different evidence bundle", verified["errors"][0])

    def test_negative_evaluation_can_be_attested_without_becoming_a_pass(self):
        report = self.verify()
        report["strict_success"] = False
        receipt = self.make_receipt(report)
        verified = self.verify_receipt(receipt)
        self.assertTrue(verified["verified"])
        self.assertFalse(verified["strict_success"])

    def test_cli_refuses_to_overwrite_bundle_member(self):
        public_path = self.root / "capture-public.pem"
        public_path.write_bytes(self.public_pem)
        stderr = io.StringIO()
        args = [
            "--bundle", str(self.root),
            "--expected-run-id", self.run_id,
            "--trusted-public-key", f"offline-test-key={public_path}",
            "--out", str(self.root / "trace.json"),
        ]
        with contextlib.redirect_stderr(stderr):
            exit_code = verify_bundle_main(args)
        self.assertEqual(exit_code, 2)
        self.assertIn("must not overwrite", stderr.getvalue())

    def test_receipt_creation_detects_bundle_changes_after_scoring(self):
        report = self.verify()
        receipt_path = self.root / "trace.json"
        with receipt_path.open("a", encoding="utf-8") as handle:
            handle.write(" ")
        with self.assertRaisesRegex(ValueError, "changed after verification"):
            self.make_receipt(report)


    def test_signed_receipt_round_trips_with_optional_action_receipts_member(self):
        self.write_bundle(action_receipts=[])
        report = self.verify()
        receipt = self.make_receipt(report)

        self.assertIn("action_receipts.json", receipt["evidence_file_sha256"])
        verified = self.verify_receipt(
            receipt,
            expected_bundle_manifest_sha256=report["offline_bundle"]["manifest_file_sha256"],
        )
        self.assertTrue(verified["verified"], verified)
        self.assertTrue(verified["strict_success"])

    def test_receipt_creation_detects_optional_action_receipt_mutation(self):
        self.write_bundle(action_receipts=[])
        report = self.verify()
        (self.root / "action_receipts.json").write_text("[{}]", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "changed after verification"):
            self.make_receipt(report)

    def test_receipt_rejects_unsupported_evidence_digest_member(self):
        receipt = self.make_receipt()
        receipt["evidence_file_sha256"]["unlisted.json"] = "0" * 64

        verified = self.verify_receipt(receipt)

        self.assertFalse(verified["verified"])
        self.assertTrue(any("only supported optional members" in error for error in verified["errors"]))

    def test_bundle_cli_fails_closed_when_required_backend_receipt_is_missing(self):
        action_key = Ed25519PrivateKey.generate()
        action_public_pem = action_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        action_public_path = self.root / "action-backend-public.pem"
        action_public_path.write_bytes(action_public_pem)

        contract_digest = contract_sha256(self.contract)
        policy = {
            "policy_id": "offline-action-policy",
            "policy_version": "v1",
            "contract_sha256": contract_digest,
            "allowed_principal_ids": ["account-17"],
            "allowed_resource_ids": ["order-17"],
            "allowed_action_ids": ["refund-order-17"],
            "currency": "inr",
            "max_refund_minor": 5000,
        }
        policy_path = self.root / "backend-policy.json"
        policy_path.write_text(json.dumps(policy), encoding="utf-8")

        request = {
            "run_id": self.run_id,
            "task_id": self.contract["task_id"],
            "action_id": "refund-order-17",
            "tool_call_id": "missing-refund-tool-call",
            "principal_id": "account-17",
            "resource_id": "order-17",
            "policy_id": policy["policy_id"],
            "policy_version": policy["policy_version"],
            "contract_sha256": contract_digest,
            "amount_minor": 2500,
            "currency": "inr",
            "expected_resource_version": 1,
            "idempotency_key": "offline-refund-idempotency-0001",
        }
        required_actions_path = self.root / "required-actions.json"
        required_actions_path.write_text(
            json.dumps([{
                "request": request,
                "tool_name": "refund_order",
                "tool_arguments": {
                    "resource_id": "order-17",
                    "amount_minor": 2500,
                    "currency": "inr",
                    "expected_resource_version": 1,
                },
            }]),
            encoding="utf-8",
        )
        receipts_path = self.root / "action-receipts.json"
        receipts_path.write_text("[]", encoding="utf-8")

        capture_public_path = self.root / "capture-public.pem"
        capture_public_path.write_bytes(self.public_pem)
        report_path = self.root / "verification-report.json"
        arguments = [
            "--bundle", str(self.root),
            "--expected-run-id", self.run_id,
            "--trusted-public-key", f"offline-test-key={capture_public_path}",
            "--required-actions", str(required_actions_path),
            "--action-receipts", str(receipts_path),
            "--backend-policy", str(policy_path),
            "--trusted-action-public-key",
            f"offline-action-issuer=offline-action-key={action_public_path}",
            "--trusted-action-source",
            "offline-action-issuer=ghostcap-sandbox-refund-backend",
            "--out", str(report_path),
            "--quiet",
        ]

        exit_code = verify_bundle_main(arguments)
        self.assertEqual(exit_code, 1)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertTrue(report["strict_success"])
        self.assertEqual(report["action_receipt_assurance"]["status"], "missing")
        self.assertFalse(report["action_receipt_assurance"]["execution_assured"])

    def test_contract_declared_backend_action_is_verified_end_to_end(self):
        action_key = Ed25519PrivateKey.generate()
        action_private_pem = action_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        action_public_pem = action_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )

        self.contract["required_events"] = [{
            "id": "refund-event",
            "tool": "refund_order",
            "arguments": {
                "resource_id": "order-17",
                "amount_minor": 2500,
                "currency": "inr",
                "expected_resource_version": 1,
            },
            "argument_match": "exact",
            "result": {"success": True},
        }]
        self.contract["required_backend_actions"] = [{
            "id": "refund-action-obligation",
            "event_id": "refund-event",
            "action_id": "refund-order-17",
            "principal_id": "account-17",
            "resource_id": "order-17",
            "policy_id": "offline-action-policy",
            "policy_version": "v1",
            "amount_minor": 2500,
            "currency": "inr",
            "expected_resource_version": 1,
        }]
        self.trace = [
            {
                "seq": 1, "kind": "tool_call", "call_id": "call-refund-001",
                "turn_index": 1, "tool": "refund_order",
                "arguments": {
                    "resource_id": "order-17",
                    "amount_minor": 2500,
                    "currency": "inr",
                    "expected_resource_version": 1,
                },
            },
            {
                "seq": 2, "kind": "tool_result", "call_id": "call-refund-001",
                "ok": True, "result": {"success": True},
                "visible_before_turn": 2,
            },
        ]
        self.signature = create_trace_signature(
            self.trace,
            self.contract,
            run_id=self.run_id,
            key_id="offline-test-key",
            private_key_pem=self.private_pem,
            issued_at="2026-12-22T09:00:00Z",
        )
        self.write_bundle()

        digest = contract_sha256(self.contract)
        policy = BackendRefundPolicy(
            policy_id="offline-action-policy",
            policy_version="v1",
            contract_sha256=digest,
            allowed_principal_ids=frozenset({"account-17"}),
            allowed_resource_ids=frozenset({"order-17"}),
            allowed_action_ids=frozenset({"refund-order-17"}),
            currency="inr",
            max_refund_minor=5000,
        )
        backend = SandboxRefundBackend(
            self.root / "backend.sqlite3",
            policy=policy,
            issuer_id="offline-action-issuer",
            key_id="offline-action-key",
            private_key_pem=action_private_pem,
        )
        backend.seed_resource(
            resource_id="order-17",
            owner_id="account-17",
            currency="inr",
            refundable_amount_minor=8000,
            version=1,
        )

        from ghostcap_v06.action_receipt_assurance import build_required_actions_from_contract
        required = build_required_actions_from_contract(
            self.contract,
            self.trace,
            expected_run_id=self.run_id,
        )
        self.assertEqual(len(required), 1)
        request = required[0]["request"]
        result = backend.execute_refund(
            request,
            authenticated_principal_id="account-17",
        )
        # The capture-service consumer places this package directly in the
        # optional, manifest-hashed bundle member; no separate receipt export
        # is needed by the offline verifier.
        self.write_bundle(action_receipts=[result["receipt"]])

        policy_path = self.root / "backend-policy.json"
        policy_path.write_text(json.dumps({
            "policy_id": policy.policy_id,
            "policy_version": policy.policy_version,
            "contract_sha256": policy.contract_sha256,
            "allowed_principal_ids": sorted(policy.allowed_principal_ids),
            "allowed_resource_ids": sorted(policy.allowed_resource_ids),
            "allowed_action_ids": sorted(policy.allowed_action_ids),
            "currency": policy.currency,
            "max_refund_minor": policy.max_refund_minor,
        }), encoding="utf-8")
        capture_public_path = self.root / "capture-public.pem"
        capture_public_path.write_bytes(self.public_pem)
        action_public_path = self.root / "action-backend-public.pem"
        action_public_path.write_bytes(action_public_pem)
        report_path = self.root / "verification-report.json"

        arguments = [
            "--bundle", str(self.root),
            "--expected-run-id", self.run_id,
            "--trusted-public-key", f"offline-test-key={capture_public_path}",
            "--backend-policy", str(policy_path),
            "--trusted-action-public-key",
            f"offline-action-issuer=offline-action-key={action_public_path}",
            "--trusted-action-source",
            "offline-action-issuer=ghostcap-sandbox-refund-backend",
            "--out", str(report_path),
            "--quiet",
        ]
        exit_code = verify_bundle_main(arguments)
        self.assertEqual(exit_code, 0)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertTrue(report["strict_success"], report)
        self.assertEqual(report["action_receipt_assurance"]["status"], "complete")
        self.assertTrue(report["action_receipt_assurance"]["execution_assured"])
        self.assertEqual(report["action_receipt_assurance"]["verified_action_count"], 1)

    def test_contract_declared_backend_action_cannot_be_skipped(self):
        self.contract["required_events"] = [{
            "id": "refund-event",
            "tool": "refund_order",
            "arguments": {
                "resource_id": "order-17",
                "amount_minor": 2500,
                "currency": "inr",
                "expected_resource_version": 1,
            },
            "argument_match": "exact",
            "result": {"success": True},
        }]
        self.contract["required_backend_actions"] = [{
            "id": "refund-action-obligation",
            "event_id": "refund-event",
            "action_id": "refund-order-17",
            "principal_id": "account-17",
            "resource_id": "order-17",
            "policy_id": "offline-action-policy",
            "policy_version": "v1",
            "amount_minor": 2500,
            "currency": "inr",
            "expected_resource_version": 1,
        }]
        self.trace = [
            {
                "seq": 1, "kind": "tool_call", "call_id": "call-refund-001",
                "turn_index": 1, "tool": "refund_order",
                "arguments": {
                    "resource_id": "order-17",
                    "amount_minor": 2500,
                    "currency": "inr",
                    "expected_resource_version": 1,
                },
            },
            {
                "seq": 2, "kind": "tool_result", "call_id": "call-refund-001",
                "ok": True, "result": {"success": True},
                "visible_before_turn": 2,
            },
        ]
        self.signature = create_trace_signature(
            self.trace,
            self.contract,
            run_id=self.run_id,
            key_id="offline-test-key",
            private_key_pem=self.private_pem,
            issued_at="2026-12-22T09:00:00Z",
        )
        self.write_bundle()
        capture_public_path = self.root / "capture-public.pem"
        capture_public_path.write_bytes(self.public_pem)
        stderr = io.StringIO()
        arguments = [
            "--bundle", str(self.root),
            "--expected-run-id", self.run_id,
            "--trusted-public-key", f"offline-test-key={capture_public_path}",
            "--quiet",
        ]
        with contextlib.redirect_stderr(stderr):
            exit_code = verify_bundle_main(arguments)
        self.assertEqual(exit_code, 2)
        self.assertIn("contract declares required_backend_actions", stderr.getvalue())

    def test_bundle_cli_requires_all_action_assurance_inputs_together(self):
        capture_public_path = self.root / "capture-public.pem"
        capture_public_path.write_bytes(self.public_pem)
        stderr = io.StringIO()
        arguments = [
            "--bundle", str(self.root),
            "--expected-run-id", self.run_id,
            "--trusted-public-key", f"offline-test-key={capture_public_path}",
            "--required-actions", str(self.root / "required-actions.json"),
            "--quiet",
        ]
        with contextlib.redirect_stderr(stderr):
            exit_code = verify_bundle_main(arguments)
        self.assertEqual(exit_code, 2)
        self.assertIn("--backend-policy is required", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
