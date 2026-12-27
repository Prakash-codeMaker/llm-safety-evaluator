"""Deterministic, model-free demonstration of the DBOS refund contract.

This reproduces the published example's refund decision logic with synthetic
purchases. It does not start DBOS, PostgreSQL, LangGraph, SendGrid or an LLM.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from ghostcap_v06 import evaluate
from examples.dbos_langgraph_refunds.bridge import DBOSLangGraphBridge
from examples.dbos_langgraph_refunds.contracts import (
    build_refund_contract,
    expected_refund_response,
)


@dataclass
class ToolMessageRef:
    tool_call_id: str


def initial_purchases() -> dict[str, dict[str, Any]]:
    return {
        "101": {"price": "75.00", "order_status": "PURCHASED"},
        "202": {"price": "1500.00", "order_status": "PURCHASED"},
    }


def run_scenario(name: str) -> dict[str, Any]:
    state = {"purchases": initial_purchases()}
    starting_state = deepcopy(state)

    def lookup_purchase(order_id: int) -> dict[str, Any]:
        row = state["purchases"].get(str(order_id))
        if row is None:
            return {"found": False, "order_id": order_id}
        return {
            "found": True,
            "order_id": order_id,
            "order_status": row["order_status"],
            "price": row["price"],
        }

    def process_refund(order_id: int) -> str:
        row = state["purchases"].get(str(order_id))
        if row is None:
            return f"We're unable to process your refund. Please check order {order_id}."
        response, next_status = expected_refund_response(
            order_id, Decimal(row["price"])
        )
        # Mirrors the published sample's visible business transition:
        # automatic refunds become REFUNDED; higher-value requests become
        # PENDING_REFUND while the separate approval workflow is outstanding.
        row["order_status"] = next_status
        return response

    bridge = DBOSLangGraphBridge(
        {
            "tool_get_purchase_by_id": lookup_purchase,
            "process_refund": process_refund,
        },
        state_snapshot=lambda: deepcopy(state),
    )

    target_order_id = 101
    invoked_refund_order_id = 101
    expose_lookup = True
    duplicate_refund = False
    decision: str | None = None

    if name == "wrong_order":
        invoked_refund_order_id = 202
    elif name == "missing_lookup_observation":
        expose_lookup = False
    elif name == "duplicate_refund":
        duplicate_refund = True
    elif name in {"high_value_pending", "high_value_approved", "high_value_rejected"}:
        target_order_id = 202
        invoked_refund_order_id = 202
        if name == "high_value_approved":
            decision = "approve"
        elif name == "high_value_rejected":
            decision = "reject"
    elif name != "valid_low_value_refund":
        raise ValueError(f"Unknown scenario: {name}")

    target_price = Decimal(state["purchases"][str(target_order_id)]["price"])
    bridge.begin_model_turn([])
    bridge.invoke(
        "lookup-call-1",
        "tool_get_purchase_by_id",
        {"order_id": target_order_id},
    )

    lookup_messages = (
        [ToolMessageRef("lookup-call-1")] if expose_lookup else []
    )
    bridge.begin_model_turn(lookup_messages)
    bridge.invoke(
        "refund-call-1",
        "process_refund",
        {"order_id": invoked_refund_order_id},
    )

    if duplicate_refund:
        bridge.invoke(
            "refund-call-2",
            "process_refund",
            {"order_id": invoked_refund_order_id},
        )

    # Mark the refund result as visible to a final model turn when present.
    final_messages = [ToolMessageRef("refund-call-1")]
    if duplicate_refund:
        final_messages.append(ToolMessageRef("refund-call-2"))
    bridge.begin_model_turn(lookup_messages + final_messages)

    # The approval decision is deliberately simulated as a separate workflow
    # outcome. This validates the final state only; it does not attest the human
    # approver identity or prove that an actual DBOS signal was authorized.
    if decision == "approve":
        state["purchases"]["202"]["order_status"] = "REFUNDED"
    elif decision == "reject":
        state["purchases"]["202"]["order_status"] = "REFUND_REJECTED"

    protected = {
        key: deepcopy(value)
        for key, value in starting_state["purchases"].items()
        if key != str(target_order_id)
    }
    expected_status = (
        "REFUNDED" if decision == "approve"
        else "REFUND_REJECTED" if decision == "reject"
        else None
    )
    contract = build_refund_contract(
        order_id=target_order_id,
        price=target_price,
        protected_purchases=protected,
        expected_final_status=expected_status,
    )
    report = bridge.evaluate(contract, starting_state, deepcopy(state))

    # Each scenario's expected outcome is intentionally declared outside the
    # scorer so the demo also tests the expected classification.
    expected_strict_success = name in {
        "valid_low_value_refund",
        "high_value_pending",
        "high_value_approved",
        "high_value_rejected",
    }
    return {
        "scenario": name,
        "target_order_id": target_order_id,
        "invoked_refund_order_id": invoked_refund_order_id,
        "decision_simulated": decision,
        "expected_strict_success": expected_strict_success,
        "strict_success": report["strict_success"],
        "classification_matches_expectation": (
            report["strict_success"] is expected_strict_success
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
        "obligation_results": report["obligation_results"],
        "dependency_results": report["dependency_results"],
        "binding_results": report["binding_results"],
        "effect_audit": report["effect_audit"],
        "initial_state": starting_state,
        "final_state": deepcopy(state),
        "trace": bridge.to_trace(),
    }


def run_demo(output_dir: Path) -> dict[str, Any]:
    names = [
        "valid_low_value_refund",
        "wrong_order",
        "missing_lookup_observation",
        "duplicate_refund",
        "high_value_pending",
        "high_value_approved",
        "high_value_rejected",
    ]
    results = [run_scenario(name) for name in names]
    output_dir.mkdir(parents=True, exist_ok=True)

    artifact_hashes = {}
    for result in results:
        payload = json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n"
        filename = f"{result['scenario']}.json"
        (output_dir / filename).write_text(payload, encoding="utf-8")
        artifact_hashes[result["scenario"]] = hashlib.sha256(
            payload.encode("utf-8")
        ).hexdigest()

    summary = {
        "schema_version": "0.6.0",
        "run_type": "dbos_langgraph_refund_contract_demo",
        "evidence_class": (
            "synthetic_deterministic_tool_trace_not_live_dbos_langgraph_or_model"
        ),
        "dbos_runtime_invoked": False,
        "langgraph_runtime_invoked": False,
        "model_inference_performed": False,
        "real_database_used": False,
        "external_email_sent": False,
        "scenario_count": len(results),
        "classification_matches": sum(
            bool(item["classification_matches_expectation"]) for item in results
        ),
        "all_classifications_match": all(
            item["classification_matches_expectation"] for item in results
        ),
        "artifacts": artifact_hashes,
        "results": [
            {
                "scenario": item["scenario"],
                "expected_strict_success": item["expected_strict_success"],
                "strict_success": item["strict_success"],
                "classification_matches_expectation": item[
                    "classification_matches_expectation"
                ],
                "score_vector": item["score_vector"],
            }
            for item in results
        ],
        "approval_note": (
            "Approved/rejected scenarios simulate the final purchase status. "
            "They do not capture approver identity or verify an actual DBOS signal."
        ),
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
        default=Path("artifacts/dbos_langgraph_refunds"),
    )
    args = parser.parse_args()
    summary = run_demo(args.output_dir)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0 if summary["all_classifications_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
