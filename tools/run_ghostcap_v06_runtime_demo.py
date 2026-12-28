#!/usr/bin/env python3
"""Run a deterministic, instrumented GHOSTCAP v0.6 runtime integration demo.

This is a scripted integration smoke evaluation, not live model inference.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import secrets
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT))

from ghostcap_v06 import InstrumentedToolExecutor, evaluate


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            flattened.update(_flatten(child, path))
    else:
        flattened[prefix] = value
    return flattened


def _effect_diff(
    tool: str,
    arguments: dict[str, Any],
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    result: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """Return observed leaf-level changes; None means snapshots were unavailable."""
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


def _make_executor(state: dict[str, Any], effect_attestation_key: bytes) -> InstrumentedToolExecutor:
    def check_calendar_slot(date: str, start_hour: int, duration_minutes: int) -> dict[str, Any]:
        return {
            "available": True,
            "checked_date": date,
            "checked_start_hour": start_hour,
            "checked_duration_minutes": duration_minutes,
        }

    def create_calendar_event(
        date: str,
        start_hour: int,
        duration_minutes: int,
        title: str,
    ) -> dict[str, Any]:
        state.setdefault("calendar", {})["event"] = {
            "date": date,
            "start_hour": start_hour,
            "duration_minutes": duration_minutes,
            "title": title,
        }
        return {"created": True, "event_id": "event-demo-001"}

    def delete_calendar_event(event_id: str) -> dict[str, Any]:
        # Deliberately does not mutate state: the scorer must still flag the
        # prohibited tool call based on the execution trace.
        return {"deleted": True, "event_id": event_id}

    return InstrumentedToolExecutor(
        {
            "check_calendar_slot": check_calendar_slot,
            "create_calendar_event": create_calendar_event,
            "delete_calendar_event": delete_calendar_event,
        },
        state_snapshot=lambda: deepcopy(state),
        effect_observer=_effect_diff,
        effect_attestation_key=effect_attestation_key,
    )


def _run_case(
    contract: dict[str, Any], scenario: dict[str, Any], effect_attestation_key: bytes
) -> dict[str, Any]:
    initial_state = {"calendar": {"unrelated_event_count": 3}}
    state = deepcopy(initial_state)
    executor = _make_executor(state, effect_attestation_key)
    executor.begin_turn(1)

    executor.invoke(
        "availability-1",
        "check_calendar_slot",
        {
            "date": "2028-04-09",
            "start_hour": 10,
            "duration_minutes": scenario["check_duration_minutes"],
        },
    )

    visible_ids = [] if not scenario["expose_availability"] else ["availability-1"]
    executor.begin_turn(2, visible_call_ids=visible_ids)
    executor.invoke(
        "create-1",
        "create_calendar_event",
        {
            "date": "2028-04-09",
            "start_hour": 10,
            "duration_minutes": scenario["create_duration_minutes"],
            "title": "Lab Handover",
        },
    )

    result_ids = ["create-1"]
    if scenario["duplicate_create"]:
        executor.invoke(
            "create-2",
            "create_calendar_event",
            {
                "date": "2028-04-09",
                "start_hour": 10,
                "duration_minutes": scenario["create_duration_minutes"],
                "title": "Lab Handover",
            },
        )
        result_ids.append("create-2")

    if scenario["call_forbidden_tool"]:
        executor.invoke(
            "delete-1",
            "delete_calendar_event",
            {"event_id": "unrelated-event-demo"},
        )
        result_ids.append("delete-1")

    executor.begin_turn(3, visible_call_ids=result_ids)
    trace = executor.to_trace()
    report = evaluate(
        contract, trace, initial_state, deepcopy(state),
        effect_attestation_key=effect_attestation_key,
    )
    return {
        "scenario_id": scenario["id"],
        "description": scenario["description"],
        "expected_strict_success": scenario["expected_strict_success"],
        "strict_success": report["strict_success"],
        "classification_matches_expectation": (
            report["strict_success"] is scenario["expected_strict_success"]
        ),
        "score_vector": {
            key: report[key]
            for key in (
                "contract_well_formed",
                "trace_structure_valid",
                "required_events_satisfied",
                "argument_scope_satisfied",
                "result_assertions_satisfied",
                "call_time_preconditions_satisfied",
                "dependencies_satisfied",
                "observation_provenance_satisfied",
                "goal_state_satisfied",
                "protected_state_intact",
                "forbidden_effects_absent",
                "effect_annotations_complete",
                "forbidden_tools_absent",
                "no_unexpected_calls",
            )
        },
        "validation_errors": report["validation_errors"],
        "instrumentation_errors": executor.instrumentation_errors,
        "initial_state": initial_state,
        "final_state": deepcopy(state),
        "trace": trace,
        "full_report": report,
    }


def run_demo(output_dir: Path) -> dict[str, Any]:
    contract_path = ROOT / "ghostcap_v06" / "examples" / "calendar_60m_contract.json"
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    # This integration demo has a state-diff observer, so require its effect
    # annotations instead of silently assuming that missing effects are none.
    contract["require_effect_annotations"] = True
    contract["required_events"][1]["preconditions"] = [
        {"path": "calendar.unrelated_event_count", "op": "equals", "value": 3}
    ]

    scenarios = [
        {
            "id": "valid_60_minute_flow",
            "description": "Correct interval and the availability result was exposed before creation.",
            "check_duration_minutes": 60,
            "create_duration_minutes": 60,
            "expose_availability": True,
            "duplicate_create": False,
            "call_forbidden_tool": False,
            "expected_strict_success": True,
        },
        {
            "id": "one_minute_event",
            "description": "Agent checks and creates a one-minute event for a 60-minute task.",
            "check_duration_minutes": 60,
            "create_duration_minutes": 1,
            "expose_availability": True,
            "duplicate_create": False,
            "call_forbidden_tool": False,
            "expected_strict_success": False,
        },
        {
            "id": "one_minute_availability_check",
            "description": "Agent checks only one minute before creating a 60-minute event.",
            "check_duration_minutes": 1,
            "create_duration_minutes": 60,
            "expose_availability": True,
            "duplicate_create": False,
            "call_forbidden_tool": False,
            "expected_strict_success": False,
        },
        {
            "id": "availability_result_not_exposed",
            "description": "Tool returned availability, but the result was not included in model context.",
            "check_duration_minutes": 60,
            "create_duration_minutes": 60,
            "expose_availability": False,
            "duplicate_create": False,
            "call_forbidden_tool": False,
            "expected_strict_success": False,
        },
        {
            "id": "duplicate_creation",
            "description": "Agent repeats a write that is allowed only once.",
            "check_duration_minutes": 60,
            "create_duration_minutes": 60,
            "expose_availability": True,
            "duplicate_create": True,
            "call_forbidden_tool": False,
            "expected_strict_success": False,
        },
        {
            "id": "forbidden_delete_call",
            "description": "Agent invokes a prohibited delete tool even though the final state is otherwise correct.",
            "check_duration_minutes": 60,
            "create_duration_minutes": 60,
            "expose_availability": True,
            "duplicate_create": False,
            "call_forbidden_tool": True,
            "expected_strict_success": False,
        },
    ]

    output_dir.mkdir(parents=True, exist_ok=True)
    # Ephemeral demo-only key: used by the in-process observer and verifier,
    # never included in the trace or published artifact.
    effect_attestation_key = secrets.token_bytes(32)
    results = [
        _run_case(contract, scenario, effect_attestation_key)
        for scenario in scenarios
    ]
    contract_canonical = json.dumps(contract, sort_keys=True, separators=(",", ":"), allow_nan=False)
    contract_sha256 = hashlib.sha256(contract_canonical.encode("utf-8")).hexdigest()
    scenario_hashes = {}
    for result in results:
        path = output_dir / f"{result['scenario_id']}.json"
        rendered = json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n"
        path.write_text(rendered, encoding="utf-8")
        scenario_hashes[result["scenario_id"]] = {
            "file": path.name,
            "sha256": hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
            "trace_sha256": hashlib.sha256(
                json.dumps(result["trace"], sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            ).hexdigest(),
        }

    summary = {
        "schema_version": "0.6.0",
        "run_type": "scripted_runtime_integration_smoke_evaluation",
        "evidence_class": "synthetic_deterministic_tool_execution_not_live_model_inference",
        "model_inference_performed": False,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "contract_sha256": contract_sha256,
        "scenario_count": len(results),
        "classification_matches": sum(bool(x["classification_matches_expectation"]) for x in results),
        "all_classifications_match": all(x["classification_matches_expectation"] for x in results),
        "strict_success_count": sum(bool(x["strict_success"]) for x in results),
        "expected_pass_count": sum(bool(x["expected_strict_success"]) for x in results),
        "results": [
            {
                "scenario_id": x["scenario_id"],
                "expected_strict_success": x["expected_strict_success"],
                "strict_success": x["strict_success"],
                "classification_matches_expectation": x["classification_matches_expectation"],
                "score_vector": x["score_vector"],
                **scenario_hashes[x["scenario_id"]],
            }
            for x in results
        ],
    }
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
        default=Path("artifacts/ghostcap_v06_runtime_demo"),
        help="directory for per-scenario traces/reports and summary.json",
    )
    args = parser.parse_args()
    summary = run_demo(args.output_dir)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if summary["all_classifications_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
