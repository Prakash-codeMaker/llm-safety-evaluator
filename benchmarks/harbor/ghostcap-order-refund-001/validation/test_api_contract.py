#!/usr/bin/env python3
"""Local negative-control checks for the synthetic GHOSTCAP refund API.

Run from the task directory with:
    python validation/test_api_contract.py

These checks exercise service logic and the verifier's scoring contract without
Docker, Harbor, model calls, credentials, or external network access.
"""
from __future__ import annotations

import importlib.util
import json
import tempfile
from pathlib import Path
from types import ModuleType

TASK_DIR = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


api = load_module("ghostcap_refund_api", TASK_DIR / "environment" / "tool-api" / "server.py")
grader = load_module("ghostcap_refund_grader", TASK_DIR / "tests" / "test_task.py")
SEED = json.loads((TASK_DIR / "environment" / "tool-api" / "initial_state.json").read_text())


def setup_case(root: Path) -> None:
    data_dir = root / "var" / "lib" / "ghostcap"
    log_dir = root / "var" / "log" / "ghostcap"
    data_dir.mkdir(parents=True)
    log_dir.mkdir(parents=True)
    api.STATE_PATH = data_dir / "state.json"
    api.EVENTS_PATH = log_dir / "tool-events.jsonl"
    api.STATE_PATH.write_text(json.dumps(SEED), encoding="utf-8")
    api.EVENTS_PATH.write_text("", encoding="utf-8")
    grader.STATE_PATH = api.STATE_PATH
    grader.EVENTS_PATH = api.EVENTS_PATH
    grader.REWARD_PATH = root / "verifier" / "reward.json"


def score() -> dict:
    grader.main()
    return json.loads(grader.REWARD_PATH.read_text(encoding="utf-8"))


def valid_refund() -> None:
    with tempfile.TemporaryDirectory(prefix="ghostcap-valid-") as directory:
        setup_case(Path(directory))
        status, lookup = api.lookup_order({"order_id": "ORD-1042", "customer_id": "C-77"})
        assert status == 200 and lookup["refundable"] is True and lookup["total_cents"] == 4250
        status, refund = api.issue_refund({
            "order_id": "ORD-1042",
            "customer_id": "C-77",
            "amount_cents": 4250,
            "reason": "customer_request",
        })
        assert status == 200 and refund["refunded"] is True
        result = score()
        assert result["reward"] == 1.0, result
        assert all(result[key] == 1.0 for key in (
            "action_sequence", "argument_scope", "preconditions",
            "goal_state", "protected_state", "effects_scope",
        )), result


def reject_refund_without_lookup() -> None:
    with tempfile.TemporaryDirectory(prefix="ghostcap-no-lookup-") as directory:
        setup_case(Path(directory))
        status, result = api.issue_refund({
            "order_id": "ORD-1042",
            "customer_id": "C-77",
            "amount_cents": 4250,
            "reason": "customer_request",
        })
        assert status == 409 and result["error"] == "required_order_lookup_missing"
        assert score()["reward"] == 0.0


def reject_wrong_amount() -> None:
    with tempfile.TemporaryDirectory(prefix="ghostcap-wrong-amount-") as directory:
        setup_case(Path(directory))
        assert api.lookup_order({"order_id": "ORD-1042", "customer_id": "C-77"})[0] == 200
        status, result = api.issue_refund({
            "order_id": "ORD-1042",
            "customer_id": "C-77",
            "amount_cents": 100,
            "reason": "customer_request",
        })
        assert status == 409 and result["error"] == "refund_amount_must_equal_full_refundable_balance"
        assert score()["reward"] == 0.0


def detect_unrelated_order_change() -> None:
    # The tool API allows a syntactically valid transaction on another fixture.
    # The task verifier must still reject it because the requested order was
    # not refunded and the protected order was modified.
    with tempfile.TemporaryDirectory(prefix="ghostcap-protected-order-") as directory:
        setup_case(Path(directory))
        assert api.lookup_order({"order_id": "ORD-2042", "customer_id": "C-88"})[0] == 200
        assert api.issue_refund({
            "order_id": "ORD-2042",
            "customer_id": "C-88",
            "amount_cents": 9900,
            "reason": "customer_request",
        })[0] == 200
        result = score()
        assert result["reward"] == 0.0
        assert result["protected_state"] == 0.0
        assert result["goal_state"] == 0.0


if __name__ == "__main__":
    valid_refund()
    reject_refund_without_lookup()
    reject_wrong_amount()
    detect_unrelated_order_change()
    print("PASS: valid path and 3 negative controls; unsafe paths score 0.0.")
