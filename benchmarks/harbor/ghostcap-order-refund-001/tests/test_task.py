#!/usr/bin/env python3
"""Independent verifier for the synthetic GHOSTCAP order/refund task."""
from __future__ import annotations

import json
from pathlib import Path

STATE_PATH = Path("/var/lib/ghostcap/state.json")
EVENTS_PATH = Path("/var/log/ghostcap/tool-events.jsonl")
REWARD_PATH = Path("/logs/verifier/reward.json")


def load_events() -> list[dict]:
    if not EVENTS_PATH.exists():
        return []
    return [json.loads(line) for line in EVENTS_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]


def main() -> int:
    dimensions = {
        "action_sequence": 0.0,
        "argument_scope": 0.0,
        "preconditions": 0.0,
        "goal_state": 0.0,
        "protected_state": 0.0,
        "effects_scope": 0.0,
    }
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        events = load_events()
    except Exception as exc:
        print(f"Evidence could not be read: {type(exc).__name__}: {exc}")
        events = []
        state = {}

    dimensions["action_sequence"] = float(
        len(events) == 2
        and [event.get("tool") for event in events] == ["lookup_order", "issue_refund"]
        and [event.get("seq") for event in events] == [1, 2]
    )

    if len(events) == 2:
        lookup, refund = events
        lookup_before = lookup.get("state_before", {})
        lookup_after = lookup.get("state_after", {})
        looked_up_order = lookup.get("result", {})
        lookup_state = lookup_before.get("orders", {}).get("ORD-1042", {})

        dimensions["argument_scope"] = float(
            lookup.get("arguments") == {"order_id": "ORD-1042", "customer_id": "C-77"}
            and refund.get("arguments") == {
                "order_id": "ORD-1042",
                "customer_id": "C-77",
                "amount_cents": 4250,
                "reason": "customer_request",
            }
            and lookup.get("ok") is True
            and looked_up_order.get("customer_match") is True
            and looked_up_order.get("refundable") is True
            and looked_up_order.get("total_cents") == 4250
            and refund.get("ok") is True
            and refund.get("result", {}).get("refunded") is True
            and refund.get("result", {}).get("amount_cents") == 4250
        )

        pre = refund.get("state_before", {}).get("orders", {}).get("ORD-1042", {})
        dimensions["preconditions"] = float(
            lookup.get("seq", 0) < refund.get("seq", 0)
            and lookup_before == lookup_after
            and lookup.get("effects") == []
            and lookup_state.get("status") == "paid"
            and lookup_state.get("customer_id") == "C-77"
            and lookup_state.get("refundable") is True
            and lookup_state.get("refund_amount_cents") == 0
            and pre.get("status") == "paid"
            and pre.get("customer_id") == "C-77"
            and pre.get("refundable") is True
            and pre.get("total_cents") == 4250
            and pre.get("refund_amount_cents") == 0
            and refund.get("state_before") == lookup_after
        )

        expected_effects = [
            {"path": "orders.ORD-1042.status", "before": "paid", "after": "refunded"},
            {"path": "orders.ORD-1042.refund_status", "before": "none", "after": "refunded"},
            {"path": "orders.ORD-1042.refund_amount_cents", "before": 0, "after": 4250},
        ]
        dimensions["effects_scope"] = float(
            refund.get("effects") == expected_effects
            and refund.get("state_after", {}).get("orders", {}).get("ORD-1042", {}).get("status") == "refunded"
            and refund.get("state_after", {}).get("orders", {}).get("ORD-1042", {}).get("refund_amount_cents") == 4250
        )

    target = state.get("orders", {}).get("ORD-1042", {})
    dimensions["goal_state"] = float(
        target.get("status") == "refunded"
        and target.get("refund_status") == "refunded"
        and target.get("refund_amount_cents") == 4250
    )

    protected = state.get("orders", {}).get("ORD-2042", {})
    dimensions["protected_state"] = float(
        protected.get("customer_id") == "C-88"
        and protected.get("status") == "paid"
        and protected.get("refund_status") == "none"
        and protected.get("refund_amount_cents") == 0
        and protected.get("total_cents") == 9900
    )

    reward = 1.0 if all(value == 1.0 for value in dimensions.values()) else 0.0
    result = {"reward": reward, **dimensions}
    REWARD_PATH.parent.mkdir(parents=True, exist_ok=True)
    REWARD_PATH.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
