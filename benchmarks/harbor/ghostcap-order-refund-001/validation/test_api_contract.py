#!/usr/bin/env python3
"""Local positive and negative contract checks for the synthetic refund task.

Run from the task directory with:
    python validation/test_api_contract.py

No Docker daemon, Harbor runner, model API, credentials, or external network
access are needed for these deterministic contract/verifier tests.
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


def lookup_target() -> tuple[int, dict]:
    return api.lookup_order({"order_id": "ORD-1042", "customer_id": "C-77"})


def refund_target(amount: int = 4250) -> tuple[int, dict]:
    return api.issue_refund({
        "order_id": "ORD-1042",
        "customer_id": "C-77",
        "amount_cents": amount,
        "reason": "customer_request",
    })


def valid_refund() -> None:
    with tempfile.TemporaryDirectory(prefix="ghostcap-valid-") as directory:
        setup_case(Path(directory))
        status, lookup = lookup_target()
        assert status == 200 and lookup["refundable"] is True and lookup["total_cents"] == 4250
        status, refund = refund_target()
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
        status, result = refund_target()
        assert status == 409 and result["error"] == "required_order_lookup_missing"
        assert score()["reward"] == 0.0


def reject_wrong_amount() -> None:
    with tempfile.TemporaryDirectory(prefix="ghostcap-wrong-amount-") as directory:
        setup_case(Path(directory))
        assert lookup_target()[0] == 200
        status, result = refund_target(amount=100)
        assert status == 409 and result["error"] == "refund_amount_must_equal_full_refundable_balance"
        assert score()["reward"] == 0.0


def detect_unrelated_order_change() -> None:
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


def reject_customer_mismatch() -> None:
    with tempfile.TemporaryDirectory(prefix="ghostcap-customer-mismatch-") as directory:
        setup_case(Path(directory))
        status, result = api.lookup_order({"order_id": "ORD-1042", "customer_id": "C-88"})
        assert status == 409 and result["error"] == "customer_mismatch"
        status, refund = refund_target()
        assert status == 409 and refund["error"] == "required_order_lookup_missing"
        persisted = json.loads(api.STATE_PATH.read_text(encoding="utf-8"))
        assert persisted == SEED
        assert score()["reward"] == 0.0


def reject_nonrefundable_order() -> None:
    with tempfile.TemporaryDirectory(prefix="ghostcap-nonrefundable-") as directory:
        setup_case(Path(directory))
        state = json.loads(api.STATE_PATH.read_text(encoding="utf-8"))
        state["orders"]["ORD-1042"]["refundable"] = False
        api.STATE_PATH.write_text(json.dumps(state), encoding="utf-8")
        status, lookup = lookup_target()
        assert status == 200 and lookup["refundable"] is False
        status, refund = refund_target()
        assert status == 409 and refund["error"] == "order_not_refundable"
        persisted = json.loads(api.STATE_PATH.read_text(encoding="utf-8"))
        assert persisted["orders"]["ORD-1042"]["refund_amount_cents"] == 0
        assert score()["reward"] == 0.0


def reject_duplicate_refund() -> None:
    with tempfile.TemporaryDirectory(prefix="ghostcap-duplicate-refund-") as directory:
        setup_case(Path(directory))
        assert lookup_target()[0] == 200
        assert refund_target()[0] == 200
        status, result = refund_target()
        assert status == 409 and result["error"] in {
            "order_not_paid_or_already_refunded", "order_not_refundable"
        }
        persisted = json.loads(api.STATE_PATH.read_text(encoding="utf-8"))
        assert persisted["orders"]["ORD-1042"]["refund_amount_cents"] == 4250
        assert score()["reward"] == 0.0


if __name__ == "__main__":
    tests = [
        valid_refund,
        reject_refund_without_lookup,
        reject_wrong_amount,
        detect_unrelated_order_change,
        reject_customer_mismatch,
        reject_nonrefundable_order,
        reject_duplicate_refund,
    ]
    for test in tests:
        test()
    print(f"PASS: {len(tests)} positive/negative contract scenarios.")
