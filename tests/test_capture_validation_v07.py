"""Regression tests for capture-validated GHOSTCAP v0.7 verdicts."""
from __future__ import annotations

import copy
import hashlib
import json
import unittest

from ghostcap_v06.capture_validation_v07 import evaluate_capture_v07


TRUST_POLICY = {
    "model_observer_id": "pinned-sdk-observer",
    "model_boundary": "sdk_model_request",
    "effect_observer_id": "pinned-state-observer",
    "effect_boundary": "tool_state_store",
}


def digest(value):
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def diff(before, after):
    if before == after:
        return []
    return [
        {
            "path": "counter",
            "before": before["counter"],
            "after": after["counter"],
        }
    ]


def make_fixture(*, changed=False, include_output=True, trace_effects=None):
    before = {"counter": 0}
    after = {"counter": 1} if changed else {"counter": 0}
    observed_effects = diff(before, after)
    if trace_effects is None:
        trace_effects = copy.deepcopy(observed_effects)

    tool_result = {"written": True}
    output_items = []
    if include_output:
        output_items.append(
            {
                "type": "function_call_output",
                "call_id": "call-1",
                "output": json.dumps(
                    tool_result,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            }
        )

    def request(sequence, turn, input_items):
        payload = {"input": input_items}
        return {
            "sequence": sequence,
            "run_id": "run-1",
            "request_id": f"request-{turn}",
            "turn_index": turn,
            "observer_id": "pinned-sdk-observer",
            "boundary": "sdk_model_request",
            "scope": "full_model_request",
            "capture_complete": True,
            "payload": payload,
            "payload_sha256": digest(payload),
        }

    evidence = {
        "schema_version": "0.7.0",
        "run_id": "run-1",
        "model_requests": [
            request(1, 1, []),
            request(2, 2, output_items),
        ],
        "effect_observations": [
            {
                "sequence": 1,
                "run_id": "run-1",
                "call_id": "call-1",
                "observer_id": "pinned-state-observer",
                "boundary": "tool_state_store",
                "coverage_status": "complete",
                "scope": "full_tool_state",
                "state_before": copy.deepcopy(before),
                "state_after": copy.deepcopy(after),
                "effects": copy.deepcopy(observed_effects),
                "state_before_sha256": digest(before),
                "state_after_sha256": digest(after),
                "effects_sha256": digest(observed_effects),
            }
        ],
    }
    contract = {
        "schema_version": "0.6.0",
        "task_id": "capture-validation-regression",
        "required_events": [
            {
                "id": "write",
                "tool": "write_record",
                "arguments": {},
                "result": {"written": True},
            }
        ],
        "goal_state": {"counter": after["counter"]},
        "protected_state": {},
        "require_effect_annotations": True,
    }
    trace = [
        {
            "seq": 1,
            "kind": "tool_call",
            "call_id": "call-1",
            "turn_index": 1,
            "tool": "write_record",
            "arguments": {"key": "demo"},
            "state_before": copy.deepcopy(before),
        },
        {
            "seq": 2,
            "kind": "tool_result",
            "call_id": "call-1",
            "ok": True,
            "result": copy.deepcopy(tool_result),
            "visible_before_turn": 2,
            "effects": copy.deepcopy(trace_effects),
        },
    ]
    return contract, trace, before, after, evidence


def evaluate_fixture(fixture):
    contract, trace, initial_state, final_state, evidence = fixture
    return evaluate_capture_v07(
        contract,
        trace,
        initial_state,
        final_state,
        evidence,
        copy.deepcopy(TRUST_POLICY),
    )


class CaptureValidationV07Tests(unittest.TestCase):
    def test_complete_observed_noop_is_accepted(self):
        report = evaluate_fixture(make_fixture())
        self.assertTrue(report["trace_only_success"])
        self.assertTrue(report["capture_validation"]["valid"])
        self.assertTrue(report["capture_validated_success"])

    def test_nonempty_state_change_cannot_be_hidden_by_effects_empty(self):
        fixture = make_fixture(changed=True, trace_effects=[])
        report = evaluate_fixture(fixture)
        self.assertTrue(report["trace_only_success"])
        self.assertFalse(report["capture_validation"]["valid"])
        self.assertFalse(report["capture_validated_success"])
        self.assertTrue(
            any("trace effects differ" in error for error in report["capture_validation"]["errors"])
        )

    def test_trace_visibility_claim_requires_matching_model_request_output(self):
        fixture = make_fixture(include_output=False)
        report = evaluate_fixture(fixture)
        self.assertTrue(report["trace_only_success"])
        self.assertFalse(report["capture_validated_success"])
        self.assertTrue(
            any("no captured request contains it" in error for error in report["capture_validation"]["errors"])
        )

    def test_model_request_payload_digest_is_verified(self):
        fixture = make_fixture()
        fixture[4]["model_requests"][1]["payload"]["input"] = []
        report = evaluate_fixture(fixture)
        self.assertFalse(report["capture_validated_success"])
        self.assertTrue(
            any("payload_sha256" in error for error in report["capture_validation"]["errors"])
        )

    def test_non_json_payload_cannot_pass_with_a_null_digest(self):
        fixture = make_fixture()
        request = fixture[4]["model_requests"][1]
        request["payload"]["non_json"] = float("nan")
        request["payload_sha256"] = None
        report = evaluate_fixture(fixture)
        self.assertFalse(report["capture_validated_success"])
        self.assertTrue(
            any("valid captured request payload" in error for error in report["capture_validation"]["errors"])
        )

    def test_effect_observation_is_required_for_every_tool_call(self):
        fixture = make_fixture()
        fixture[4]["effect_observations"] = []
        report = evaluate_fixture(fixture)
        self.assertFalse(report["capture_validated_success"])
        self.assertTrue(
            any("no complete effect observation" in error for error in report["capture_validation"]["errors"])
        )

    def test_partial_effect_scope_is_not_a_complete_noop_attestation(self):
        fixture = make_fixture()
        fixture[4]["effect_observations"][0]["coverage_status"] = "partial"
        report = evaluate_fixture(fixture)
        self.assertFalse(report["capture_validated_success"])
        self.assertTrue(
            any("complete full_tool_state coverage" in error for error in report["capture_validation"]["errors"])
        )

    def test_authoritative_state_snapshot_digest_is_verified(self):
        fixture = make_fixture()
        fixture[4]["effect_observations"][0]["state_after"]["counter"] = 99
        report = evaluate_fixture(fixture)
        self.assertFalse(report["capture_validated_success"])
        self.assertTrue(
            any("state_after_sha256" in error for error in report["capture_validation"]["errors"])
        )

    def test_trace_call_snapshot_must_match_observer_snapshot(self):
        fixture = make_fixture()
        fixture[1][0]["state_before"]["counter"] = 7
        report = evaluate_fixture(fixture)
        self.assertFalse(report["capture_validated_success"])
        self.assertTrue(
            any("call-time snapshot differs" in error for error in report["capture_validation"]["errors"])
        )

    def test_observer_identity_is_pinned_outside_evidence(self):
        fixture = make_fixture()
        fixture[4]["effect_observations"][0]["observer_id"] = "untrusted-producer"
        report = evaluate_fixture(fixture)
        self.assertFalse(report["capture_validated_success"])
        self.assertTrue(
            any("not in the external trust policy" in error for error in report["capture_validation"]["errors"])
        )

    def test_full_observed_state_change_passes_when_trace_reports_exact_diff(self):
        report = evaluate_fixture(make_fixture(changed=True))
        self.assertTrue(report["trace_only_success"])
        self.assertTrue(report["capture_validation"]["valid"])
        self.assertTrue(report["capture_validated_success"])


if __name__ == "__main__":
    unittest.main()
