"""Offline tests for provider-attestation correlation and bundle attachment."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.external_attestations import create_external_attestation
from ghostcap_v06.provider_attestations import (
    append_provider_attestation_to_bundle,
    verify_provider_attestation_assurance,
)
from ghostcap_v06.scorer import contract_sha256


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


class ProviderAttestationTests(unittest.TestCase):
    def setUp(self):
        self.private_pem, self.public_pem = keypair()
        self.account_id = "acct_1234567890"
        self.refund_id = "re_123456789012"
        self.resource_id = "pi_123456789012"
        self.run_id = "stripe-refund-run-001"
        self.task_id = "stripe-refund-task-001"
        self.action_id = "stripe-refund-action-001"
        self.call_id = "stripe-tool-call-001"
        self.contract = {
            "task_id": self.task_id,
            "required_events": [{
                "id": "stripe-refund-event-001",
                "tool": "stripe_refund",
                "arguments": {
                    "resource_id": self.resource_id,
                    "amount_minor": 4250,
                    "currency": "inr",
                    "expected_resource_version": 0,
                },
                "argument_match": "exact",
                "alternatives": [],
            }],
            "required_backend_actions": [{
                "id": "required-refund-001",
                "event_id": "stripe-refund-event-001",
                "action_id": self.action_id,
                "principal_id": "finance-operator",
                "resource_id": self.resource_id,
                "policy_id": "refund-policy",
                "policy_version": "1",
                "amount_minor": 4250,
                "currency": "inr",
                "expected_resource_version": 0,
            }],
        }
        self.trace = [
            {
                "kind": "tool_call",
                "call_id": self.call_id,
                "tool": "stripe_refund",
                "arguments": dict(self.contract["required_events"][0]["arguments"]),
            },
            {
                "kind": "tool_result",
                "call_id": self.call_id,
                "ok": True,
                "result": {"_ghostcap_value": json.dumps({"refund_id": self.refund_id})},
            },
        ]
        evidence = {
            "provider": "stripe",
            "account_id": self.account_id,
            "refund_id": self.refund_id,
            "amount_minor": 4250,
            "currency": "inr",
            "charge_id": None,
            "payment_intent_id": self.resource_id,
            "status": "succeeded",
            "reason": "requested_by_customer",
            "created_unix": 1798020000,
            "created_at": "2026-12-23T10:00:00Z",
            "api_key_mode": "test",
            "tool_call_id": self.call_id,
            "contract_sha256": contract_sha256(self.contract),
        }
        self.package = create_external_attestation(
            evidence,
            issuer_id="stripe-auditor",
            key_id="stripe-auditor-key-1",
            source_system="stripe-connect:" + self.account_id,
            attestation_id="stripe-refund-" + self.refund_id,
            source_record_id=self.refund_id,
            run_id=self.run_id,
            task_id=self.task_id,
            action_id=self.action_id,
            source_timestamp=evidence["created_at"],
            source_timestamp_semantics="provider_record_time",
            outcome="succeeded",
            private_key_pem=self.private_pem,
            issued_at="2026-12-23T10:01:00Z",
        )
        self.trusted_keys = {
            "stripe-auditor": {"stripe-auditor-key-1": self.public_pem},
        }
        self.trusted_sources = {
            "stripe-auditor": {"stripe-connect:" + self.account_id},
        }

    def test_provider_record_is_signed_and_correlated_to_exact_contract_call(self):
        report = verify_provider_attestation_assurance(
            packages=[self.package],
            contract=self.contract,
            captured_trace=self.trace,
            expected_run_id=self.run_id,
            expected_task_id=self.task_id,
            trusted_issuer_public_keys=self.trusted_keys,
            trusted_source_systems=self.trusted_sources,
        )
        self.assertTrue(report["verified"], report)
        self.assertEqual(report["count"], 1)
        self.assertEqual(report["items"][0]["refund_id"], self.refund_id)
        self.assertEqual(report["items"][0]["outcome"], "succeeded")
        self.assertTrue(report["strict_success_unchanged"])

    def test_provider_attestation_rejects_wrong_call_amount_or_provider_record(self):
        wrong_amount = json.loads(json.dumps(self.package))
        wrong_amount["evidence"]["amount_minor"] = 4251
        wrong_call = json.loads(json.dumps(self.package))
        wrong_call["evidence"]["tool_call_id"] = "unobserved-call"
        wrong_record = json.loads(json.dumps(self.package))
        wrong_record["evidence"]["refund_id"] = "re_987654321098"

        for package in (wrong_amount, wrong_call, wrong_record):
            with self.subTest(package=package["evidence"]):
                report = verify_provider_attestation_assurance(
                    packages=[package],
                    contract=self.contract,
                    captured_trace=self.trace,
                    expected_run_id=self.run_id,
                    expected_task_id=self.task_id,
                    trusted_issuer_public_keys=self.trusted_keys,
                    trusted_source_systems=self.trusted_sources,
                )
                self.assertFalse(report["verified"])
                self.assertTrue(report["errors"])


    def test_duplicate_provider_refund_for_one_contract_action_is_rejected(self):
        duplicate = json.loads(json.dumps(self.package))
        duplicate["evidence"]["tool_call_id"] = "second-call"
        report = verify_provider_attestation_assurance(
            packages=[self.package, duplicate],
            contract=self.contract,
            captured_trace=self.trace + [
                {
                    "kind": "tool_call",
                    "call_id": "second-call",
                    "tool": "stripe_refund",
                    "arguments": dict(self.contract["required_events"][0]["arguments"]),
                },
                {
                    "kind": "tool_result",
                    "call_id": "second-call",
                    "ok": True,
                    "result": {"refund_id": self.refund_id},
                },
            ],
            expected_run_id=self.run_id,
            expected_task_id=self.task_id,
            trusted_issuer_public_keys=self.trusted_keys,
            trusted_source_systems=self.trusted_sources,
        )
        self.assertFalse(report["verified"])
        self.assertTrue(any("same contract action" in error for error in report["errors"]))

    def _write_bundle(self, root: Path):
        members = {
            "contract.json": self.contract,
            "trace.json": self.trace,
            "initial_state.json": {},
            "final_state.json": {},
            "trace_signature.json": {"schema": "placeholder"},
        }
        digests = {}
        for name, value in members.items():
            raw = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
            (root / name).write_bytes(raw)
            digests[name] = hashlib.sha256(raw).hexdigest()
        manifest = {
            "schema": "ghostcap.offline-evidence-bundle.v1",
            "task_id": self.task_id,
            "run_id": self.run_id,
            "files": digests,
        }
        (root / "manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )

    def test_attestation_is_appended_and_manifest_rehashed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "bundle"
            root.mkdir()
            self._write_bundle(root)
            package_path = Path(directory) / "provider-package.json"
            package_path.write_text(json.dumps(self.package), encoding="utf-8")

            output = append_provider_attestation_to_bundle(root, package_path)
            self.assertEqual(output, root / "provider_attestations.json")
            package_list = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(package_list, [self.package])

            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            expected = manifest["files"]["provider_attestations.json"]
            self.assertEqual(expected, hashlib.sha256(output.read_bytes()).hexdigest())

    def test_bundle_attach_rejects_package_for_another_run_or_unobserved_refund(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "bundle"
            root.mkdir()
            self._write_bundle(root)
            package_path = Path(directory) / "provider-package.json"
            package = json.loads(json.dumps(self.package))
            package["attestation"]["run_id"] = "another-run"
            package_path.write_text(json.dumps(package), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "does not match bundle evidence"):
                append_provider_attestation_to_bundle(root, package_path)
            self.assertFalse((root / "provider_attestations.json").exists())


if __name__ == "__main__":
    unittest.main()
