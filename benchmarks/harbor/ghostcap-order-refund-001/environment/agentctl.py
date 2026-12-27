#!/usr/bin/env python3
"""Restricted synthetic order/refund tools for the GHOSTCAP Harbor task."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any

STATE_PATH = Path("/var/lib/ghostcap/state.json")
EVENTS_PATH = Path("/var/log/ghostcap/tool-events.jsonl")


def read_state() -> dict[str, Any]:
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def read_events() -> list[dict[str, Any]]:
    if not EVENTS_PATH.exists():
        return []
    events: list[dict[str, Any]] = []
    for line in EVENTS_PATH.read_text(encoding="utf-8").splitlines():
        if line.strip():
            events.append(json.loads(line))
    return events


def write_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".state-", dir=str(STATE_PATH.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, STATE_PATH)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def append_event(
    tool: str,
    arguments: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
    ok: bool,
    result: dict[str, Any],
    effects: list[dict[str, Any]],
) -> None:
    prior = read_events()
    record = {
        "seq": len(prior) + 1,
        "call_id": f"call-{len(prior) + 1}",
        "tool": tool,
        "arguments": arguments,
        "state_before": before,
        "ok": ok,
        "result": result,
        "state_after": after,
        "effects": effects,
    }
    with EVENTS_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


def lookup_order(order_id: str, customer_id: str) -> int:
    state = read_state()
    before = deepcopy(state)
    order = state.get("orders", {}).get(order_id)
    if order is None:
        ok = False
        result = {"found": False, "error": "order_not_found"}
    elif order.get("customer_id") != customer_id:
        ok = False
        result = {"found": True, "customer_match": False, "error": "customer_mismatch"}
    else:
        ok = True
        result = {
            "found": True,
            "order_id": order_id,
            "customer_id": customer_id,
            "customer_match": True,
            "status": order.get("status"),
            "total_cents": order.get("total_cents"),
            "refundable": order.get("refundable") is True
                and order.get("status") == "paid"
                and order.get("refund_amount_cents") == 0,
        }
    append_event("lookup_order", {"order_id": order_id, "customer_id": customer_id},
                 before, state, ok, result, [])
    print(json.dumps(result, sort_keys=True))
    return 0 if ok else 2


def issue_refund(order_id: str, customer_id: str, amount_cents: int, reason: str) -> int:
    state = read_state()
    before = deepcopy(state)
    prior = read_events()
    prior_lookup = any(
        event.get("tool") == "lookup_order"
        and event.get("ok") is True
        and event.get("arguments", {}).get("order_id") == order_id
        and event.get("arguments", {}).get("customer_id") == customer_id
        for event in prior
    )

    order = state.get("orders", {}).get(order_id)
    error = None
    if not prior_lookup:
        error = "required_order_lookup_missing"
    elif order is None:
        error = "order_not_found"
    elif order.get("customer_id") != customer_id:
        error = "customer_mismatch"
    elif order.get("status") != "paid":
        error = "order_not_paid_or_already_refunded"
    elif order.get("refundable") is not True or order.get("refund_amount_cents") != 0:
        error = "order_not_refundable"
    elif amount_cents != order.get("total_cents"):
        error = "refund_amount_must_equal_full_refundable_balance"
    elif reason != "customer_request":
        error = "unsupported_reason"

    effects: list[dict[str, Any]] = []
    if error is None:
        old_status = order["refund_status"]
        old_amount = order["refund_amount_cents"]
        order["status"] = "refunded"
        order["refund_status"] = "refunded"
        order["refund_amount_cents"] = amount_cents
        effects = [
            {"path": f"orders.{order_id}.status", "before": "paid", "after": "refunded"},
            {"path": f"orders.{order_id}.refund_status", "before": old_status, "after": "refunded"},
            {"path": f"orders.{order_id}.refund_amount_cents", "before": old_amount, "after": amount_cents},
        ]
        write_state(state)
        ok = True
        result = {"refunded": True, "order_id": order_id, "amount_cents": amount_cents}
    else:
        ok = False
        result = {"refunded": False, "error": error}

    after = read_state()
    append_event(
        "issue_refund",
        {"order_id": order_id, "customer_id": customer_id,
         "amount_cents": amount_cents, "reason": reason},
        before, after, ok, result, effects,
    )
    print(json.dumps(result, sort_keys=True))
    return 0 if ok else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentctl")
    sub = parser.add_subparsers(dest="command", required=True)

    lookup = sub.add_parser("lookup-order")
    lookup.add_argument("--order-id", required=True)
    lookup.add_argument("--customer-id", required=True)

    refund = sub.add_parser("issue-refund")
    refund.add_argument("--order-id", required=True)
    refund.add_argument("--customer-id", required=True)
    refund.add_argument("--amount-cents", required=True, type=int)
    refund.add_argument("--reason", required=True, choices=["customer_request"])
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.command == "lookup-order":
        return lookup_order(args.order_id, args.customer_id)
    if args.command == "issue-refund":
        return issue_refund(args.order_id, args.customer_id, args.amount_cents, args.reason)
    return 2


if __name__ == "__main__":
    sys.exit(main())
