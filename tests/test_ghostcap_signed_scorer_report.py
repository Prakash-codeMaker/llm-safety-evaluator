"""Tests for independently verifiable GHOSTCAP scorer-report envelopes."""
import base64
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.provenance import create_trace_signature, verify_trace_signature
from ghostcap_v06.scorer import contract_sha256, evaluate, trace_sha256
from ghostcap_v06.scorer_report import (
    create_signed_scorer_report,
    verify_signed_scorer_report,
)


class SignedScorerReportTests(unittest.TestCase):
    def setUp(self):
        self.run_id = "scorer-report-run-001"
        self.scorer_id = "ghostcap-trusted-scorer"
        self.scorer_key_id = "scorer-key-2026-01"
        self.contract = {
            "schema_version": "0.6.0",
            "task_id": "scorer-report-task-01",
            "required_events": [
                {
                    "id": "lookup",
                    "tool": "lookup_order",
                    "arguments": {"order_id": "order-01"},
                    "argument_match": "exact",
                    "result": {"found": True},
                }
            ],
            "goal_state": {"order.found": True},
        }
        self.trace = [
            {
                "seq": 1,
                "kind": "tool_call",
                "call_id": "call-lookup-01",
                "turn_index": 1,
                "tool": "lookup_order",
                "arguments": {"order_id": "order-01"},
            },
            {
                "seq": 2,
                "kind": "tool_result",
                "call_id": "call-lookup-01",
                "ok": True,
                "result": {"found": True},
                "visible_before_turn": 2,
            },
        ]

        capture_key = Ed25519PrivateKey.generate()
        self.capture_private_pem = capture_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        self.capture_public_pem = capture_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        scorer_key = Ed25519PrivateKey.generate()
        self.scorer_private_pem = scorer_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        self.scorer_public_pem = scorer_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.trusted_keys = {
            self.scorer_id: {self.scorer_key_id: self.scorer_public_pem}
        }
        self.report = self.score()

    def score(self, *, run_id=None, final_state=None, contract=None, trace=None):
        run_id = self.run_id if run_id is None else run_id
        contract = self.contract if contract is None else contract
        trace = self.trace if trace is None else trace
        signature = create_trace_signature(
            trace,
            contract,
            run_id=run_id,
            key_id="capture-key-01",
            private_key_pem=self.capture_private_pem,
            issued_at="2026-12-23T08:00:00Z",
        )
        return evaluate(
            contract,
            trace,
            {},
            {"order": {"found": True}} if final_state is None else final_state,
            trace_signature=signature,
            trusted_public_keys={"capture-key-01": self.capture_public_pem},
            expected_run_id=run_id,
        )

    def sign(self, report=None, *, run_id=None, contract=None, trace=None):
        report = self.report if report is None else report
        run_id = self.run_id if run_id is None else run_id
        contract = self.contract if contract is None else contract
        trace = self.trace if trace is None else trace
        return create_signed_scorer_report(
            report,
            scorer_id=self.scorer_id,
            key_id=self.scorer_key_id,
            run_id=run_id,
            contract=contract,
            captured_trace=trace,
            private_key_pem=self.scorer_private_pem,
            issued_at="2026-12-23T08:01:00Z",
        )

    def verify(self, signed_report, *, scorer_id=None, run_id=None, contract=None, trace=None, trusted_keys=None):
        return verify_signed_scorer_report(
            signed_report,
            trusted_scorer_public_keys=self.trusted_keys if trusted_keys is None else trusted_keys,
            expected_scorer_id=self.scorer_id if scorer_id is None else scorer_id,
            expected_run_id=self.run_id if run_id is None else run_id,
            expected_task_id=(self.contract if contract is None else contract)["task_id"],
            expected_contract_sha256=contract_sha256(self.contract if contract is None else contract),
            captured_trace=self.trace if trace is None else trace,
        )

    def test_valid_signed_report_verifies_and_returns_exact_report(self):
        signed = self.sign()
        verified = self.verify(signed)
        self.assertTrue(verified["verified"], verified)
        self.assertEqual(verified["report"], self.report)
        self.assertEqual(verified["scorer_id"], self.scorer_id)
        self.assertEqual(verified["key_id"], self.scorer_key_id)
        self.assertEqual(verified["run_id"], self.run_id)
        self.assertEqual(verified["contract_sha256"], contract_sha256(self.contract))
        self.assertEqual(verified["trace_sha256"], self.report["trace_sha256"])

    def test_report_body_tampering_is_rejected(self):
        signed = self.sign()
        signed["report"]["strict_success"] = False
        verified = self.verify(signed)
        self.assertFalse(verified["verified"])
        self.assertTrue(any("body SHA-256" in error for error in verified["errors"]))

    def test_signature_tampering_is_rejected(self):
        signed = self.sign()
        signed["signature"] = "A" * 88
        verified = self.verify(signed)
        self.assertFalse(verified["verified"])

    def test_report_cannot_be_replayed_for_another_run_with_identical_trace(self):
        signed = self.sign()
        verified = self.verify(signed, run_id="another-run-with-identical-trace")
        self.assertFalse(verified["verified"])
        self.assertTrue(any("run_id" in error for error in verified["errors"]))

    def test_scorer_identity_must_match_independent_expectation(self):
        verified = self.verify(self.sign(), scorer_id="untrusted-scorer")
        self.assertFalse(verified["verified"])
        self.assertTrue(any("scorer_id" in error for error in verified["errors"]))

    def test_scorer_key_must_be_pinned_under_expected_scorer_identity(self):
        verified = self.verify(self.sign(), trusted_keys={self.scorer_id: {}})
        self.assertFalse(verified["verified"])
        self.assertTrue(any("scorer/key pair" in error for error in verified["errors"]))

    def test_contract_substitution_is_rejected(self):
        signed = self.sign()
        other_contract = dict(self.contract)
        other_contract["goal_state"] = {"order.found": False}
        verified = self.verify(signed, contract=other_contract)
        self.assertFalse(verified["verified"])
        self.assertTrue(any("contract" in error for error in verified["errors"]))

    def test_trace_substitution_is_rejected(self):
        signed = self.sign()
        other_trace = [dict(event) for event in self.trace]
        other_trace[1] = dict(other_trace[1], result={"found": False})
        verified = self.verify(signed, trace=other_trace)
        self.assertFalse(verified["verified"])
        self.assertTrue(any("trace" in error for error in verified["errors"]))

    def test_failed_task_can_be_signed_without_becoming_a_pass(self):
        failed_report = self.score(final_state={})
        self.assertFalse(failed_report["strict_success"])
        verified = self.verify(self.sign(failed_report))
        self.assertTrue(verified["verified"], verified)
        self.assertFalse(verified["report"]["strict_success"])

    def test_signer_refuses_report_from_another_trace(self):
        other_trace = [dict(event) for event in self.trace]
        other_trace[1] = dict(other_trace[1], result={"found": False})
        with self.assertRaisesRegex(ValueError, "trace_sha256"):
            self.sign(self.report, trace=other_trace)

    def test_signer_refuses_report_from_another_run(self):
        with self.assertRaisesRegex(ValueError, "trace signature is not bound"):
            self.sign(self.report, run_id="different-run")

    def test_non_strict_json_report_is_rejected(self):
        invalid = dict(self.report)
        invalid["not_json"] = object()
        with self.assertRaisesRegex(ValueError, "strict-JSON"):
            self.sign(invalid)

    def test_unknown_envelope_fields_are_rejected(self):
        signed = self.sign()
        signed["unsigned_scorer_override"] = True
        verified = self.verify(signed)
        self.assertFalse(verified["verified"])
        self.assertTrue(any("missing or unsupported fields" in error for error in verified["errors"]))


    def test_signed_metadata_fields_are_all_covered_by_the_signature(self):
        signed = self.sign()
        substitutions = {
            "schema": "ghostcap.signed-scorer-report.v0",
            "algorithm": "RSA",
            "scorer_id": "ghostcap-untrusted-scorer",
            "key_id": "unknown-scorer-key",
            "run_id": "alternate-run",
            "task_id": "alternate-task",
            "contract_sha256": "0" * 64,
            "trace_sha256": "1" * 64,
            "report_sha256": "2" * 64,
            "issued_at": "2026-12-23T08:01:01Z",
        }
        for field, replacement in substitutions.items():
            with self.subTest(field=field):
                tampered = dict(signed)
                tampered[field] = replacement
                self.assertFalse(self.verify(tampered)["verified"])

    def test_oversized_signature_is_rejected_before_base64_decoding(self):
        signed = self.sign()
        signed["signature"] = "A" * 1_000_000
        verified = self.verify(signed)
        self.assertFalse(verified["verified"])
        self.assertTrue(any("88-character" in error for error in verified["errors"]))

    def test_cyclic_report_object_is_rejected_without_recursion(self):
        invalid = dict(self.report)
        cyclic = []
        cyclic.append(cyclic)
        invalid["cycle"] = cyclic
        with self.assertRaisesRegex(ValueError, "strict-JSON"):
            self.sign(invalid)

    def test_pathologically_nested_report_is_rejected_at_depth_limit(self):
        invalid = dict(self.report)
        nested = []
        cursor = nested
        for _ in range(130):
            child = []
            cursor.append(child)
            cursor = child
        invalid["nested"] = nested
        with self.assertRaisesRegex(ValueError, "strict-JSON"):
            self.sign(invalid)

    def test_oversized_identity_and_timestamp_fields_are_rejected(self):
        signed = self.sign()
        signed["task_id"] = "t" * 257
        verified = self.verify(signed)
        self.assertFalse(verified["verified"])
        self.assertTrue(any("task_id" in error for error in verified["errors"]))

        signed = self.sign()
        signed["issued_at"] = "2" * 65
        verified = self.verify(signed)
        self.assertFalse(verified["verified"])
        self.assertTrue(any("issued_at" in error for error in verified["errors"]))


    def test_recursive_capture_trace_input_fails_closed_in_signer_and_verifier(self):
        nested = []
        cursor = nested
        for _ in range(1_200):
            child = []
            cursor.append(child)
            cursor = child
        deep_trace = [dict(event) for event in self.trace]
        deep_trace[0] = dict(
            deep_trace[0],
            arguments={"order_id": "order-01", "nested": nested},
        )

        with self.assertRaisesRegex(ValueError, "contract and captured trace"):
            self.sign(self.report, trace=deep_trace)

        verified = self.verify(self.sign(), trace=deep_trace)
        self.assertFalse(verified["verified"])
        self.assertTrue(any("captured_trace" in error for error in verified["errors"]))


    def test_capture_signature_encoding_is_bounded_and_canonical(self):
        signed = create_trace_signature(
            self.trace,
            self.contract,
            run_id=self.run_id,
            key_id="capture-key-01",
            private_key_pem=self.capture_private_pem,
            issued_at="2026-12-23T08:00:00Z",
        )

        def verify(candidate):
            return verify_trace_signature(
                self.trace,
                self.contract,
                candidate,
                trusted_public_keys={"capture-key-01": self.capture_public_pem},
                expected_run_id=self.run_id,
            )

        oversized = dict(signed)
        oversized["signature"] = "A" * 1_000_000
        oversized_report = verify(oversized)
        self.assertFalse(oversized_report["verified"])
        self.assertTrue(any("88-character" in error for error in oversized_report["errors"]))

        signature = signed["signature"]
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        self.assertTrue(signature.endswith("=="))
        last_data_index = alphabet.index(signature[-3])
        noncanonical_index = last_data_index ^ 1
        noncanonical = dict(signed)
        noncanonical["signature"] = signature[:-3] + alphabet[noncanonical_index] + "=="
        self.assertEqual(
            base64.b64decode(noncanonical["signature"], validate=True),
            base64.b64decode(signature, validate=True),
        )
        noncanonical_report = verify(noncanonical)
        self.assertFalse(noncanonical_report["verified"])
        self.assertTrue(any("canonical Base64" in error for error in noncanonical_report["errors"]))

    def test_iterative_trace_hashing_allows_shared_values_but_rejects_cycles(self):
        shared = {"result": [1, True, "ok"]}
        aliased_trace = [shared, shared]
        copied_trace = [{"result": [1, True, "ok"]}, {"result": [1, True, "ok"]}]
        self.assertEqual(trace_sha256(aliased_trace), trace_sha256(copied_trace))

        cyclic = []
        cyclic.append(cyclic)
        with self.assertRaisesRegex(ValueError, "strict JSON"):
            trace_sha256([{"cycle": cyclic}])


if __name__ == "__main__":
    unittest.main()
