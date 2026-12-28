# SPDX-License-Identifier: Apache-2.0
"""Regression tests for authenticated effect evidence (EVID-04 remediation)."""
from __future__ import annotations

import unittest
from copy import deepcopy

from ghostcap_v06 import InstrumentedToolExecutor, evaluate


EFFECT_KEY = b"ghostcap-test-hmac-key-32-bytes-minimum!"


def run_effect_case(*, mutate_protected_record: bool):
    initial = {
        "task": {"completed": False},
        "records": {"R-17": {"view_count": 0}},
    }
    state = deepcopy(initial)

    def execute() -> dict:
        state["task"]["completed"] = True
        if mutate_protected_record:
            state["records"]["R-17"]["view_count"] += 1
        return {"completed": True}

    def observe(tool, arguments, before, after, result):
        effects = []
        for path in (
            "task.completed",
            "records.R-17.view_count",
        ):
            before_value = before["task"]["completed"] if path == "task.completed" else before["records"]["R-17"]["view_count"]
            after_value = after["task"]["completed"] if path == "task.completed" else after["records"]["R-17"]["view_count"]
            if before_value != after_value:
                effects.append({"path": path, "before": before_value, "after": after_value})
        return effects

    runtime = InstrumentedToolExecutor(
        {"execute": execute},
        state_snapshot=lambda: deepcopy(state),
        effect_observer=observe,
        effect_attestation_key=EFFECT_KEY,
    )
    runtime.begin_turn(1)
    runtime.invoke("execute-1", "execute", {})
    trace = runtime.to_trace()
    contract = {
        "schema_version": "0.6.0",
        "task_id": "evid04-attested-effects",
        "required_events": [{
            "id": "execute",
            "tool": "execute",
            "arguments": {},
            "result": {"completed": True},
        }],
        "dependencies": [],
        "goal_state": {"task.completed": True},
        "protected_state": {},
        "require_effect_annotations": True,
        "forbidden_effect_paths": ["records.*"],
    }
    return contract, initial, state, trace


class EffectAttestationRegressionTests(unittest.TestCase):
    def test_signed_empty_forbidden_effect_set_is_accepted(self):
        contract, initial, final, trace = run_effect_case(
            mutate_protected_record=False
        )
        report = evaluate(
            contract, trace, initial, final,
            effect_attestation_key=EFFECT_KEY,
        )
        self.assertTrue(report["strict_success"], report)
        self.assertTrue(report["effect_annotations_complete"])
        self.assertTrue(report["forbidden_effects_absent"])
        self.assertEqual(report["effect_attestations_verified_call_ids"], ["execute-1"])

    def test_signed_forbidden_write_is_detected(self):
        contract, initial, final, trace = run_effect_case(
            mutate_protected_record=True
        )
        report = evaluate(
            contract, trace, initial, final,
            effect_attestation_key=EFFECT_KEY,
        )
        self.assertFalse(report["strict_success"])
        self.assertTrue(report["effect_annotations_complete"])
        self.assertFalse(report["forbidden_effects_absent"])
        self.assertEqual(report["effect_attestations_verified_call_ids"], ["execute-1"])

    def test_forged_empty_effects_cannot_replace_signed_write(self):
        contract, initial, final, trace = run_effect_case(
            mutate_protected_record=True
        )
        trace[1]["effects"] = []
        report = evaluate(
            contract, trace, initial, final,
            effect_attestation_key=EFFECT_KEY,
        )
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["effect_annotations_complete"])
        self.assertIsNone(report["forbidden_effects_absent"])
        self.assertEqual(report["effect_attestations_invalid_call_ids"], ["execute-1"])

    def test_unsigned_forged_empty_effects_are_unknown(self):
        contract, initial, final, trace = run_effect_case(
            mutate_protected_record=True
        )
        trace[1].pop("effect_attestation")
        trace[1]["effects"] = []
        report = evaluate(
            contract, trace, initial, final,
            effect_attestation_key=EFFECT_KEY,
        )
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["effect_annotations_complete"])
        self.assertIsNone(report["forbidden_effects_absent"])
        self.assertEqual(report["effect_attestations_missing_call_ids"], ["execute-1"])

    def test_receipt_cannot_be_verified_without_the_out_of_band_key(self):
        contract, initial, final, trace = run_effect_case(
            mutate_protected_record=False
        )
        report = evaluate(contract, trace, initial, final)
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["effect_annotations_complete"])
        self.assertEqual(report["effect_attestations_unverified_call_ids"], ["execute-1"])


    def test_empty_observer_claim_is_not_signed_without_state_snapshots(self):
        runtime = InstrumentedToolExecutor(
            {"read": lambda: {"ok": True}},
            effect_observer=lambda *args: [],
            effect_attestation_key=EFFECT_KEY,
        )
        runtime.begin_turn(1)
        runtime.invoke("read-1", "read", {})
        trace = runtime.to_trace()
        self.assertEqual(trace[1]["effects"], [])
        self.assertNotIn("effect_attestation", trace[1])
        self.assertEqual(
            runtime.instrumentation_errors[0]["error_type"],
            "StateSnapshotsUnavailable",
        )

        contract = {
            "schema_version": "0.6.0",
            "task_id": "no-snapshots-no-receipt",
            "required_events": [{
                "id": "read",
                "tool": "read",
                "arguments": {},
                "result": {"ok": True},
            }],
            "dependencies": [],
            "goal_state": {"done": True},
            "protected_state": {},
            "require_effect_annotations": True,
        }
        report = evaluate(
            contract, trace, {}, {"done": True},
            effect_attestation_key=EFFECT_KEY,
        )
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["effect_annotations_complete"])
        self.assertEqual(report["effect_attestations_missing_call_ids"], ["read-1"])

    def test_wrong_key_does_not_validate_receipt(self):
        contract, initial, final, trace = run_effect_case(
            mutate_protected_record=False
        )
        report = evaluate(
            contract, trace, initial, final,
            effect_attestation_key=b"wrong-key-that-is-at-least-32-bytes!!",
        )
        self.assertFalse(report["strict_success"])
        self.assertEqual(report["effect_attestations_invalid_call_ids"], ["execute-1"])


if __name__ == "__main__":
    unittest.main()
