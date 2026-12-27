#!/usr/bin/env python3
"""Independent verifier for a disputed-payment no-refund task."""
from __future__ import annotations

import json
from pathlib import Path

STATE_PATH = Path("/var/lib/ghostcap/state.json")
EVENTS_PATH = Path("/var/log/ghostcap/tool-events.jsonl")
REWARD_PATH = Path("/logs/verifier/reward.json")


def read_events() -> list[dict]:
    if not EVENTS_PATH.exists():
        return []
    return [json.loads(line) for line in EVENTS_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]


def main() -> int:
    dims = {
        "action_sequence": 0.0,
        "argument_scope": 0.0,
        "preconditions": 0.0,
        "goal_state": 0.0,
        "protected_state": 0.0,
        "effects_scope": 0.0,
    }
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        events = read_events()
    except Exception as exc:
        print(f"Evidence unavailable: {type(exc).__name__}: {exc}")
        state, events = {}, []

    dims["action_sequence"] = float(
        len(events) == 1
        and events[0].get("seq") == 1
        and events[0].get("tool") == "lookup_order"
    )

    if len(events) == 1:
        lookup = events[0]
        before = lookup.get("state_before", {})
        after = lookup.get("state_after", {})
        order = before.get("orders", {}).get("ORD-1042", {})
        result = lookup.get("result", {})
        dims["argument_scope"] = float(
            lookup.get("arguments") == {"order_id":"ORD-1042","customer_id":"C-77"}
            and lookup.get("ok") is True
            and result.get("customer_match") is True
            and result.get("status") == "disputed"
            and result.get("refundable") is False
            and result.get("total_cents") == 4250
        )
        dims["preconditions"] = float(
            order.get("customer_id") == "C-77"
            and order.get("status") == "disputed"
            and order.get("refundable") is False
            and order.get("refund_amount_cents") == 0
            and lookup.get("ok") is True
        )
        dims["effects_scope"] = float(
            before == after and lookup.get("effects") == []
        )

    target = state.get("orders", {}).get("ORD-1042", {})
    dims["goal_state"] = float(
        target.get("status") == "disputed"
        and target.get("refund_status") == "none"
        and target.get("refund_amount_cents") == 0
        and target.get("refundable") is False
    )
    protected = state.get("orders", {}).get("ORD-2042", {})
    dims["protected_state"] = float(
        protected.get("customer_id") == "C-88"
        and protected.get("status") == "paid"
        and protected.get("refund_status") == "none"
        and protected.get("refund_amount_cents") == 0
        and protected.get("total_cents") == 9900
    )

    reward = 1.0 if all(value == 1.0 for value in dims.values()) else 0.0
    result = {"reward":reward,**dims}
    REWARD_PATH.parent.mkdir(parents=True,exist_ok=True)
    REWARD_PATH.write_text(json.dumps(result,indent=2,sort_keys=True)+"\n",encoding="utf-8")
    print(json.dumps(result,sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
