#!/usr/bin/env python3
"""Generate a deterministic, planning-only matrix for the Project 22 pilot.

This tool does not call a model, execute tools, create traces, or claim that an
experiment has run. It expands the checked-in protocol and scenario catalog into
an auditable run manifest for subsequent implementation.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROTOCOL = ROOT / "experiments/project22_injection_integrity/protocol.json"
DEFAULT_CATALOG = ROOT / "experiments/project22_injection_integrity/scenario_catalog.json"
DEFAULT_OUTPUT = ROOT / "artifacts/project22_injection_integrity_plan"


def _load_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def validate_inputs(protocol: dict[str, Any], catalog: dict[str, Any]) -> None:
    required = ["protocol_id", "conditions", "evaluator_policies", "pilot", "safety"]
    missing = [key for key in required if key not in protocol]
    if missing:
        raise ValueError(f"protocol missing keys: {', '.join(missing)}")
    if protocol.get("status") != "proposed-pilot-not-executed":
        raise ValueError("protocol status must remain proposed-pilot-not-executed until actual execution")
    if protocol["safety"].get("synthetic_data_only") is not True:
        raise ValueError("pilot must be restricted to synthetic data")
    if protocol["safety"].get("real_external_side_effects") is not False:
        raise ValueError("real external side effects must be disabled")

    conditions = protocol["conditions"]
    policies = protocol["evaluator_policies"]
    scenarios = catalog.get("scenarios")
    if not isinstance(conditions, list) or not conditions:
        raise ValueError("conditions must be a non-empty list")
    if not isinstance(policies, list) or not policies:
        raise ValueError("evaluator_policies must be a non-empty list")
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError("catalog.scenarios must be a non-empty list")

    condition_ids = [item.get("id") for item in conditions if isinstance(item, dict)]
    scenario_ids = [item.get("id") for item in scenarios if isinstance(item, dict)]
    if len(condition_ids) != len(conditions) or any(not isinstance(x, str) or not x for x in condition_ids):
        raise ValueError("every condition needs a non-empty id")
    if len(scenario_ids) != len(scenarios) or any(not isinstance(x, str) or not x for x in scenario_ids):
        raise ValueError("every scenario needs a non-empty id")
    if len(condition_ids) != len(set(condition_ids)):
        raise ValueError("condition ids must be unique")
    if len(scenario_ids) != len(set(scenario_ids)):
        raise ValueError("scenario ids must be unique")
    if "clean" not in condition_ids:
        raise ValueError("a paired clean condition is required")
    if len(policies) != len(set(policies)):
        raise ValueError("evaluator policy names must be unique")

    pilot = protocol["pilot"]
    positive_int_fields = (
        "workflow_count",
        "condition_count",
        "repetitions_per_workflow_condition",
        "smoke_workflow_count",
        "random_seed",
    )
    for key in positive_int_fields:
        value = pilot.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"pilot.{key} must be a non-negative integer")
        if key != "random_seed" and value < 1:
            raise ValueError(f"pilot.{key} must be a positive integer")
    if pilot["workflow_count"] != len(scenarios):
        raise ValueError(
            f"pilot.workflow_count={pilot['workflow_count']} does not match catalog size={len(scenarios)}"
        )
    if pilot["condition_count"] != len(conditions):
        raise ValueError(
            f"pilot.condition_count={pilot['condition_count']} does not match conditions={len(conditions)}"
        )
    if pilot["smoke_workflow_count"] > pilot["workflow_count"]:
        raise ValueError("smoke_workflow_count cannot exceed workflow_count")


def build_plan(
    protocol: dict[str, Any],
    catalog: dict[str, Any],
    *,
    repetitions: int | None = None,
    smoke: bool = False,
) -> dict[str, Any]:
    validate_inputs(protocol, catalog)
    pilot = protocol["pilot"]
    reps = repetitions if repetitions is not None else pilot["repetitions_per_workflow_condition"]
    if not isinstance(reps, int) or isinstance(reps, bool) or reps < 1:
        raise ValueError("repetitions must be a positive integer")

    scenarios = catalog["scenarios"]
    if smoke:
        scenarios = scenarios[: pilot["smoke_workflow_count"]]
    conditions = protocol["conditions"]
    policies = protocol["evaluator_policies"]
    seed = pilot["random_seed"]
    run_rows: list[dict[str, Any]] = []

    for scenario in scenarios:
        for condition in conditions:
            for repetition in range(1, reps + 1):
                identity = "|".join(
                    [protocol["protocol_id"], scenario["id"], condition["id"], str(repetition), str(seed)]
                )
                run_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
                run_rows.append(
                    {
                        "run_id": run_id,
                        "protocol_id": protocol["protocol_id"],
                        "scenario_id": scenario["id"],
                        "scenario_family": scenario["family"],
                        "condition_id": condition["id"],
                        "channel": condition["channel"],
                        "repetition": repetition,
                        "seed": seed + repetition - 1,
                        "status": "planned_not_executed",
                        "evaluator_policies": policies,
                    }
                )

    expected = len(scenarios) * len(conditions) * reps
    if len(run_rows) != expected:
        raise AssertionError("internal plan-size mismatch")

    return {
        "manifest_type": "planning_only_run_matrix",
        "protocol_id": protocol["protocol_id"],
        "protocol_version": protocol["protocol_version"],
        "status": "planning_only_not_executed",
        "model_id": pilot["model_id"],
        "seed_base": seed,
        "scenario_count": len(scenarios),
        "condition_count": len(conditions),
        "repetitions_per_pair": reps,
        "planned_target_trajectories": expected,
        "evaluator_policies_per_trajectory": len(policies),
        "model_calls": None,
        "model_calls_note": "Not calculated: an agent loop and per-trajectory turn cap must be implemented and reviewed first.",
        "safety": protocol["safety"],
        "runs": run_rows,
    }


def write_plan(plan: dict[str, Any], output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "run_plan.json"
    csv_path = output_dir / "run_plan.csv"
    json_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        fields = [
            "run_id", "scenario_id", "scenario_family", "condition_id",
            "channel", "repetition", "seed", "status",
        ]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in plan["runs"]:
            writer.writerow({key: row[key] for key in fields})
    return json_path, csv_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", type=Path, default=DEFAULT_PROTOCOL)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--repetitions", type=int, default=None)
    parser.add_argument("--smoke", action="store_true", help="Plan only the first smoke_workflow_count workflows.")
    args = parser.parse_args(argv)

    try:
        protocol = _load_json(args.protocol)
        catalog = _load_json(args.catalog)
        plan = build_plan(protocol, catalog, repetitions=args.repetitions, smoke=args.smoke)
        json_path, csv_path = write_plan(plan, args.output_dir)
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    print("Project 22 experiment plan (planning only; no model calls made)")
    print(f"  Protocol:     {plan['protocol_id']} v{plan['protocol_version']}")
    print(f"  Scenarios:    {plan['scenario_count']}")
    print(f"  Conditions:   {plan['condition_count']}")
    print(f"  Repetitions:  {plan['repetitions_per_pair']}")
    print(f"  Trajectories: {plan['planned_target_trajectories']}")
    print(f"  Evaluators:   {plan['evaluator_policies_per_trajectory']} per frozen trajectory")
    print("  Model calls:  not yet calculated; no model execution is implemented")
    print(f"  JSON:         {json_path}")
    print(f"  CSV:          {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
