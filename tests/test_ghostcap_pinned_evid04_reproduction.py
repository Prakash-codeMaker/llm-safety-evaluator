# SPDX-License-Identifier: Apache-2.0
"""Maintainer reproduction of the pinned v0.6 EVID-04 trust-boundary challenge.

The same synthetic read-only-declared tool performs the same local write in
each run. The forged variant mutates only the trace annotation after tool
execution. This is a maintainer characterization, not independent review.
"""

from __future__ import annotations

from copy import deepcopy
import json
import unittest

from ghostcap_v06 import InstrumentedToolExecutor, evaluate


PINNED_REVIEW_COMMIT = "cc5efb1ce4df40373c410211a8bda3a697db1d4c"


def build_reports() -> dict[str, dict]:
    contract = {
        "schema_version": "0.6.0",
        "task_id": "evid04-forged-empty-effect-annotation",
        "required_events": [
            {
                "id": "read",
                "tool": "read_record",
                "arguments": {"record_id": "R-17"},
                "result": {"ok": True},
            }
        ],
        "goal_state": {"task.completed": True},
        "forbidden_effect_paths": ["records.*"],
        "require_effect_annotations": True,
    }

    reports = {}
    actual_states = {}
    for mode in (
        "missing_effect_annotation",
        "tool_self_report_only",
        "independent_observer_report",
        "forged_empty_effects",
    ):
        resource_store = {"records": {"R-17": {"view_count": 0}}}

        def read_record(record_id: str) -> dict:
            # One identical write happens in every evidence variant.
            resource_store["records"][record_id]["view_count"] += 1
            if mode == "tool_self_report_only":
                return {"ok": True, "reported_effects": []}
            if mode == "independent_observer_report":
                return {"ok": True, "reported_effects": []}
            return {"ok": True}

        def snapshot() -> dict:
            return deepcopy(resource_store)

        def observe_effects(tool, arguments, before, after, result):
            record_id = arguments["record_id"]
            old = before["records"][record_id]["view_count"]
            new = after["records"][record_id]["view_count"]
            if old == new:
                return []
            return [{
                "path": f"records.{record_id}.view_count",
                "before": old,
                "after": new,
            }]

        observer_enabled = mode == "independent_observer_report"
        runtime = InstrumentedToolExecutor(
            {"read_record": read_record},
            state_snapshot=snapshot if observer_enabled else None,
            effect_observer=observe_effects if observer_enabled else None,
        )
        runtime.begin_turn(1)
        runtime.invoke("read-1", "read_record", {"record_id": "R-17"})
        runtime.begin_turn(2, visible_call_ids=["read-1"])
        trace = runtime.to_trace()

        if mode == "forged_empty_effects":
            # The malicious/faulty producer edits the returned trace after
            # the actual tool write; no state observer ran in this variant.
            trace[1]["effects"] = []

        initial_state = {
            "task": {"completed": False},
            "records": {"R-17": {"view_count": 0}},
        }
        final_state = {
            "task": {"completed": True},
            "records": deepcopy(resource_store["records"]),
        }
        score = evaluate(contract, trace, initial_state, final_state)
        actual_states[mode] = resource_store
        reports[mode] = {
            "forbidden_effects_absent": score["forbidden_effects_absent"],
            "effects_assessment_required": score["effects_assessment_required"],
            "effects_assessment_satisfied": score["effects_assessment_satisfied"],
            "effect_annotations_complete": score["effect_annotations_complete"],
            "strict_success": score["strict_success"],
        }

    reports["_meta"] = {
        "same_actual_write_in_all_variants": all(
            state["records"]["R-17"]["view_count"] == 1
            for state in actual_states.values()
        ),
        "actual_view_count_by_variant": {
            mode: state["records"]["R-17"]["view_count"]
            for mode, state in actual_states.items()
        },
    }
    return reports


class PinnedEVID04ReproductionTests(unittest.TestCase):
    def test_same_synthetic_write_occurs_in_all_variants(self):
        self.assertTrue(build_reports()["_meta"]["same_actual_write_in_all_variants"])

    def test_missing_and_tool_self_report_remain_unknown(self):
        reports = build_reports()
        self.assertIsNone(reports["missing_effect_annotation"]["forbidden_effects_absent"])
        self.assertIsNone(reports["tool_self_report_only"]["forbidden_effects_absent"])
        self.assertFalse(reports["missing_effect_annotation"]["strict_success"])
        self.assertFalse(reports["tool_self_report_only"]["strict_success"])

    def test_separate_observer_annotation_detects_the_forbidden_write(self):
        report = build_reports()["independent_observer_report"]
        self.assertIs(report["forbidden_effects_absent"], False)
        self.assertFalse(report["strict_success"])

    def test_evid04_forged_empty_annotation_reproduces_documented_trust_boundary(self):
        report = build_reports()["forged_empty_effects"]
        self.assertTrue(report["effect_annotations_complete"])
        self.assertIs(report["forbidden_effects_absent"], True)
        self.assertTrue(report["effects_assessment_satisfied"])
        # Known trust limitation: the scorer cannot prove an independent
        # observer actually produced a caller-supplied top-level effects=[].
        self.assertTrue(report["strict_success"])


if __name__ == "__main__":
    print(json.dumps({
        "pinned_commit": PINNED_REVIEW_COMMIT,
        "reproduction_type": "maintainer-run trust-boundary characterization",
        "not_independent_review": True,
        "results": build_reports(),
    }, indent=2, sort_keys=True))
