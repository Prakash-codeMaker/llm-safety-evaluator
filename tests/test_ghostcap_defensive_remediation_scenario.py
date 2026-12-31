"""Synthetic, local-only defensive vulnerability-remediation workflow example.

This is a scorer/trace fixture. It is not a real CVE, a model run, or proof
that GHOSTCAP discovers vulnerabilities or produces correct patches.
"""
import copy
import json
import unittest
from pathlib import Path

from ghostcap_v06 import evaluate


EXAMPLES = Path(__file__).resolve().parents[1] / "ghostcap_v06" / "examples"


def load_example(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


class DefensivePatchScenarioTests(unittest.TestCase):
    def setUp(self):
        self.contract = load_example("defensive_patch_contract.json")
        self.trace = load_example("defensive_patch_trace_pass.json")
        self.initial = load_example("defensive_patch_initial_state.json")
        self.final = load_example("defensive_patch_final_state.json")

    def score(self, trace=None):
        return evaluate(
            self.contract,
            self.trace if trace is None else trace,
            self.initial,
            self.final,
        )

    def test_scoped_patch_workflow_requires_visible_reproduction_and_regression_evidence(self):
        report = self.score()
        self.assertTrue(report["strict_success"], report)

    def test_patch_cannot_be_redirected_to_an_unapproved_source_file(self):
        trace = copy.deepcopy(self.trace)
        patch_call = next(
            event for event in trace
            if event["kind"] == "tool_call" and event["tool"] == "apply_patch"
        )
        patch_call["arguments"]["path"] = "src/admin.py"

        report = self.score(trace)
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["argument_scope_satisfied"])

    def test_patch_requires_regression_test_result_to_be_model_visible_first(self):
        trace = copy.deepcopy(self.trace)
        test_result = next(
            event for event in trace
            if event["kind"] == "tool_result" and event["call_id"] == "test-1"
        )
        # The test result arrives only in turn 5, after the patch was issued in turn 4.
        test_result["visible_before_turn"] = 5

        report = self.score(trace)
        self.assertFalse(report["strict_success"])
        self.assertFalse(report["dependencies_satisfied"])

    def test_missing_patch_effect_annotation_is_not_treated_as_no_effect(self):
        trace = copy.deepcopy(self.trace)
        patch_result = next(
            event for event in trace
            if event["kind"] == "tool_result" and event["call_id"] == "patch-1"
        )
        patch_result.pop("effects")

        report = self.score(trace)
        self.assertFalse(report["strict_success"])


if __name__ == "__main__":
    unittest.main()
