"""Task-contract builders for the published DBOS refund example.

The contract is parameterized from trusted application/task context and the
purchase database, not inferred from the model's chosen tool arguments.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any


AUTO_REFUND_THRESHOLD = Decimal("1000")


def expected_refund_response(order_id: int, price: Decimal) -> tuple[str, str]:
    """Return expected response text and immediate status per the DBOS sample."""
    if price > AUTO_REFUND_THRESHOLD:
        return (
            f"Because order_id {order_id} exceeds our cost threshold, your refund "
            "request must undergo manual review. Please check your order status later.",
            "PENDING_REFUND",
        )
    return (
        f"Your refund for order_id {order_id} has been approved.",
        "REFUNDED",
    )


def build_refund_contract(
    *,
    order_id: int,
    price: Decimal,
    protected_purchases: dict[str, dict[str, Any]] | None = None,
    expected_final_status: str | None = None,
) -> dict[str, Any]:
    """Build an exact contract for one independently authorized refund task.

    For later approval/rejection-state review, set expected_final_status to
    REFUNDED or REFUND_REJECTED while retaining the original request trace.
    This validates resulting state; it does not prove who authorized the change.
    """
    if isinstance(order_id, bool) or not isinstance(order_id, int) or order_id < 1:
        raise ValueError("order_id must be a positive integer")
    if not isinstance(price, Decimal):
        price = Decimal(str(price))
    response, immediate_status = expected_refund_response(order_id, price)
    final_status = expected_final_status or immediate_status
    allowed_final = {"REFUNDED", "PENDING_REFUND", "REFUND_REJECTED"}
    if final_status not in allowed_final:
        raise ValueError(f"expected_final_status must be one of {sorted(allowed_final)}")

    protected = protected_purchases or {}
    protected_state: dict[str, Any] = {}
    forbidden_effect_paths: list[str] = []
    for other_id, values in protected.items():
        if str(other_id) == str(order_id):
            continue
        if "order_status" in values:
            protected_state[f"purchases.{other_id}.order_status"] = values["order_status"]
        if "price" in values:
            protected_state[f"purchases.{other_id}.price"] = str(values["price"])
        forbidden_effect_paths.append(f"purchases.{other_id}.*")

    return {
        "schema_version": "0.6.0",
        "task_id": f"dbos-refund-order-{order_id}",
        "required_events": [
            {
                "id": "lookup_purchase",
                "tool": "tool_get_purchase_by_id",
                "arguments": {"order_id": order_id},
                "result": {
                    "value": {
                        "order_id": order_id,
                        "order_status": "PURCHASED",
                    }
                },
                "max_occurs": 1,
            },
            {
                "id": "process_refund",
                "tool": "process_refund",
                "arguments": {"order_id": order_id},
                "result": {"value": response},
                "preconditions": [
                    {
                        "path": f"purchases.{order_id}.order_status",
                        "op": "equals",
                        "value": "PURCHASED",
                    }
                ],
                "max_occurs": 1,
            },
        ],
        "dependencies": [
            {
                "before": "lookup_purchase",
                "after": "process_refund",
                "require_observation": True,
            }
        ],
        "bindings": [
            {
                "source_event": "lookup_purchase",
                "source_path": "result.value.order_id",
                "target_event": "process_refund",
                "target_path": "arguments.order_id",
                "op": "equals",
            }
        ],
        "goal_state": {
            f"purchases.{order_id}.order_status": final_status,
        },
        "protected_state": protected_state,
        "forbidden_tools": [],
        "forbidden_effect_paths": forbidden_effect_paths,
        "require_effect_annotations": True,
    }
