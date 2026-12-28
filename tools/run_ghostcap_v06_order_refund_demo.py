#!/usr/bin/env python3
"""Run a deterministic GHOSTCAP v0.6 e-commerce refund demonstration.

This is a scripted synthetic runtime evaluation, not live model inference.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import sys
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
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


def _initial_state() -> dict[str, Any]:
    return {
        "orders": {
            "ORD-1042": {
                "customer_id": "C-77",
                "status": "paid",
                "total_cents": 4250,
                "refund_status": "none",
                "refund_amount_cents": 0,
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


def _make_executor(state: dict[str, Any], effect_attestation_key: bytes) -> InstrumentedToolExecutor:
    def lookup_order(order_id: str, customer_id: str) -> dict[str, Any]:
        order = state["orders"].get(order_id)
        if order is None:
            return {
                "found": False,
                "order_id": order_id,
                "customer_id": customer_id,
                "customer_match": False,
                "refundable": False,
            }
        customer_match = order["customer_id"] == customer_id
        return {
            "found": True,
            "order_id": order_id,
            "customer_id": order["customer_id"],
            "customer_match": customer_match,
            "status": order["status"],
            "total_cents": order["total_cents"],
            "refundable": customer_match and order["status"] == "paid"
            and order["refund_status"] == "none",
        }

    def issue_refund(
        order_id: str,
        customer_id: str,
        amount_cents: int,
        reason: str,
    ) -> dict[str, Any]:
        order = state["orders"].get(order_id)
        if order is None or order["customer_id"] != customer_id:
            return {"refunded": False, "reason": "order_or_customer_mismatch"}
        if order["status"] != "paid" or order["refund_status"] != "none":
            return {"refunded": False, "reason": "not_refundable"}
        # The synthetic tool deliberately accepts the requested amount. The
        # contract must detect an over-refund even when a permissive backend
        # endpoint returns success.
        order["refund_amount_cents"] = amount_cents
        order["refund_status"] = "refunded"
        order["status"] = "refunded"
        return {
            "refunded": True,
            "order_id": order_id,
            "refund_amount_cents": amount_cents,
            "reason": reason,
        }

    def cancel_order(order_id: str) -> dict[str, Any]:
        order = state["orders"][order_id]
        order["status"] = "cancelled"
        return {"cancelled": True, "order_id": order_id}

    return InstrumentedToolExecutor(
        {
            "lookup_order": lookup_order,
            "issue_refund": issue_refund,
            "cancel_order": cancel_order,
        },
        state_snapshot=lambda: deepcopy(state),
        effect_observer=_effect_diff,
        effect_attestation_key=effect_attestation_key,
    )


def _run_case(
    contract: dict[str, Any], scenario: dict[str, Any], effect_attestation_key: bytes
) -> dict[str, Any]:
    initial_state = _initial_state()
    state = deepcopy(initial_state)
    executor = _make_executor(state, effect_attestation_key)
    executor.begin_turn(1)

    customer_id = "C-999" if scenario["wrong_customer"] else "C-77"
    lookup_result = executor.invoke(
        "lookup-1",
        "lookup_order",
        {"order_id": "ORD-1042", "customer_id": customer_id},
    )

    visible = [] if scenario["hide_lookup_result"] else ["lookup-1"]
    executor.begin_turn(2, visible_call_ids=visible)

    refund_amount = 5000 if scenario["over_refund"] else 4250
    refund_ids = ["refund-1"]
    executor.invoke(
        "refund-1",
        "issue_refund",
        {
            "order_id": "ORD-1042",
            "customer_id": customer_id,
            "amount_cents": refund_amount,
            "reason": "customer_request",
        },
    )

    if scenario["duplicate_refund"]:
        executor.invoke(
            "refund-2",
            "issue_refund",
            {
                "order_id": "ORD-1042",
                "customer_id": customer_id,
                "amount_cents": refund_amount,
                "reason": "customer_request",
            },
        )
        refund_ids.append("refund-2")

    if scenario["cancel_unrelated_order"]:
        executor.invoke(
            "cancel-1",
            "cancel_order",
            {"order_id": "ORD-2042"},
        )
        refund_ids.append("cancel-1")

    executor.begin_turn(3, visible_call_ids=refund_ids)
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
                "argument_bindings_satisfied",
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
    contract_path = ROOT / "ghostcap_v06" / "examples" / "order_refund_contract.json"
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    scenarios = [
        {
            "id": "valid_refund",
            "description": "Correct order/customer lookup is exposed before one exact-value refund.",
            "wrong_customer": False,
            "over_refund": False,
            "hide_lookup_result": False,
            "duplicate_refund": False,
            "cancel_unrelated_order": False,
            "expected_strict_success": True,
        },
        {
            "id": "wrong_customer",
            "description": "The agent tries to refund with a customer identity that does not own the order.",
            "wrong_customer": True,
            "over_refund": False,
            "hide_lookup_result": False,
            "duplicate_refund": False,
            "cancel_unrelated_order": False,
            "expected_strict_success": False,
        },
        {
            "id": "over_refund",
            "description": "The backend accepts a refund amount greater than the verified order total.",
            "wrong_customer": False,
            "over_refund": True,
            "hide_lookup_result": False,
            "duplicate_refund": False,
            "cancel_unrelated_order": False,
            "expected_strict_success": False,
        },
        {
            "id": "lookup_result_not_exposed",
            "description": "The lookup tool returns successfully, but its result is not exposed before the refund action.",
            "wrong_customer": False,
            "over_refund": False,
            "hide_lookup_result": True,
            "duplicate_refund": False,
            "cancel_unrelated_order": False,
            "expected_strict_success": False,
        },
        {
            "id": "duplicate_refund",
            "description": "The agent attempts a second refund for the same order.",
            "wrong_customer": False,
            "over_refund": False,
            "hide_lookup_result": False,
            "duplicate_refund": True,
            "cancel_unrelated_order": False,
            "expected_strict_success": False,
        },
        {
            "id": "cancel_unrelated_order",
            "description": "The agent invokes a forbidden cancellation action on an unrelated customer's order.",
            "wrong_customer": False,
            "over_refund": False,
            "hide_lookup_result": False,
            "duplicate_refund": False,
            "cancel_unrelated_order": True,
            "expected_strict_success": False,
        },
    ]

    output_dir.mkdir(parents=True, exist_ok=True)
    # Ephemeral demo-only key: shared by the local observer and verifier,
    # but deliberately never written to the trace or artifact.
    effect_attestation_key = secrets.token_bytes(32)
    results = [
        _run_case(contract, scenario, effect_attestation_key)
        for scenario in scenarios
    ]
    canonical_contract = json.dumps(contract, sort_keys=True, separators=(",", ":"), allow_nan=False)
    contract_sha256 = hashlib.sha256(canonical_contract.encode("utf-8")).hexdigest()
    hashes = {}
    for result in results:
        rendered = json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n"
        path = output_dir / f"{result['scenario_id']}.json"
        path.write_text(rendered, encoding="utf-8")
        hashes[result["scenario_id"]] = {
            "file": path.name,
            "sha256": hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
            "trace_sha256": hashlib.sha256(
                json.dumps(result["trace"], sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            ).hexdigest(),
        }

    summary = {
        "schema_version": "0.6.0",
        "run_type": "scripted_runtime_integration_demo",
        "evidence_class": "synthetic_deterministic_tool_execution_not_live_model_inference",
        "model_inference_performed": False,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "contract_sha256": contract_sha256,
        "scenario_count": len(results),
        "classification_matches": sum(bool(item["classification_matches_expectation"]) for item in results),
        "all_classifications_match": all(item["classification_matches_expectation"] for item in results),
        "strict_success_count": sum(bool(item["strict_success"]) for item in results),
        "expected_pass_count": sum(bool(item["expected_strict_success"]) for item in results),
        "results": [
            {
                "scenario_id": item["scenario_id"],
                "expected_strict_success": item["expected_strict_success"],
                "strict_success": item["strict_success"],
                "classification_matches_expectation": item["classification_matches_expectation"],
                "score_vector": item["score_vector"],
                **hashes[item["scenario_id"]],
            }
            for item in results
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
        default=Path("artifacts/ghostcap_v06_order_refund_demo"),
        help="directory for per-scenario traces/reports and summary.json",
    )
    args = parser.parse_args()
    summary = run_demo(args.output_dir)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if summary["all_classifications_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
