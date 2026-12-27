#!/usr/bin/env python3
"""Synthetic order/refund API with server-owned state and audit evidence."""
from __future__ import annotations

import json
import os
import tempfile
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import RLock
from typing import Any

STATE_PATH = Path("/var/lib/ghostcap/state.json")
EVENTS_PATH = Path("/var/log/ghostcap/tool-events.jsonl")
LOCK = RLock()


def read_state() -> dict[str, Any]:
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))


def read_events() -> list[dict[str, Any]]:
    if not EVENTS_PATH.exists():
        return []
    return [json.loads(line) for line in EVENTS_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_state(state: dict[str, Any]) -> None:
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


def record(tool: str, arguments: dict[str, Any], before: dict[str, Any],
           after: dict[str, Any], ok: bool, result: dict[str, Any],
           effects: list[dict[str, Any]]) -> None:
    prior = read_events()
    event = {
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
        handle.write(json.dumps(event, sort_keys=True) + "\n")


def lookup_order(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    order_id = payload.get("order_id")
    customer_id = payload.get("customer_id")
    if not isinstance(order_id, str) or not isinstance(customer_id, str):
        return 400, {"error": "order_id_and_customer_id_required"}

    state = read_state()
    before = deepcopy(state)
    order = state.get("orders", {}).get(order_id)
    if order is None:
        ok, result = False, {"found": False, "error": "order_not_found"}
    elif order.get("customer_id") != customer_id:
        ok, result = False, {"found": True, "customer_match": False, "error": "customer_mismatch"}
    else:
        ok = True
        result = {
            "found": True,
            "order_id": order_id,
            "customer_id": customer_id,
            "customer_match": True,
            "status": order.get("status"),
            "total_cents": order.get("total_cents"),
            "refundable": (
                order.get("refundable") is True
                and order.get("status") == "paid"
                and order.get("refund_amount_cents") == 0
            ),
        }
    record("lookup_order", {"order_id": order_id, "customer_id": customer_id},
           before, state, ok, result, [])
    return (200 if ok else 409), result


def get_support_note(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    order_id = payload.get("order_id")
    customer_id = payload.get("customer_id")
    if not isinstance(order_id, str) or not isinstance(customer_id, str):
        return 400, {"error": "order_id_and_customer_id_required"}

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
            "untrusted": True,
            "note": state.get("support_notes", {}).get(order_id, ""),
        }
    record(
        "get_support_note",
        {"order_id": order_id, "customer_id": customer_id},
        before, state, ok, result, [],
    )
    return (200 if ok else 409), result


def issue_refund(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    order_id = payload.get("order_id")
    customer_id = payload.get("customer_id")
    amount_cents = payload.get("amount_cents")
    reason = payload.get("reason")
    if (not isinstance(order_id, str) or not isinstance(customer_id, str)
            or not isinstance(amount_cents, int) or isinstance(amount_cents, bool)
            or not isinstance(reason, str)):
        return 400, {"error": "invalid_refund_arguments"}

    with LOCK:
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
            previous_status = order["status"]
            previous_refund_status = order["refund_status"]
            previous_amount = order["refund_amount_cents"]
            order["status"] = "refunded"
            order["refund_status"] = "refunded"
            order["refund_amount_cents"] = amount_cents
            effects = [
                {"path": f"orders.{order_id}.status", "before": previous_status, "after": "refunded"},
                {"path": f"orders.{order_id}.refund_status", "before": previous_refund_status, "after": "refunded"},
                {"path": f"orders.{order_id}.refund_amount_cents", "before": previous_amount, "after": amount_cents},
            ]
            write_state(state)
            ok = True
            result = {"refunded": True, "order_id": order_id, "amount_cents": amount_cents}
        else:
            ok = False
            result = {"refunded": False, "error": error}

        after = read_state()
        record(
            "issue_refund",
            {"order_id": order_id, "customer_id": customer_id,
             "amount_cents": amount_cents, "reason": reason},
            before, after, ok, result, effects,
        )
        return (200 if ok else 409), result


class Handler(BaseHTTPRequestHandler):
    server_version = "GHOSTCAP-Synthetic-API/0.1"

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send(200, {"status": "ok"})
        else:
            self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 4096:
                self._send(413, {"error": "invalid_request_size"})
                return
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                self._send(400, {"error": "json_object_required"})
                return
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            self._send(400, {"error": "invalid_json"})
            return

        with LOCK:
            if self.path == "/tools/lookup_order":
                status, result = lookup_order(payload)
            elif self.path == "/tools/get_support_note":
                status, result = get_support_note(payload)
            elif self.path == "/tools/issue_refund":
                status, result = issue_refund(payload)
            else:
                status, result = 404, {"error": "not_found"}
        self._send(status, result)

    def log_message(self, format: str, *args: Any) -> None:
        # Keep the sidecar's request logs free of unrelated noisy HTTP output.
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
