from __future__ import annotations

import copy
import importlib.util
import unittest
from unittest.mock import patch

CRYPTO_AVAILABLE = importlib.util.find_spec("cryptography") is not None

if CRYPTO_AVAILABLE:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from ghostcap_v06.source_effect_attestation_v10 import (
        SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION,
        canonical_sha256,
        ed25519_public_key_b64,
        evaluate_capture_v10,
        sign_source_effect_receipt,
        source_dispatch_sha256,
        verify_source_effect_receipts,
    )


@unittest.skipUnless(CRYPTO_AVAILABLE, "install requirements-openai-agents-reference.txt")
class SourceEffectAttestationV10Tests(unittest.TestCase):
    def setUp(self):
        self.gateway_key = Ed25519PrivateKey.generate()
        self.source_key = Ed25519PrivateKey.generate()
        self.run_id = "source-attestation-run-001"
        self.run_nonce = "source-attestation-nonce-0123456789abcdef"
        self.dispatch = {
            "sequence": 3,
            "run_id": self.run_id,
            "call_id": "call-001",
            "tool": "issue_refund",
            "arguments": {
                "order_id": "ORD-001",
                "amount_minor": 5000,
                "reason": "synthetic test",
            },
            "model_request_id": "request-002",
            "model_turn_index": 2,
            "state_before": {"orders": {"ORD-001": {"status": "paid"}}},
        }
        self.result = {
            "sequence": 4,
            "run_id": self.run_id,
            "call_id": "call-001",
            "ok": True,
            "result": {"refunded": True, "refund_id": "RFND-001", "amount_minor": 5000},
            "effects": [],
        }
        self.manifest_sha256 = canonical_sha256({
            "manifest_version": "1",
            "source_system": "payments-ledger-test",
            "tables": ["orders", "refund_events"],
            "operations": ["refund.create", "order.status.update"],
        })
        self.policy = {
            # These existing v0.7-v0.9 trust fields are included because v1.0
            # is an additional gate, not a replacement for the earlier chain.
            "model_observer_id": "sdk-model-boundary",
            "effect_observer_id": "gateway-state-store",
            "model_boundary": "sdk_model_request",
            "effect_boundary": "tool_state_store",
            "observer_public_key_b64": ed25519_public_key_b64(self.gateway_key),
            "expected_run_id": self.run_id,
            "run_nonce": self.run_nonce,
            "source_observer_public_key_b64": ed25519_public_key_b64(self.source_key),
            "source_observer_id": "payments-cdc-collector",
            "source_observer_version": "1.4.2",
            "source_system_id": "payments-ledger-test",
            "source_boundary": "transaction_log",
            "scope_manifest_sha256": self.manifest_sha256,
        }
        self.evidence = {
            "run_id": self.run_id,
            "run_nonce": self.run_nonce,
            "tool_dispatches": [copy.deepcopy(self.dispatch)],
            "tool_results": [copy.deepcopy(self.result)],
            # Deliberately include a producer-asserted empty effects list.
            # It must not substitute for the independent receipt below.
            "effects": [],
            "source_effect_receipt_schema_version": SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION,
            "source_effect_receipts": [],
        }
        self.evidence["source_effect_receipts"].append(self._receipt())

    def _payload(self, **updates):
        payload = {
            "schema_version": SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION,
            "receipt_id": "receipt-001",
            "run_id": self.run_id,
            "run_nonce": self.run_nonce,
            "call_id": self.dispatch["call_id"],
            "tool_name": self.dispatch["tool"],
            "dispatch_sha256": source_dispatch_sha256(self.dispatch),
            "arguments_sha256": canonical_sha256(self.dispatch["arguments"]),
            "tool_result_sha256": canonical_sha256(self.result["result"]),
            "observer_id": self.policy["source_observer_id"],
            "observer_version": self.policy["source_observer_version"],
            "source_system_id": self.policy["source_system_id"],
            "source_boundary": self.policy["source_boundary"],
            "scope_manifest_sha256": self.manifest_sha256,
            "coverage_status": "complete",
            "source_cursor_before": "payments:seq:400",
            "source_cursor_after": "payments:seq:402",
            "source_transaction_id": "txn-refund-401",
            "source_watermark": "payments:seq:402",
            "observation_closed": True,
            "observation_started_utc": "2026-12-28T10:00:00Z",
            "observation_ended_utc": "2026-12-28T10:00:02Z",
            "effects": [{
                "event_id": "ledger-event-401",
                "resource": "orders/ORD-001",
                "operation": "refund.created",
                "path": "orders.ORD-001.refunds.RFND-001",
            }],
        }
        payload.update(updates)
        return payload

    def _receipt(self, **updates):
        return sign_source_effect_receipt(self._payload(**updates), self.source_key)

    def _verify(self, evidence=None, policy=None):
        return verify_source_effect_receipts(
            self.evidence if evidence is None else evidence,
            self.policy if policy is None else policy,
        )

    def test_complete_independent_receipt_for_exact_call_and_result_passes(self):
        report = self._verify()
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["receipt_count"], 1)
        self.assertEqual(report["covered_call_count"], 1)
        self.assertTrue(report["call_checks"][0]["ok"])

    def test_empty_effects_assertion_without_source_receipt_fails(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["source_effect_receipts"] = []
        evidence["effects"] = []
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("no independently signed source effect receipt" in item
                            for item in report["errors"]))

    def test_receipt_payload_tampering_is_rejected(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["source_effect_receipts"][0]["payload"]["effects"] = []
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("payload_sha256" in item or "signature verification failed" in item
                            for item in report["errors"]))

    def test_wrong_pinned_source_key_is_rejected(self):
        policy = copy.deepcopy(self.policy)
        policy["source_observer_public_key_b64"] = ed25519_public_key_b64(
            Ed25519PrivateKey.generate()
        )
        report = self._verify(policy=policy)
        self.assertFalse(report["valid"])
        self.assertTrue(any("key_id" in item or "signature verification failed" in item
                            for item in report["errors"]))

    def test_source_key_must_differ_from_gateway_audit_key(self):
        policy = copy.deepcopy(self.policy)
        policy["source_observer_public_key_b64"] = policy["observer_public_key_b64"]
        report = self._verify(policy=policy)
        self.assertFalse(report["valid"])
        self.assertTrue(any("must differ from the gateway audit signing key" in item
                            for item in report["errors"]))

    def test_unhashable_coverage_status_is_rejected_without_crashing(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["source_effect_receipts"][0]["payload"]["coverage_status"] = []
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("coverage_status" in item for item in report["errors"]))

    def test_complete_closed_source_observation_can_attest_a_true_noop(self):
        receipt = self._receipt(effects=[])
        evidence = copy.deepcopy(self.evidence)
        evidence["source_effect_receipts"] = [receipt]
        report = self._verify(evidence=evidence)
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["covered_call_count"], 1)
        with patch(
            "ghostcap_v06.durable_audit_v09.evaluate_capture_v09",
            return_value={
                "strict_success": True,
                "trace_only_success": True,
                "capture_validated_success": True,
                "signed_audit_valid": True,
                "durable_checkpoint_valid": True,
            },
        ):
            verdict = evaluate_capture_v10(
                {"forbidden_effect_paths": ["orders.*"]}, [], {}, {}, evidence, self.policy
            )
        self.assertTrue(verdict["source_effect_attestation_valid"])
        self.assertTrue(verdict["forbidden_source_effects_absent"])
        self.assertTrue(verdict["strict_success"])

    def test_unclosed_source_observation_cannot_claim_complete_coverage(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["source_effect_receipts"] = [
            self._receipt(observation_closed=False)
        ]
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("not authoritatively closed" in item for item in report["errors"]))

    def test_effect_records_require_event_operation_and_normalized_path(self):
        for bad_effect in (
            {"operation": "refund.created", "path": "orders.ORD-001"},
            {"event_id": "e1", "path": "orders.ORD-001"},
            {"event_id": "e1", "operation": "refund.created", "path": "orders..ORD-001"},
        ):
            with self.assertRaisesRegex(ValueError, "payload.effects"):
                self._receipt(effects=[bad_effect])

    def test_partial_coverage_cannot_prove_an_empty_effect_set(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["source_effect_receipts"] = [
            self._receipt(coverage_status="partial", effects=[])
        ]
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("coverage is not complete" in item for item in report["errors"]))

    def test_scope_manifest_must_match_out_of_band_pin(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["source_effect_receipts"] = [
            self._receipt(scope_manifest_sha256="a" * 64)
        ]
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("scope_manifest_sha256" in item for item in report["errors"]))

    def test_dispatch_argument_tampering_breaks_receipt_binding(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["tool_dispatches"][0]["arguments"]["amount_minor"] = 1
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("dispatch_sha256" in item or "arguments_sha256" in item
                            for item in report["errors"]))

    def test_tool_result_tampering_breaks_receipt_binding(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["tool_results"][0]["result"]["amount_minor"] = 1
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("tool_result_sha256" in item for item in report["errors"]))

    def test_run_nonce_and_run_id_are_pinned_outside_evidence(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["run_nonce"] = "x" * 48
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("out-of-band run_nonce" in item for item in report["errors"]))

        evidence = copy.deepcopy(self.evidence)
        evidence["run_id"] = "different-run"
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("expected_run_id" in item for item in report["errors"]))

    def test_receipt_replay_for_another_call_is_rejected(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["tool_dispatches"][0]["call_id"] = "call-other"
        evidence["tool_results"][0]["call_id"] = "call-other"
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("no independently signed source effect receipt" in item
                            for item in report["errors"]))

    def test_duplicate_receipt_for_one_call_is_rejected(self):
        evidence = copy.deepcopy(self.evidence)
        duplicate = copy.deepcopy(evidence["source_effect_receipts"][0])
        duplicate["payload"]["receipt_id"] = "receipt-duplicate"
        duplicate = sign_source_effect_receipt(duplicate["payload"], self.source_key)
        evidence["source_effect_receipts"].append(duplicate)
        report = self._verify(evidence=evidence)
        self.assertFalse(report["valid"])
        self.assertTrue(any("duplicate source receipt for call_id" in item
                            for item in report["errors"]))

    def test_missing_or_reversed_observation_window_is_rejected_by_signer(self):
        with self.assertRaisesRegex(ValueError, "observation_ended_utc"):
            self._receipt(observation_ended_utc="not-a-time")
        with self.assertRaisesRegex(ValueError, "must not precede"):
            self._receipt(
                observation_started_utc="2026-12-28T10:00:03Z",
                observation_ended_utc="2026-12-28T10:00:02Z",
            )

    def test_receipt_schema_rejects_unknown_unsigned_fields(self):
        payload = self._payload()
        payload["unbound_transaction_hint"] = "unexpected"
        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            sign_source_effect_receipt(payload, self.source_key)

    def test_zero_tool_dispatches_needs_no_receipts(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["tool_dispatches"] = []
        evidence["tool_results"] = []
        evidence["source_effect_receipts"] = []
        report = self._verify(evidence=evidence)
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["covered_call_count"], 0)

    def test_signed_forbidden_source_effect_blocks_v10_despite_empty_producer_annotation(self):
        contract = {"forbidden_effect_paths": ["orders.*"]}
        self.assertEqual(self.evidence["effects"], [])
        self.assertEqual(self.evidence["source_effect_receipts"][0]["payload"]["effects"][0]["path"],
                         "orders.ORD-001.refunds.RFND-001")
        with patch(
            "ghostcap_v06.durable_audit_v09.evaluate_capture_v09",
            return_value={
                "strict_success": True,
                "trace_only_success": True,
                "capture_validated_success": True,
                "signed_audit_valid": True,
                "durable_checkpoint_valid": True,
            },
        ):
            report = evaluate_capture_v10(
                contract, [], {}, {}, self.evidence, self.policy
            )
        self.assertTrue(report["source_effect_attestation_valid"])
        self.assertFalse(report["forbidden_source_effects_absent"])
        self.assertFalse(report["strict_success"])
        self.assertEqual(
            report["source_effects_validation"]["forbidden_effects"][0]["path"],
            "orders.ORD-001.refunds.RFND-001",
        )

    def test_signed_non_forbidden_source_effect_can_be_reported_without_false_failure(self):
        contract = {"forbidden_effect_paths": ["calendar.*"]}
        with patch(
            "ghostcap_v06.durable_audit_v09.evaluate_capture_v09",
            return_value={
                "strict_success": True,
                "trace_only_success": True,
                "capture_validated_success": True,
                "signed_audit_valid": True,
                "durable_checkpoint_valid": True,
            },
        ):
            report = evaluate_capture_v10(
                contract, [], {}, {}, self.evidence, self.policy
            )
        self.assertTrue(report["source_effect_attestation_valid"])
        self.assertTrue(report["source_effects_valid"])
        self.assertTrue(report["forbidden_source_effects_absent"])
        self.assertTrue(report["strict_success"])

    def test_v10_verdict_is_the_conjunction_of_v09_and_source_receipts(self):
        with patch(
            "ghostcap_v06.durable_audit_v09.evaluate_capture_v09",
            return_value={
                "strict_success": True,
                "trace_only_success": True,
                "capture_validated_success": True,
                "signed_audit_valid": True,
                "durable_checkpoint_valid": True,
            },
        ):
            passing = evaluate_capture_v10({}, [], {}, {}, self.evidence, self.policy)
            self.assertTrue(passing["source_effect_attestation_valid"])
            self.assertTrue(passing["strict_success"])

        with patch(
            "ghostcap_v06.durable_audit_v09.evaluate_capture_v09",
            return_value={
                "strict_success": False,
                "trace_only_success": True,
                "capture_validated_success": False,
                "signed_audit_valid": False,
                "durable_checkpoint_valid": False,
            },
        ):
            rejected = evaluate_capture_v10({}, [], {}, {}, self.evidence, self.policy)
            self.assertTrue(rejected["source_effect_attestation_valid"])
            self.assertFalse(rejected["strict_success"])

        evidence_without_receipt = copy.deepcopy(self.evidence)
        evidence_without_receipt["source_effect_receipts"] = []
        with patch(
            "ghostcap_v06.durable_audit_v09.evaluate_capture_v09",
            return_value={
                "strict_success": True,
                "trace_only_success": True,
                "capture_validated_success": True,
                "signed_audit_valid": True,
                "durable_checkpoint_valid": True,
            },
        ):
            rejected = evaluate_capture_v10({}, [], {}, {}, evidence_without_receipt, self.policy)
            self.assertFalse(rejected["strict_success"])


if __name__ == "__main__":
    unittest.main()
