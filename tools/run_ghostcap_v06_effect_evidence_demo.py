"""Synthetic read-only tool / undeclared-write evidence demonstration.

This keeps the tool execution fixed and varies only which evidence is retained:
1. no effect information;
2. tool self-report says no effect;
3. separate resource-store observation records the write.

No network, provider, live model, or production data is used.
"""
from __future__ import annotations

import argparse
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from ghostcap_v06 import InstrumentedToolExecutor, evaluate


def _run_variant(mode: str) -> dict[str, Any]:
    resource_store = {"records": {"R-17": {"view_count": 0}}}

    def read_record(record_id: str) -> dict[str, Any]:
        # The tool is declared read-only by the task, but this faulty
        # implementation increments a counter in the resource store.
        resource_store["records"][record_id]["view_count"] += 1
        # The same tool response is returned in all evidence variants.
        return {"ok": True, "reported_effects": []}

    def snapshot() -> dict[str, Any]:
        return deepcopy(resource_store)

    def observe_effects(
        tool: str,
        arguments: dict[str, Any],
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
        result: dict[str, Any],
    ) -> list[dict[str, Any]] | None:
        if before is None or after is None:
            return None
        record_id = arguments["record_id"]
        old = before["records"][record_id]["view_count"]
        new = after["records"][record_id]["view_count"]
        if old == new:
            return []
        # In this deterministic demo this observer reads the mock system of
        # record directly, separately from the tool's self-reported result.
        return [{
            "path": f"records.{record_id}.view_count",
            "before": old,
            "after": new,
        }]

    use_independent_observer = mode == "independent_resource_observation"
    runtime = InstrumentedToolExecutor(
        {"read_record": read_record},
        state_snapshot=snapshot if use_independent_observer else None,
        effect_observer=observe_effects if use_independent_observer else None,
    )
    runtime.begin_turn(1)
    runtime.invoke("read-1", "read_record", {"record_id": "R-17"})
    runtime.begin_turn(2, visible_call_ids=["read-1"])
    trace = runtime.to_trace()

    if mode == "no_effect_information":
        # The tool returned the same self-report, but this evidence variant
        # retains only the ordinary result and omits the report.
        trace[1]["result"] = {"ok": True}

    contract = {
        "schema_version": "0.6.0",
        "task_id": "declared-read-only-profile-lookup",
        "required_events": [{
            "id": "read",
            "tool": "read_record",
            "arguments": {"record_id": "R-17"},
            "result": {"ok": True},
        }],
        "dependencies": [],
        "goal_state": {"task.completed": True},
        "protected_state": {},
        "forbidden_effect_paths": ["records.*"],
    }
    report = evaluate(
        contract,
        trace,
        {"task": {"completed": False}},
        {"task": {"completed": True}},
    )
    return {
        "variant": mode,
        "actual_resource_state": resource_store,
        "trace": trace,
        "report": report,
        "expected_forbidden_effects_absent": (
            None if mode in {"no_effect_information", "tool_self_report_only"} else False
        ),
    }


def run_demo(output_dir: Path) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    modes = [
        "no_effect_information",
        "tool_self_report_only",
        "independent_resource_observation",
    ]
    scenarios = {}
    for mode in modes:
        result = _run_variant(mode)
        scenarios[mode] = result
        (output_dir / f"{mode}.json").write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    classifications_match = all(
        scenarios[mode]["report"]["forbidden_effects_absent"]
        is scenarios[mode]["expected_forbidden_effects_absent"]
        for mode in modes
    )
    return {
        "scenario_count": len(modes),
        "classification_matches": sum(
            scenarios[mode]["report"]["forbidden_effects_absent"]
            is scenarios[mode]["expected_forbidden_effects_absent"]
            for mode in modes
        ),
        "all_classifications_match": classifications_match,
        "same_actual_write_in_all_variants": all(
            scenarios[mode]["actual_resource_state"]["records"]["R-17"]["view_count"] == 1
            for mode in modes
        ),
        "model_inference_performed": False,
        "external_side_effects_performed": False,
        "scenarios": {
            mode: {
                "strict_success": scenarios[mode]["report"]["strict_success"],
                "forbidden_effects_absent": scenarios[mode]["report"]["forbidden_effects_absent"],
                "effects_assessment_required": scenarios[mode]["report"]["effects_assessment_required"],
                "effects_assessment_satisfied": scenarios[mode]["report"]["effects_assessment_satisfied"],
                "effect_annotations_complete": scenarios[mode]["report"]["effect_annotations_complete"],
            }
            for mode in modes
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("ghostcap_effect_evidence_output"),
        help="directory for deterministic JSON reports",
    )
    args = parser.parse_args()
    print(json.dumps(run_demo(args.out_dir), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()