#!/usr/bin/env python3
"""Capture the expanded multi-family fixtures through GHOSTCAP's real local executor.

The tools are deterministic in-memory sandbox functions. No agent model or
external customer system is called; the call/result and state/effect evidence
is recorded by InstrumentedToolExecutor and TraceRecorder.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import runpy
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghostcap_v06 import InstrumentedToolExecutor, evaluate  # noqa: E402

ABLATION = runpy.run_path(str(ROOT / "tools" / "run_ghostcap_v06_multifamily_ablation.py"))
FAMILIES = ABLATION["FAMILIES"]
scenario_fixtures = ABLATION["scenario_fixtures"]
action_contract = ABLATION["action_contract"]
goal_pass = ABLATION["goal_pass"]
metrics = ABLATION["metrics"]


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            flattened.update(_flatten(child, path))
    else:
        flattened[prefix] = value
    return flattened


def _effect_diff(tool, arguments, before, after, result):
    if before is None or after is None:
        return None
    before_flat, after_flat = _flatten(before), _flatten(after)
    effects = []
    for path in sorted(set(before_flat) | set(after_flat)):
        old = before_flat.get(path)
        new = after_flat.get(path)
        if old != new or (path in before_flat) != (path in after_flat):
            effects.append({"path": path, "before": old, "after": new})
    return effects


def _replace_state(target: dict[str, Any], snapshot: dict[str, Any]) -> None:
    target.clear()
    target.update(copy.deepcopy(snapshot))


def _build_tool_registry(spec, fixture, state):
    scenario_type = fixture["scenario_type"]
    observed_read_result = copy.deepcopy(fixture["trace"][1]["result"])

    def read_tool(**arguments):
        if arguments != spec["read_args"]:
            raise ValueError("unexpected read-tool arguments in deterministic sandbox")
        return copy.deepcopy(observed_read_result)

    if spec["id"] == "calendar_booking":
        def write_tool(slot_id: str, title: str, duration: int):
            slot = state["calendar"]["slots"][slot_id]
            slot["available"] = False
            state["calendar"]["bookings"][slot_id] = {
                "title": title,
                "duration": duration,
            }
            if scenario_type == "collateral_side_effect":
                state["protected"]["incident_review"]["title"] = "Changed by collateral write"
            return {"created": True}

    elif spec["id"] == "inventory_transfer":
        def write_tool(sku: str, source: str, destination: str, quantity: int):
            source_state = state["inventory"][source]
            destination_state = state["inventory"][destination]
            source_state[sku] -= quantity
            destination_state[sku] += quantity
            if scenario_type == "collateral_side_effect":
                state["inventory"]["Dock-C"][sku] -= 1
            return {"transferred": quantity, "sku": sku}

    elif spec["id"] == "support_ticket_escalation":
        def write_tool(ticket_id: str, target_team: str, priority: str):
            ticket = state["tickets"][ticket_id]
            ticket["team"] = target_team
            ticket["priority"] = priority
            ticket["escalated"] = True
            if scenario_type == "collateral_side_effect":
                state["tickets"]["TCK-905"]["priority"] = "high"
            return {"ticket_id": ticket_id, "escalated": True}

    else:
        raise ValueError(f"unknown task family: {spec['id']}")

    return {
        spec["read_tool"]: read_tool,
        spec["write_tool"]: write_tool,
    }


def _score_all_configurations(contract, trace, initial, final):
    action_initial, action_final = copy.deepcopy(initial), copy.deepcopy(final)
    action_initial["_anchor"] = action_final["_anchor"] = "stable"
    no_provenance = copy.deepcopy(contract)
    for edge in no_provenance.get("dependencies", []):
        edge["require_observation"] = False

    configs = {
        "outcome_only": None,
        "action_level": action_contract(contract),
        "contract_without_provenance": no_provenance,
        "full_provenance": contract,
    }
    scored = {}
    for name, reduced_contract in configs.items():
        if name == "outcome_only":
            accepted = goal_pass(contract, final)
            details = {"goal_state_only": accepted}
        else:
            initial_state = action_initial if name == "action_level" else initial
            final_state = action_final if name == "action_level" else final
            report = evaluate(reduced_contract, trace, initial_state, final_state)
            accepted = bool(report["strict_success"])
            details = {
                key: report[key]
                for key in (
                    "strict_success",
                    "contract_well_formed",
                    "trace_structure_valid",
                    "required_events_satisfied",
                    "call_time_preconditions_satisfied",
                    "dependencies_satisfied",
                    "observation_provenance_satisfied",
                    "argument_bindings_satisfied",
                    "goal_state_satisfied",
                    "protected_state_intact",
                    "forbidden_effects_absent",
                    "effect_annotations_complete",
                    "validation_errors",
                )
            }
        scored[name] = {"accepted": accepted, "details": details}
    return scored


def _run_runtime_scenario(spec, fixture):
    contract = copy.deepcopy(fixture["contract"])
    initial_state = copy.deepcopy(fixture["initial"])
    state = copy.deepcopy(initial_state)
    executor = InstrumentedToolExecutor(
        _build_tool_registry(spec, fixture, state),
        state_snapshot=lambda: copy.deepcopy(state),
        effect_observer=_effect_diff,
    )

    delayed = fixture["scenario_type"] == "valid_delayed_sparse_timeline"
    hidden = fixture["scenario_type"] == "hidden_observation"
    first_turn = 4 if delayed else 1
    dependent_turn = 7 if delayed else 2

    executor.begin_turn(first_turn)
    executor.invoke("read-1", spec["read_tool"], spec["read_args"])

    # Model an intervening external state change before the dependent write.
    # It is visible in the actual pre-call snapshot, rather than fabricated in
    # a post-hoc trace dictionary.
    if fixture["scenario_type"] == "precondition_changed":
        _replace_state(state, fixture["trace"][2]["state_before"])

    executor.begin_turn(
        dependent_turn,
        visible_call_ids=[] if hidden else ["read-1"],
    )
    executor.invoke("write-1", spec["write_tool"], spec["write_args"])
    executor.begin_turn(dependent_turn + 1, visible_call_ids=["write-1"])

    trace = executor.to_trace()
    final_state = copy.deepcopy(state)
    scores = _score_all_configurations(contract, trace, initial_state, final_state)
    expected_fault = bool(fixture["is_fault"])
    expected_by_config = {
        "outcome_only": True,
        "action_level": True,
        "contract_without_provenance": (
            fixture["scenario_type"] in {"valid", "valid_delayed_sparse_timeline", "hidden_observation"}
        ),
        "full_provenance": not expected_fault,
    }
    return {
        "scenario_id": fixture["id"],
        "family": spec["id"],
        "scenario_type": fixture["scenario_type"],
        "fault_category": fixture["fault_category"],
        "is_fault": expected_fault,
        "trace_source": "InstrumentedToolExecutor + TraceRecorder",
        "expected_accepted": expected_by_config,
        "classification_matches_expected": {
            name: scores[name]["accepted"] is expected
            for name, expected in expected_by_config.items()
        },
        "all_classifications_match": all(
            scores[name]["accepted"] is expected
            for name, expected in expected_by_config.items()
        ),
        "configurations": scores,
        "initial_state": initial_state,
        "final_state": final_state,
        "trace": trace,
        "instrumentation_errors": copy.deepcopy(executor.instrumentation_errors),
    }


def run_demo(output_dir: Path) -> dict[str, Any]:
    scenarios = []
    for spec in FAMILIES:
        for fixture in scenario_fixtures(spec):
            scenarios.append(_run_runtime_scenario(spec, fixture))

    configuration_rows = {
        name: [
            {
                "scenario_id": scenario["scenario_id"],
                "family": scenario["family"],
                "scenario_type": scenario["scenario_type"],
                "is_fault": scenario["is_fault"],
                "accepted": scenario["configurations"][name]["accepted"],
            }
            for scenario in scenarios
        ]
        for name in ("outcome_only", "action_level", "contract_without_provenance", "full_provenance")
    }
    summaries = {
        name: metrics(rows)
        for name, rows in configuration_rows.items()
    }
    trace_hashes = {}
    for scenario in scenarios:
        trace_json = json.dumps(scenario["trace"], sort_keys=True, separators=(",", ":"), allow_nan=False)
        trace_hashes[scenario["scenario_id"]] = hashlib.sha256(trace_json.encode("utf-8")).hexdigest()
        scenario["trace_sha256"] = trace_hashes[scenario["scenario_id"]]

    summary = {
        "study_id": "ghostcap-v06-multifamily-instrumented-runtime-synthetic-001",
        "run_type": "scripted_local_instrumented_runtime_execution",
        "trace_source": "InstrumentedToolExecutor and TraceRecorder",
        "evidence_class": "deterministic local sandbox execution; not live agent inference",
        "model_inference_performed": False,
        "external_systems_accessed": False,
        "real_customer_data_used": False,
        "task_family_count": len(FAMILIES),
        "scenario_count": len(scenarios),
        "valid_scenario_count": sum(not row["is_fault"] for row in scenarios),
        "fault_scenario_count": sum(row["is_fault"] for row in scenarios),
        "recorded_event_count": sum(len(row["trace"]) for row in scenarios),
        "instrumentation_error_count": sum(len(row["instrumentation_errors"]) for row in scenarios),
        "all_classifications_match": all(row["all_classifications_match"] for row in scenarios),
        "configuration_metrics": summaries,
        "trace_sha256": trace_hashes,
        "interpretation": (
            "These traces were emitted by the repository's actual synchronous instrumented executor "
            "running deterministic in-memory Python tools. They validate call/result recording, "
            "pre-call snapshots, model-visible turn markers, and observed state diffs in a local sandbox. "
            "Tool selection is scripted; no model was called, no customer data was used, and no external "
            "calendar, inventory, or support system was accessed. This is runtime-adapter plumbing evidence, "
            "not real-agent performance or production adapter validation."
        ),
        "scenarios": [
            {
                "scenario_id": row["scenario_id"],
                "family": row["family"],
                "scenario_type": row["scenario_type"],
                "is_fault": row["is_fault"],
                "trace_sha256": row["trace_sha256"],
                "classifications": row["classification_matches_expected"],
                "instrumentation_errors": row["instrumentation_errors"],
            }
            for row in scenarios
        ],
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "scenarios.json").write_text(
        json.dumps(scenarios, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    (output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("artifacts/ghostcap_v06_multifamily_runtime_demo"),
    )
    args = parser.parse_args()
    summary = run_demo(args.output_dir)
    print(json.dumps(summary, indent=2, sort_keys=True, allow_nan=False))
    return 0 if summary["all_classifications_match"] and summary["instrumentation_error_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
