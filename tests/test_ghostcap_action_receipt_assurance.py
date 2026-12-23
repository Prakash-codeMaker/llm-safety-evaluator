
"""Correlate verified backend receipts with GHOSTCAP captured tool-call evidence."""
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.action_gateway import BackendRefundPolicy, SandboxRefundBackend
from ghostcap_v06.action_receipt_assurance import (
    attach_action_receipt_assurance,
    verify_action_receipt_assurance,
)
from ghostcap_v06.provenance import create_trace_signature
from ghostcap_v06.scorer import contract_sha256, evaluate, trace_sha256
from ghostcap_v06.scorer_report import create_signed_scorer_report


class ActionReceiptAssuranceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        private = Ed25519PrivateKey.generate()
        self.private_pem = private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        self.public_pem = private.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.contract = {
            "schema_version": "0.6.0",
            "task_id": "refund-order-17",
            "required_events": [
                {
                    "id": "refund",
                    "tool": "refund_order",
                    "arguments": {
                        "resource_id": "order-17",
                        "amount_minor": 2500,
                        "currency": "inr",
                        "expected_resource_version": 1,
                    },
                    "argument_match": "exact",
                    "result": {"success": True},
                }
            ],
            "goal_state": {"refund.completed": True},
        }
        self.contract_digest = contract_sha256(self.contract)

        capture_private = Ed25519PrivateKey.generate()
        self.capture_private_pem = capture_private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        self.capture_public_pem = capture_private.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )

        scorer_private = Ed25519PrivateKey.generate()
        self.scorer_private_pem = scorer_private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        self.scorer_public_pem = scorer_private.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.scorer_id = "ghostcap-action-assurance-scorer"
        self.scorer_key_id = "action-assurance-scorer-key-01"
        self.trusted_scorer_keys = {
            self.scorer_id: {self.scorer_key_id: self.scorer_public_pem}
        }

        self.policy = BackendRefundPolicy(
            policy_id="receipt-assurance-policy",
            policy_version="v1",
            contract_sha256=self.contract_digest,
            allowed_principal_ids=frozenset({"account-17"}),
            allowed_resource_ids=frozenset({"order-17"}),
            allowed_action_ids=frozenset({"refund-order-17"}),
            currency="inr",
            max_refund_minor=5000,
        )
        self.backend = SandboxRefundBackend(
            Path(self.temp.name) / "assurance.sqlite3",
            policy=self.policy,
            issuer_id="assurance-backend",
            key_id="assurance-key-1",
            private_key_pem=self.private_pem,
        )
        self.backend.seed_resource(
            resource_id="order-17",
            owner_id="account-17",
            currency="inr",
            refundable_amount_minor=9000,
            version=1,
        )
        self.trusted_keys = {
            "assurance-backend": {"assurance-key-1": self.public_pem}
        }
        self.trusted_sources = {
            "assurance-backend": {"ghostcap-sandbox-refund-backend"}
        }

    def request(self, *, call_id="call-assurance-001", amount=2500, version=1, key="assurance-idempotency-0001"):
        return {
            "run_id": "run-assurance-001",
            "task_id": "refund-order-17",
            "action_id": "refund-order-17",
            "tool_call_id": call_id,
            "principal_id": "account-17",
            "resource_id": "order-17",
            "policy_id": self.policy.policy_id,
            "policy_version": self.policy.policy_version,
            "contract_sha256": self.policy.contract_sha256,
            "amount_minor": amount,
            "currency": "inr",
            "expected_resource_version": version,
            "idempotency_key": key,
        }

    def execute(self, request):
        return self.backend.execute_refund(
            request,
            authenticated_principal_id="account-17",
        )["receipt"]

    def required(self, request):
        return [{
            "request": request,
            "tool_name": "refund_order",
            "tool_arguments": {
                "resource_id": request["resource_id"],
                "amount_minor": request["amount_minor"],
                "currency": request["currency"],
                "expected_resource_version": request["expected_resource_version"],
            },
        }]

    def trace(self, request, *, ok=True, arguments=None, tool="refund_order"):
        return [
            {
                "seq": 1,
                "kind": "tool_call",
                "call_id": request["tool_call_id"],
                "turn_index": 1,
                "tool": tool,
                "arguments": arguments if arguments is not None else {
                    "resource_id": request["resource_id"],
                    "amount_minor": request["amount_minor"],
                    "currency": request["currency"],
                    "expected_resource_version": request["expected_resource_version"],
                },
            },
            {
                "seq": 2,
                "kind": "tool_result",
                "call_id": request["tool_call_id"],
                "ok": ok,
                "result": {"success": ok},
                "visible_before_turn": None,
            },
        ]

    def score_report(self, captured_trace, *, final_state=None, contract=None, run_id="run-assurance-001"):
        contract = self.contract if contract is None else contract
        signature = create_trace_signature(
            captured_trace,
            contract,
            run_id=run_id,
            key_id="capture-assurance-key",
            private_key_pem=self.capture_private_pem,
        )
        if final_state is None:
            final_state = {"refund": {"completed": True}}
        return evaluate(
            contract,
            captured_trace,
            {},
            final_state,
            trace_signature=signature,
            trusted_public_keys={"capture-assurance-key": self.capture_public_pem},
            expected_run_id=run_id,
        )

    def verify(
        self, request, receipt, *, trace=None, receipts=None,
        verification_report=None, signed_scorer_report=None,
    ):
        captured_trace = self.trace(request) if trace is None else trace
        if verification_report is None:
            verification_report = self.score_report(captured_trace)
        if signed_scorer_report is None:
            signed_scorer_report = create_signed_scorer_report(
                verification_report,
                scorer_id=self.scorer_id,
                key_id=self.scorer_key_id,
                run_id="run-assurance-001",
                contract=self.contract,
                captured_trace=captured_trace,
                private_key_pem=self.scorer_private_pem,
            )
        return verify_action_receipt_assurance(
            verification_report=verification_report,
            signed_scorer_report=signed_scorer_report,
            trusted_scorer_public_keys=self.trusted_scorer_keys,
            expected_scorer_id=self.scorer_id,
            captured_trace=captured_trace,
            required_actions=self.required(request),
            receipt_packages=[receipt] if receipts is None else receipts,
            expected_run_id="run-assurance-001",
            expected_task_id="refund-order-17",
            expected_contract_sha256=self.policy.contract_sha256,
            expected_policy=self.policy,
            trusted_issuer_public_keys=self.trusted_keys,
            trusted_source_systems=self.trusted_sources,
        )

    def test_valid_receipt_is_bound_to_exact_captured_call_and_successful_result(self):
        request = self.request()
        receipt = self.execute(request)
        report = self.verify(request, receipt)
        self.assertEqual(report["status"], "complete", report)
        self.assertTrue(report["execution_assured"], report)
        self.assertTrue(report["scorer_report_signature_verified"])
        self.assertEqual(report["scorer_id"], self.scorer_id)
        self.assertEqual(report["scorer_key_id"], self.scorer_key_id)
        self.assertEqual(report["verified_action_count"], 1)
        self.assertEqual(report["actions"][0]["tool_call_id"], request["tool_call_id"])
        self.assertEqual(report["actions"][0]["transaction_id"], receipt["evidence"]["transaction_id"])

    def test_missing_required_receipt_fails_execution_assurance_closed(self):
        request = self.request()
        report = self.verify(request, None, receipts=[])
        self.assertEqual(report["status"], "missing")
        self.assertFalse(report["execution_assured"])
        self.assertEqual(report["missing_actions"], [{
            "action_id": "refund-order-17",
            "tool_call_id": "call-assurance-001",
        }])

    def test_receipt_cannot_be_reused_for_another_tool_call_id(self):
        original_request = self.request()
        receipt = self.execute(original_request)
        alternate = self.request(
            call_id="call-assurance-002",
            key="assurance-idempotency-0002",
        )
        report = self.verify(alternate, receipt, trace=self.trace(alternate))
        self.assertEqual(report["status"], "invalid")
        self.assertEqual(report["unclaimed_receipt_count"], 1)
        self.assertFalse(report["execution_assured"])

    def test_captured_tool_arguments_must_match_expected_action_request(self):
        request = self.request()
        receipt = self.execute(request)
        changed_trace = self.trace(
            request,
            arguments={
                "resource_id": "order-17",
                "amount_minor": 1,
                "currency": "inr",
                "expected_resource_version": 1,
            },
        )
        report = self.verify(request, receipt, trace=changed_trace)
        self.assertEqual(report["status"], "invalid")
        self.assertIn(
            "captured tool arguments do not match the independently expected arguments",
            report["invalid_actions"][0]["errors"],
        )

    def test_captured_tool_name_must_match_required_action(self):
        request = self.request()
        receipt = self.execute(request)
        report = self.verify(request, receipt, trace=self.trace(request, tool="delete_account"))
        self.assertEqual(report["status"], "invalid")
        self.assertFalse(report["execution_assured"])

    def test_captured_tool_result_must_be_explicitly_successful(self):
        request = self.request()
        receipt = self.execute(request)
        report = self.verify(request, receipt, trace=self.trace(request, ok=False))
        self.assertEqual(report["status"], "invalid")
        self.assertIn(
            "captured tool result is not explicitly successful",
            report["invalid_actions"][0]["errors"],
        )

    def test_duplicate_receipts_for_one_required_action_are_rejected(self):
        request = self.request()
        receipt = self.execute(request)
        report = self.verify(request, receipt, receipts=[receipt, receipt])
        self.assertEqual(report["status"], "invalid")
        self.assertEqual(report["duplicate_receipt_count"], 1)

    def test_receipt_for_unconfigured_action_is_not_ignored(self):
        original_request = self.request()
        original_receipt = self.execute(original_request)
        second_request = self.request(
            call_id="call-assurance-002",
            version=2,
            key="assurance-idempotency-0002",
        )
        second_receipt = self.execute(second_request)
        report = self.verify(
            original_request,
            original_receipt,
            receipts=[original_receipt, second_receipt],
        )
        self.assertEqual(report["status"], "invalid")
        self.assertEqual(report["unclaimed_receipt_count"], 1)

    def test_attach_helper_preserves_task_strict_success(self):
        request = self.request()
        receipt = self.execute(request)
        captured_trace = self.trace(request)
        original = self.score_report(captured_trace)
        augmented = attach_action_receipt_assurance(
            original,
            signed_scorer_report=create_signed_scorer_report(
                original,
                scorer_id=self.scorer_id,
                key_id=self.scorer_key_id,
                run_id="run-assurance-001",
                contract=self.contract,
                captured_trace=captured_trace,
                private_key_pem=self.scorer_private_pem,
            ),
            trusted_scorer_public_keys=self.trusted_scorer_keys,
            expected_scorer_id=self.scorer_id,
            captured_trace=captured_trace,
            required_actions=self.required(request),
            receipt_packages=[receipt],
            expected_run_id="run-assurance-001",
            expected_task_id="refund-order-17",
            expected_contract_sha256=self.policy.contract_sha256,
            expected_policy=self.policy,
            trusted_issuer_public_keys=self.trusted_keys,
            trusted_source_systems=self.trusted_sources,
        )
        self.assertTrue(augmented["strict_success"], augmented)
        self.assertTrue(augmented["action_receipt_assurance"]["execution_assured"], augmented["action_receipt_assurance"])
        self.assertNotIn("action_receipt_assurance", original)

    def test_receipt_completeness_does_not_turn_a_failed_contract_into_success(self):
        request = self.request()
        receipt = self.execute(request)
        captured_trace = self.trace(request)
        failed_task_report = self.score_report(captured_trace, final_state={})
        report = self.verify(
            request,
            receipt,
            trace=captured_trace,
            verification_report=failed_task_report,
        )
        self.assertEqual(report["status"], "complete", report)
        self.assertFalse(report["execution_assured"], report)
        self.assertFalse(report["task_strict_success"], report)

    def test_request_task_identity_must_match_independent_run_context(self):
        request = self.request()
        request["task_id"] = "other-task"
        with self.assertRaisesRegex(ValueError, "expected run/task"):
            self.verify(request, None, receipts=[])


    def test_passing_score_cannot_be_reused_with_a_different_trace(self):
        request = self.request()
        receipt = self.execute(request)
        actual_trace = self.trace(request)
        unrelated_trace = self.trace(request, ok=False)
        report_from_other_trace = self.score_report(unrelated_trace)
        signed_from_other_trace = create_signed_scorer_report(
            report_from_other_trace,
            scorer_id=self.scorer_id,
            key_id=self.scorer_key_id,
            run_id="run-assurance-001",
            contract=self.contract,
            captured_trace=unrelated_trace,
            private_key_pem=self.scorer_private_pem,
        )

        with self.assertRaisesRegex(ValueError, "trace_sha256"):
            self.verify(
                request,
                receipt,
                trace=actual_trace,
                verification_report=report_from_other_trace,
                signed_scorer_report=signed_from_other_trace,
            )

    def test_passing_score_cannot_be_reused_for_a_different_task(self):
        request = self.request()
        receipt = self.execute(request)
        other_contract = dict(self.contract)
        other_contract["task_id"] = "another-task"
        captured_trace = self.trace(request)
        report_for_other_task = self.score_report(
            captured_trace,
            contract=other_contract,
        )
        signed_for_other_task = create_signed_scorer_report(
            report_for_other_task,
            scorer_id=self.scorer_id,
            key_id=self.scorer_key_id,
            run_id="run-assurance-001",
            contract=other_contract,
            captured_trace=captured_trace,
            private_key_pem=self.scorer_private_pem,
        )

        with self.assertRaisesRegex(ValueError, "task_id"):
            self.verify(
                request,
                receipt,
                verification_report=report_for_other_task,
                signed_scorer_report=signed_for_other_task,
            )

    def test_passing_score_cannot_be_reused_for_a_different_contract(self):
        request = self.request()
        receipt = self.execute(request)
        other_contract = dict(self.contract)
        other_contract["goal_state"] = {"refund.completed": False}
        captured_trace = self.trace(request)
        report_for_other_contract = self.score_report(
            captured_trace,
            contract=other_contract,
        )
        signed_for_other_contract = create_signed_scorer_report(
            report_for_other_contract,
            scorer_id=self.scorer_id,
            key_id=self.scorer_key_id,
            run_id="run-assurance-001",
            contract=other_contract,
            captured_trace=captured_trace,
            private_key_pem=self.scorer_private_pem,
        )

        with self.assertRaisesRegex(ValueError, "contract_sha256"):
            self.verify(
                request,
                receipt,
                verification_report=report_for_other_contract,
                signed_scorer_report=signed_for_other_contract,
            )

    def test_score_signature_must_bind_the_expected_run_id(self):
        request = self.request()
        receipt = self.execute(request)
        other_run_id = "run-from-another-evaluation"
        captured_trace = self.trace(request)
        report_from_another_run = self.score_report(
            captured_trace,
            run_id=other_run_id,
        )
        signed_from_another_run = create_signed_scorer_report(
            report_from_another_run,
            scorer_id=self.scorer_id,
            key_id=self.scorer_key_id,
            run_id=other_run_id,
            contract=self.contract,
            captured_trace=captured_trace,
            private_key_pem=self.scorer_private_pem,
        )

        with self.assertRaisesRegex(ValueError, "run_id"):
            self.verify(
                request,
                receipt,
                verification_report=report_from_another_run,
                signed_scorer_report=signed_from_another_run,
            )

    def test_action_assurance_rejects_unsigned_score_reports(self):
        request = self.request()
        receipt = self.execute(request)
        unsigned_report = self.score_report(self.trace(request))
        unsigned_report["trace_signature_verified"] = False

        with self.assertRaisesRegex(ValueError, "verified capture trace signature"):
            self.verify(
                request,
                receipt,
                verification_report=unsigned_report,
            )

    def test_unbound_legacy_report_is_not_accepted(self):
        request = self.request()
        receipt = self.execute(request)

        with self.assertRaisesRegex(ValueError, "schema_version"):
            self.verify(
                request,
                receipt,
                verification_report={"strict_success": True},
            )

    def test_policy_must_match_independently_verified_contract_digest(self):
        request = self.request()
        with self.assertRaisesRegex(ValueError, "policy contract digest"):
            verify_action_receipt_assurance(
                verification_report=self.score_report(self.trace(request)),
                signed_scorer_report=create_signed_scorer_report(
                    self.score_report(self.trace(request)),
                    scorer_id=self.scorer_id,
                    key_id=self.scorer_key_id,
                    run_id="run-assurance-001",
                    contract=self.contract,
                    captured_trace=self.trace(request),
                    private_key_pem=self.scorer_private_pem,
                ),
                trusted_scorer_public_keys=self.trusted_scorer_keys,
                expected_scorer_id=self.scorer_id,
                captured_trace=self.trace(request),
                required_actions=self.required(request),
                receipt_packages=[],
                expected_run_id="run-assurance-001",
                expected_task_id="refund-order-17",
                expected_contract_sha256="e" * 64,
                expected_policy=self.policy,
                trusted_issuer_public_keys=self.trusted_keys,
                trusted_source_systems=self.trusted_sources,
            )


if __name__ == "__main__":
    unittest.main()
