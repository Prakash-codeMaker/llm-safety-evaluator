"""Ed25519 provenance-envelope and fail-closed evaluation tests."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06 import (
    OpenAIAgentsHooks,
    TraceRecorder,
    create_trace_signature,
    evaluate,
    verify_trace_signature,
)
from ghostcap_v06.cli import main


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "ghostcap_v06" / "examples"


def sample_contract():
    return {
        "schema_version": "0.6.0",
        "task_id": "signed-run-demo",
        "required_events": [{
            "id": "lookup",
            "tool": "lookup_record",
            "arguments": {"record_id": "A-17"},
            "result": {"success": True},
        }],
        "dependencies": [],
        "goal_state": {"done": True},
        "protected_state": {},
        "require_trace_signature": True,
    }


def sample_trace():
    return [
        {
            "seq": 1, "kind": "tool_call", "call_id": "call-1",
            "turn_index": 1, "tool": "lookup_record",
            "arguments": {"record_id": "A-17"},
        },
        {
            "seq": 2, "kind": "tool_result", "call_id": "call-1",
            "ok": True, "result": {"success": True},
            "visible_before_turn": 2,
        },
    ]


def pem_keypair():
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


class TraceProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.contract = sample_contract()
        self.trace = sample_trace()
        self.private_pem, self.public_pem = pem_keypair()
        self.public_keys = {"capture-prod-1": self.public_pem}
        self.signature = create_trace_signature(
            self.trace,
            self.contract,
            run_id="run-2026-12-21-0001",
            key_id="capture-prod-1",
            private_key_pem=self.private_pem,
            issued_at="2026-12-21T15:30:00Z",
        )

    def test_valid_signature_binds_trace_contract_and_expected_run(self):
        verified = verify_trace_signature(
            self.trace,
            self.contract,
            self.signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-2026-12-21-0001",
        )
        self.assertTrue(verified["verified"], verified)
        self.assertEqual(verified["key_id"], "capture-prod-1")

        report = evaluate(
            self.contract, self.trace, {}, {"done": True},
            trace_signature=self.signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-2026-12-21-0001",
        )
        self.assertTrue(report["trace_signature_verified"], report)
        self.assertTrue(report["trace_signature_satisfied"], report)
        self.assertTrue(report["strict_success"], report)

    def test_required_signature_missing_fails_closed(self):
        report = evaluate(self.contract, self.trace, {}, {"done": True})
        self.assertFalse(report["trace_signature_verified"])
        self.assertFalse(report["trace_signature_satisfied"])
        self.assertFalse(report["strict_success"])
        self.assertIn(
            "a detached trace signature envelope is required",
            report["trace_signature_errors"],
        )

    def test_trace_mutation_invalidates_signature(self):
        changed = [dict(event) for event in self.trace]
        changed[0]["arguments"] = {"record_id": "A-18"}
        report = evaluate(
            self.contract, changed, {}, {"done": True},
            trace_signature=self.signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-2026-12-21-0001",
        )
        self.assertFalse(report["trace_signature_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIn(
            "signed trace_sha256 does not match the supplied trace",
            report["trace_signature_errors"],
        )

    def test_contract_mutation_invalidates_signature(self):
        changed_contract = dict(self.contract)
        changed_contract["task_id"] = "different-task"
        report = evaluate(
            changed_contract, self.trace, {}, {"done": True},
            trace_signature=self.signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-2026-12-21-0001",
        )
        self.assertFalse(report["trace_signature_verified"])
        self.assertFalse(report["strict_success"])
        self.assertIn(
            "trace signature task_id does not match the contract",
            report["trace_signature_errors"],
        )

    def test_signature_replay_for_another_run_is_rejected(self):
        verified = verify_trace_signature(
            self.trace,
            self.contract,
            self.signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-2026-12-21-0002",
        )
        self.assertFalse(verified["verified"])
        self.assertIn(
            "trace signature run_id does not match the trusted expected_run_id",
            verified["errors"],
        )

    def test_missing_expected_run_id_fails_closed(self):
        verified = verify_trace_signature(
            self.trace,
            self.contract,
            self.signature,
            trusted_public_keys=self.public_keys,
            expected_run_id=None,
        )
        self.assertFalse(verified["verified"])
        self.assertIn(
            "expected_run_id must be supplied from the trusted run context",
            verified["errors"],
        )

    def test_oversized_expected_run_id_fails_closed(self):
        verified = verify_trace_signature(
            self.trace,
            self.contract,
            self.signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="r" * 257,
        )
        self.assertFalse(verified["verified"])
        self.assertIn("expected_run_id must be at most 256 characters", verified["errors"])

    def test_key_rotation_overlap_and_revocation_are_explicit(self):
        next_private, next_public = pem_keypair()
        next_signature = create_trace_signature(
            self.trace,
            self.contract,
            run_id="run-2026-12-21-0001",
            key_id="capture-prod-2",
            private_key_pem=next_private,
            issued_at="2026-12-22T09:00:00Z",
        )

        # During a planned rotation, the verifier can trust both the old and
        # new public keys while the signer moves to the new key ID.
        overlapping_keys = {
            "capture-prod-1": self.public_pem,
            "capture-prod-2": next_public,
        }
        old_during_overlap = verify_trace_signature(
            self.trace, self.contract, self.signature,
            trusted_public_keys=overlapping_keys,
            expected_run_id="run-2026-12-21-0001",
        )
        new_during_overlap = verify_trace_signature(
            self.trace, self.contract, next_signature,
            trusted_public_keys=overlapping_keys,
            expected_run_id="run-2026-12-21-0001",
        )
        self.assertTrue(old_during_overlap["verified"], old_during_overlap)
        self.assertTrue(new_during_overlap["verified"], new_during_overlap)

        # Revocation is enforced by removing the compromised/retired key ID
        # from the verifier's independently managed trust set.
        revoked_old_key = verify_trace_signature(
            self.trace, self.contract, self.signature,
            trusted_public_keys={"capture-prod-2": next_public},
            expected_run_id="run-2026-12-21-0001",
        )
        self.assertFalse(revoked_old_key["verified"])
        self.assertIn(
            "trace signature key_id is not present in trusted_public_keys",
            revoked_old_key["errors"],
        )
        still_trusted_new_key = verify_trace_signature(
            self.trace, self.contract, next_signature,
            trusted_public_keys={"capture-prod-2": next_public},
            expected_run_id="run-2026-12-21-0001",
        )
        self.assertTrue(still_trusted_new_key["verified"], still_trusted_new_key)

    def test_untrusted_or_wrong_public_key_is_rejected(self):
        _other_private, other_public = pem_keypair()
        unknown_key = verify_trace_signature(
            self.trace,
            self.contract,
            self.signature,
            trusted_public_keys={"different-key": other_public},
            expected_run_id="run-2026-12-21-0001",
        )
        self.assertFalse(unknown_key["verified"])
        self.assertIn(
            "trace signature key_id is not present in trusted_public_keys",
            unknown_key["errors"],
        )

        wrong_key = verify_trace_signature(
            self.trace,
            self.contract,
            self.signature,
            trusted_public_keys={"capture-prod-1": other_public},
            expected_run_id="run-2026-12-21-0001",
        )
        self.assertFalse(wrong_key["verified"])
        self.assertIn("Ed25519 signature verification failed", wrong_key["errors"])

    def test_signature_envelope_rejects_unknown_fields(self):
        changed = dict(self.signature)
        changed["untrusted_note"] = "not signed"
        verified = verify_trace_signature(
            self.trace,
            self.contract,
            changed,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-2026-12-21-0001",
        )
        self.assertFalse(verified["verified"])
        self.assertIn(
            "trace signature envelope has missing or unsupported fields",
            verified["errors"],
        )

    def test_signer_rejects_non_strict_contract_values(self):
        bad_contract = dict(self.contract)
        bad_contract["local_only"] = {1: "not a JSON object key"}
        with self.assertRaisesRegex(ValueError, "strict JSON"):
            create_trace_signature(
                self.trace, bad_contract, run_id="run-1",
                key_id="capture-prod-1", private_key_pem=self.private_pem,
            )

    def test_signer_rejects_empty_issue_timestamp(self):
        with self.assertRaisesRegex(ValueError, "issued_at"):
            create_trace_signature(
                self.trace, self.contract,
                run_id="run-empty-time",
                key_id="capture-prod-1",
                private_key_pem=self.private_pem,
                issued_at="",
            )

    def test_contract_signature_flag_must_be_boolean(self):
        bad_contract = dict(self.contract)
        bad_contract["require_trace_signature"] = "true"
        report = evaluate(bad_contract, self.trace, {}, {"done": True})
        self.assertFalse(report["contract_well_formed"])
        self.assertFalse(report["strict_success"])
        self.assertIn(
            "require_trace_signature must be a boolean",
            report["validation_errors"],
        )

    def test_openai_agents_adapter_forwards_signature_verification(self):
        recorder = TraceRecorder()
        recorder.begin_turn(1)
        recorder.record_tool_call(
            "call-1", "lookup_record", {"record_id": "A-17"}
        )
        recorder.record_tool_result(
            "call-1", ok=True, result={"success": True}
        )
        recorder.begin_turn(2, visible_call_ids=["call-1"])
        hooks = OpenAIAgentsHooks(recorder=recorder)

        report = hooks.evaluate(
            self.contract, {}, {"done": True},
            trace_signature=self.signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-2026-12-21-0001",
        )
        self.assertTrue(report["trace_signature_verified"], report)
        self.assertTrue(report["instrumentation_complete"], report)
        self.assertTrue(report["strict_success"], report)

    def test_cli_verifies_detached_signature_and_pinned_public_key(self):
        example_contract = json.loads(
            (EXAMPLES / "calendar_60m_contract.json").read_text(encoding="utf-8")
        )
        example_contract["require_trace_signature"] = True
        example_trace = json.loads(
            (EXAMPLES / "calendar_60m_trace_pass.json").read_text(encoding="utf-8")
        )
        private_pem, public_pem = pem_keypair()
        signature = create_trace_signature(
            example_trace, example_contract,
            run_id="cli-run-0001",
            key_id="capture-cli",
            private_key_pem=private_pem,
            issued_at="2026-12-21T15:30:00Z",
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            contract_path = root / "contract.json"
            signature_path = root / "trace-signature.json"
            public_key_path = root / "capture.pub.pem"
            report_path = root / "report.json"
            contract_path.write_text(json.dumps(example_contract), encoding="utf-8")
            signature_path.write_text(json.dumps(signature), encoding="utf-8")
            public_key_path.write_bytes(public_pem)

            args = [
                "--contract", str(contract_path),
                "--trace", str(EXAMPLES / "calendar_60m_trace_pass.json"),
                "--initial-state", str(EXAMPLES / "calendar_60m_initial_state.json"),
                "--final-state", str(EXAMPLES / "calendar_60m_final_state.json"),
                "--trace-signature", str(signature_path),
                "--trusted-public-key", f"capture-cli={public_key_path}",
                "--expected-run-id", "cli-run-0001",
                "--out", str(report_path),
            ]
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(args)
            self.assertEqual(exit_code, 0, stdout.getvalue())
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertTrue(report["trace_signature_verified"])
            self.assertTrue(report["strict_success"])

    def test_v2_signature_binds_initial_and_final_state_snapshots(self):
        contract = sample_contract()
        contract["require_state_commitment"] = True
        initial_state = {"done": False, "unscored_context": "initial"}
        final_state = {"done": True, "unscored_context": "signed-final"}
        evidence_context = {
            "initial_state": initial_state,
            "final_state": final_state,
        }
        signature = create_trace_signature(
            self.trace,
            contract,
            run_id="run-state-bound-0001",
            key_id="capture-prod-1",
            private_key_pem=self.private_pem,
            issued_at="2026-12-21T15:30:00Z",
            evidence_context=evidence_context,
        )

        verified = verify_trace_signature(
            self.trace,
            contract,
            signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-state-bound-0001",
            evidence_context=evidence_context,
        )
        self.assertTrue(verified["verified"], verified)
        self.assertEqual(signature["schema"], "ghostcap.evidence-signature.v2")

        report = evaluate(
            contract,
            self.trace,
            initial_state,
            final_state,
            trace_signature=signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-state-bound-0001",
        )
        self.assertTrue(report["trace_signature_verified"], report)
        self.assertTrue(report["strict_success"], report)

        tampered_final = {**final_state, "unscored_context": "attacker-edited"}
        tampered_context = {
            "initial_state": initial_state,
            "final_state": tampered_final,
        }
        tampered_verify = verify_trace_signature(
            self.trace,
            contract,
            signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-state-bound-0001",
            evidence_context=tampered_context,
        )
        self.assertFalse(tampered_verify["verified"])
        self.assertIn(
            "evidence_context SHA-256 does not match the signed state snapshots",
            tampered_verify["errors"],
        )

        tampered_report = evaluate(
            contract,
            self.trace,
            initial_state,
            tampered_final,
            trace_signature=signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-state-bound-0001",
        )
        self.assertFalse(tampered_report["trace_signature_verified"])
        self.assertFalse(tampered_report["strict_success"])

    def test_state_commitment_contract_rejects_legacy_v1_trace_signature(self):
        contract = sample_contract()
        contract["require_state_commitment"] = True
        verified = verify_trace_signature(
            self.trace,
            contract,
            self.signature,
            trusted_public_keys=self.public_keys,
            expected_run_id="run-2026-12-21-0001",
            evidence_context={"initial_state": {}, "final_state": {"done": True}},
        )
        self.assertFalse(verified["verified"])
        self.assertIn(
            "contract requires a v2 signature binding initial and final state snapshots",
            verified["errors"],
        )


if __name__ == "__main__":
    unittest.main()
