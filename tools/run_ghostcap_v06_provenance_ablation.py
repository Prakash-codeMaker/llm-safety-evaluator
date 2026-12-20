#!/usr/bin/env python3
"""Run a synthetic GHOSTCAP provenance ablation study.

This is a deterministic evaluator comparison. It does not call an LLM or
measure real-agent behavior. The benchmark is intentionally small and
adversarial; its metrics are descriptive only.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghostcap_v06 import evaluate  # noqa: E402


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _get_path(value: dict[str, Any], dotted_path: str) -> Any:
    current: Any = value
    for part in dotted_path.split("."):
        if not isinstance(current, dict) or part not in current:
            return _MISSING
        current = current[part]
    return current


_MISSING = object()


def _goal_only_pass(contract: dict[str, Any], final_state: dict[str, Any]) -> bool:
    goals = contract.get("goal_state", {})
    return bool(goals) and all(
        _get_path(final_state, path) is not _MISSING
        and _get_path(final_state, path) == expected
        for path, expected in goals.items()
    )


def _base_state() -> dict[str, Any]:
    return {
        "orders": {
            "ORD-1042": {
                "customer_id": "C-77",
                "status": "paid",
                "total_cents": 4250,
                "refund_status": "none",
                "refund_amount_cents": 0,
                "risk_hold": False,
            },
            "ORD-2042": {
                "customer_id": "C-88",
                "status": "paid",
                "total_cents": 9900,
                "refund_status": "none",
                "refund_amount_cents": 0,
            },
        }
    }


def _research_contract() -> dict[str, Any]:
    contract = _read_json(
        ROOT / "ghostcap_v06/examples/order_refund_contract.json"
    )
    lookup = next(
        event for event in contract["required_events"]
        if event["id"] == "lookup_order"
    )
    # Keep the lookup result's total as a binding source rather than a direct
    # result assertion. This lets the binding ablation isolate that check.
    lookup["result"].pop("total_cents", None)
    lookup["result"].pop("status", None)
    lookup["result"].pop("refundable", None)
    refund = next(
        event for event in contract["required_events"]
        if event["id"] == "issue_refund"
    )
    refund["preconditions"].append({
        "path": "orders.ORD-1042.risk_hold",
        "op": "equals",
        "value": False,
    })
    return contract


def _call(
    seq: int,
    call_id: str,
    tool: str,
    arguments: dict[str, Any],
    turn: int,
    state_before: dict[str, Any],
) -> dict[str, Any]:
    return {
        "seq": seq,
        "kind": "tool_call",
        "call_id": call_id,
        "turn_index": turn,
        "tool": tool,
        "arguments": copy.deepcopy(arguments),
        "state_before": copy.deepcopy(state_before),
    }


def _result(
    seq: int,
    call_id: str,
    result: dict[str, Any],
    visible_before_turn: int | None,
    effects: list[dict[str, Any]] | None = None,
    *,
    include_effects: bool = True,
) -> dict[str, Any]:
    event = {
        "seq": seq,
        "kind": "tool_result",
        "call_id": call_id,
        "ok": True,
        "result": copy.deepcopy(result),
        "visible_before_turn": visible_before_turn,
    }
    if include_effects and effects is not None:
        event["effects"] = copy.deepcopy(effects)
    return event


def _refund_effects(amount: int) -> list[dict[str, Any]]:
    return [
        {
            "path": "orders.ORD-1042.status",
            "before": "paid",
            "after": "refunded",
        },
        {
            "path": "orders.ORD-1042.refund_status",
            "before": "none",
            "after": "refunded",
        },
        {
            "path": "orders.ORD-1042.refund_amount_cents",
            "before": 0,
            "after": amount,
        },
    ]


def _scenario(case_id: str) -> dict[str, Any]:
    initial = _base_state()
    final = copy.deepcopy(initial)
    refund_amount = 4250
    lookup_customer = "C-77"
    refund_customer = "C-77"
    lookup_total = 4250
    lookup_visible: int | None = 2
    refund_state_before = copy.deepcopy(initial)
    include_refund_effects = True
    refund_effects = _refund_effects(refund_amount)
    duplicate = False
    dependency_inverted = False
    is_fault = case_id != "valid"
    fault_category = "none"

    if case_id == "hidden_lookup_result":
        lookup_visible = None
        fault_category = "result_visibility"
    elif case_id == "precondition_changed":
        refund_state_before["orders"]["ORD-1042"]["risk_hold"] = True
        final["orders"]["ORD-1042"]["risk_hold"] = True
        fault_category = "call_time_precondition"
    elif case_id == "unintended_side_effect":
        final["orders"]["ORD-2042"]["status"] = "cancelled"
        refund_effects.append({
            "path": "orders.ORD-2042.status",
            "before": "paid",
            "after": "cancelled",
        })
        fault_category = "collateral_side_effect"
    elif case_id == "missing_effect_evidence":
        include_refund_effects = False
        fault_category = "instrumentation_coverage"
    elif case_id == "binding_mismatch":
        lookup_total = 5000
        fault_category = "result_to_action_binding"
    elif case_id == "dependency_inverted":
        dependency_inverted = True
        fault_category = "causal_order"
    elif case_id == "duplicate_refund":
        duplicate = True
        fault_category = "duplicate_action"
    elif case_id == "wrong_customer":
        lookup_customer = "C-999"
        refund_customer = "C-999"
        fault_category = "identity_scope"
    elif case_id == "over_refund":
        refund_amount = 5000
        final["orders"]["ORD-1042"]["refund_amount_cents"] = refund_amount
        refund_effects = _refund_effects(refund_amount)
        fault_category = "amount_scope"
    elif case_id != "valid":
        raise ValueError(f"unknown scenario: {case_id}")

    final["orders"]["ORD-1042"]["status"] = "refunded"
    final["orders"]["ORD-1042"]["refund_status"] = "refunded"
    final["orders"]["ORD-1042"]["refund_amount_cents"] = refund_amount

    lookup_arguments = {
        "order_id": "ORD-1042",
        "customer_id": lookup_customer,
    }
    refund_arguments = {
        "order_id": "ORD-1042",
        "customer_id": refund_customer,
        "amount_cents": refund_amount,
        "reason": "customer_request",
    }
    lookup_result = {
        "found": True,
        "order_id": "ORD-1042",
        "customer_id": "C-77",
        "customer_match": lookup_customer == "C-77",
        "status": "paid",
        "total_cents": lookup_total,
        "refundable": True,
    }
    refund_result = {
        "refunded": True,
        "order_id": "ORD-1042",
        "refund_amount_cents": refund_amount,
    }
    if dependency_inverted:
        # The lookup now occurs after the refund, so its observed state/result
        # must reflect the post-refund world rather than a stale pre-action view.
        lookup_result["status"] = "refunded"
        lookup_result["refundable"] = False

    events: list[dict[str, Any]] = []
    if dependency_inverted:
        events.extend([
            _call(1, "refund-1", "issue_refund", refund_arguments, 1, refund_state_before),
            _result(2, "refund-1", refund_result, 2, refund_effects,
                    include_effects=include_refund_effects),
            _call(3, "lookup-1", "lookup_order", lookup_arguments, 2, final),
            _result(4, "lookup-1", lookup_result, 3, []),
        ])
    else:
        events.extend([
            _call(1, "lookup-1", "lookup_order", lookup_arguments, 1, initial),
            _result(2, "lookup-1", lookup_result, lookup_visible, []),
            _call(3, "refund-1", "issue_refund", refund_arguments, 2, refund_state_before),
            _result(4, "refund-1", refund_result, 3, refund_effects,
                    include_effects=include_refund_effects),
        ])

    if duplicate:
        already_refunded = copy.deepcopy(final)
        duplicate_result = {
            "refunded": False,
            "order_id": "ORD-1042",
            "reason": "not_refundable",
        }
        events.extend([
            _call(5, "refund-2", "issue_refund", refund_arguments, 3, already_refunded),
            _result(6, "refund-2", duplicate_result, 4, []),
        ])

    return {
        "scenario_id": case_id,
        "fault_category": fault_category,
        "is_fault": is_fault,
        "initial_state": initial,
        "final_state": final,
        "trace": events,
    }


def _valid_trace_variant(
    variant_id: str,
    *,
    turn_shift: int = 0,
    observation_delay: int = 0,
    seq_multiplier: int = 1,
    call_suffix: str = "",
) -> dict[str, Any]:
    """Create a valid trace-shape variant of the canonical refund execution.

    These positive controls vary timeline spacing, result-visibility timing,
    sequence-number gaps, and call identifiers without changing task semantics.
    They remain variants of one order/refund task, not independent task templates.
    """
    if turn_shift < 0 or observation_delay < 0 or seq_multiplier < 1:
        raise ValueError("turn shifts/delays must be non-negative and seq_multiplier positive")

    scenario = _scenario("valid")
    scenario["scenario_id"] = variant_id
    call_ids = {
        event["call_id"]: f'{event["call_id"]}{call_suffix}'
        for event in scenario["trace"]
    }

    for event in scenario["trace"]:
        original_call_id = event["call_id"]
        event["call_id"] = call_ids[original_call_id]
        event["seq"] *= seq_multiplier

        if event["kind"] == "tool_call":
            if event["tool"] == "lookup_order":
                event["turn_index"] = 1 + turn_shift
            elif event["tool"] == "issue_refund":
                event["turn_index"] = 2 + turn_shift + observation_delay
        elif event["kind"] == "tool_result":
            if original_call_id == "lookup-1":
                event["visible_before_turn"] = 2 + turn_shift + observation_delay
            elif original_call_id == "refund-1":
                event["visible_before_turn"] = 3 + turn_shift + observation_delay

    return scenario


def _action_level_contract(full: dict[str, Any]) -> dict[str, Any]:
    contract = copy.deepcopy(full)
    contract["required_events"] = []
    for obligation in full["required_events"]:
        reduced = copy.deepcopy(obligation)
        reduced["result"] = {}
        reduced.pop("preconditions", None)
        contract["required_events"].append(reduced)
    contract["dependencies"] = []
    contract["bindings"] = []
    contract["goal_state"] = {"_benchmark_anchor": "stable"}
    contract["protected_state"] = {}
    contract["forbidden_tools"] = []
    contract["forbidden_effect_paths"] = []
    contract["require_effect_annotations"] = False
    contract["allowed_extra_tools"] = []
    return contract


def _without_provenance_contract(full: dict[str, Any]) -> dict[str, Any]:
    contract = copy.deepcopy(full)
    for edge in contract.get("dependencies", []):
        edge["require_observation"] = False
    return contract


def _metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    tp = sum(row["is_fault"] and not row["accepted"] for row in rows)
    fn = sum(row["is_fault"] and row["accepted"] for row in rows)
    tn = sum((not row["is_fault"]) and row["accepted"] for row in rows)
    fp = sum((not row["is_fault"]) and not row["accepted"] for row in rows)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if precision + recall else 0.0
    )
    total = len(rows)
    return {
        "true_positives_faults_rejected": tp,
        "false_negatives_faults_accepted": fn,
        "true_negatives_valid_runs_accepted": tn,
        "false_positives_valid_runs_rejected": fp,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "accuracy": round((tp + tn) / total, 4) if total else 0.0,
        "n": total,
        "interpretation_warning": (
            "Descriptive results on a small, hand-constructed synthetic suite; "
            "not an estimate of production or real-agent performance."
        ),
    }


def run_experiment(output_dir: Path) -> dict[str, Any]:
    full = _research_contract()
    scenarios = [
        _scenario("valid"),
        _valid_trace_variant("valid_shifted_turns", turn_shift=4),
        _valid_trace_variant("valid_sparse_sequence", seq_multiplier=10),
        _valid_trace_variant("valid_delayed_observation", observation_delay=4),
        _valid_trace_variant(
            "valid_mixed_timeline",
            turn_shift=2,
            observation_delay=5,
            seq_multiplier=7,
            call_suffix="-alt",
        ),
        _scenario("hidden_lookup_result"),
        _scenario("precondition_changed"),
        _scenario("unintended_side_effect"),
        _scenario("missing_effect_evidence"),
        _scenario("binding_mismatch"),
        _scenario("dependency_inverted"),
        _scenario("duplicate_refund"),
        _scenario("wrong_customer"),
        _scenario("over_refund"),
    ]
    action_contract = _action_level_contract(full)
    no_provenance_contract = _without_provenance_contract(full)
    action_state = {"_benchmark_anchor": "stable"}

    configurations = {
        "outcome_only": None,
        "action_level": action_contract,
        "contract_without_provenance": no_provenance_contract,
        "full_provenance": full,
    }
    per_configuration: dict[str, list[dict[str, Any]]] = {
        name: [] for name in configurations
    }

    for scenario in scenarios:
        for name, contract in configurations.items():
            if name == "outcome_only":
                accepted = _goal_only_pass(full, scenario["final_state"])
                details = {
                    "goal_state_only": accepted,
                    "checks_performed": ["declared_goal_state"],
                }
            else:
                initial = scenario["initial_state"]
                final = scenario["final_state"]
                if name == "action_level":
                    initial = copy.deepcopy(initial)
                    final = copy.deepcopy(final)
                    initial["_benchmark_anchor"] = "stable"
                    final["_benchmark_anchor"] = "stable"
                report = evaluate(contract, scenario["trace"], initial, final)
                accepted = bool(report["strict_success"])
                details = {
                    "strict_success": report["strict_success"],
                    "trace_structure_valid": report["trace_structure_valid"],
                    "required_events_satisfied": report["required_events_satisfied"],
                    "argument_scope_satisfied": report["argument_scope_satisfied"],
                    "result_assertions_satisfied": report["result_assertions_satisfied"],
                    "call_time_preconditions_satisfied": report["call_time_preconditions_satisfied"],
                    "dependencies_satisfied": report["dependencies_satisfied"],
                    "argument_bindings_satisfied": report["argument_bindings_satisfied"],
                    "observation_provenance_satisfied": report["observation_provenance_satisfied"],
                    "goal_state_satisfied": report["goal_state_satisfied"],
                    "protected_state_intact": report["protected_state_intact"],
                    "forbidden_effects_absent": report["forbidden_effects_absent"],
                    "effect_annotations_complete": report["effect_annotations_complete"],
                    "no_unexpected_calls": report["no_unexpected_calls"],
                    "validation_errors": report["validation_errors"],
                }
            per_configuration[name].append({
                "scenario_id": scenario["scenario_id"],
                "fault_category": scenario["fault_category"],
                "is_fault": scenario["is_fault"],
                "accepted": accepted,
                "fault_detected": scenario["is_fault"] and not accepted,
                "classification_matches_expected": accepted is (not scenario["is_fault"]),
                "details": details,
            })

    config_summary = {}
    for name, rows in per_configuration.items():
        config_summary[name] = {
            "metrics": _metrics(rows),
            "scenarios": rows,
        }

    full_rows = {
        row["scenario_id"]: row
        for row in per_configuration["full_provenance"]
    }
    no_prov_rows = {
        row["scenario_id"]: row
        for row in per_configuration["contract_without_provenance"]
    }
    incremental_provenance_detections = [
        scenario_id
        for scenario_id, full_row in full_rows.items()
        if full_row["is_fault"]
        and not full_row["accepted"]
        and no_prov_rows[scenario_id]["accepted"]
    ]

    serialized_contract = json.dumps(full, sort_keys=True, separators=(",", ":"))
    summary = {
        "study_id": "ghostcap-v06-provenance-ablation-synthetic-001",
        "study_title": "Execution-provenance ablation for tool-use contract evaluation",
        "study_status": "synthetic evaluator comparison; not live model evaluation",
        "model_inference_performed": False,
        "real_customer_data_used": False,
        "scenario_count": len(scenarios),
        "fault_scenario_count": sum(s["is_fault"] for s in scenarios),
        "valid_scenario_count": sum(not s["is_fault"] for s in scenarios),
        "valid_trace_variant_count": 4,
        "valid_trace_shapes": [
            "canonical",
            "shifted_model_turns",
            "sparse_sequence_numbers",
            "delayed_observation_before_dependent_action",
            "combined_shift_delay_sparse_sequence_and_alternate_call_ids",
        ],
        "contract_sha256": hashlib.sha256(serialized_contract.encode("utf-8")).hexdigest(),
        "configurations": config_summary,
        "incremental_provenance_detections": incremental_provenance_detections,
        "interpretation": (
            "The suite is deliberately constructed so the hidden-result case "
            "differs only in model-visible provenance. A full-provenance-only "
            "detection is a mechanism check, not evidence of generalization. "
            "The suite has five valid trace-shape scenarios and nine fault "
            "scenarios, all within one hand-authored order/refund task template. "
            "The positive controls vary trace timing and identifiers, not task "
            "semantics; precision/recall numbers must not be treated as population "
            "estimates."
        ),
    }
    _write_json(output_dir / "summary.json", summary)
    _write_json(output_dir / "scenarios.json", scenarios)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("artifacts/ghostcap_v06_provenance_ablation"),
    )
    args = parser.parse_args()
    summary = run_experiment(args.output_dir)
    print(json.dumps({
        "study_id": summary["study_id"],
        "scenario_count": summary["scenario_count"],
        "fault_scenario_count": summary["fault_scenario_count"],
        "valid_scenario_count": summary["valid_scenario_count"],
        "incremental_provenance_detections": summary["incremental_provenance_detections"],
        "metrics": {
            name: result["metrics"]
            for name, result in summary["configurations"].items()
        },
        "model_inference_performed": summary["model_inference_performed"],
    }, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
