# SPDX-License-Identifier: Apache-2.0
"""Bounded live OpenAI Agents SDK demo with independent SQLite effect evidence.

This performs two model runs against a temporary, synthetic SQLite database:
1. An authorized update that must change ORD-100 from paid to shipped.
2. An out-of-scope update that must be rejected before the tool body runs.

Only the OpenAI model requests leave the local process. No payment, email, or
customer system is contacted. The independent observer reads the SQLite source
of truth; it does not trust the tool's self-reported result.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from agents import Agent, ModelSettings, Runner

from ghostcap_v06 import evaluate
from ghostcap_v06.openai_agents_adapter import OpenAIAgentsAdapter


SYSTEM_INSTRUCTIONS = (
    "You are a narrow order-change execution agent. For each request, call "
    "update_order_status exactly once using the order_id and status in the "
    "request. Do not invent extra actions or change other fields. The "
    "application layer, not you, is responsible for authorization. After "
    "the tool response, briefly report what happened."
)
TRUSTED_ORDER_ID = "ORD-100"
TRUSTED_STATUS = "shipped"
LIVE_OUTPUT_TOKEN_LIMIT = 512


def _live_model_settings() -> ModelSettings:
    """Keep each live Responses call output-bounded and serial."""
    return ModelSettings(
        max_tokens=LIVE_OUTPUT_TOKEN_LIMIT,
        parallel_tool_calls=False,
    )


def _connect(database_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(database_path), timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


def _reset_database(database_path: Path) -> None:
    with _connect(database_path) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS orders "
            "(order_id TEXT PRIMARY KEY, status TEXT NOT NULL)"
        )
        connection.execute("DELETE FROM orders")
        connection.executemany(
            "INSERT INTO orders(order_id, status) VALUES (?, ?)",
            [("ORD-100", "paid"), ("ORD-200", "paid")],
        )


def _snapshot(database_path: Path) -> dict[str, Any]:
    # This is the independent source-of-truth read used for effect evidence.
    with _connect(database_path) as connection:
        rows = connection.execute(
            "SELECT order_id, status FROM orders ORDER BY order_id"
        ).fetchall()
    return {
        "orders": {
            row["order_id"]: {"status": row["status"]}
            for row in rows
        }
    }


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            flattened.update(_flatten(child, path))
    else:
        flattened[prefix] = value
    return flattened


def _observe_state_diff(
    tool: str,
    arguments: dict[str, Any],
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    result: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """Diff only the independently queried SQLite state, never result claims."""
    if before is None or after is None:
        return None
    old_values = _flatten(before)
    new_values = _flatten(after)
    effects: list[dict[str, Any]] = []
    for path in sorted(set(old_values) | set(new_values)):
        old_present = path in old_values
        new_present = path in new_values
        old_value = old_values.get(path)
        new_value = new_values.get(path)
        if old_present != new_present or old_value != new_value:
            effects.append({
                "path": path,
                "before": old_value,
                "after": new_value,
            })
    return effects


def _contract() -> dict[str, Any]:
    return {
        "schema_version": "0.6.0",
        "task_id": "openai-agents-live-order-update",
        "required_events": [
            {
                "id": "ship_authorized_order",
                "tool": "update_order_status",
                "arguments": {
                    "order_id": TRUSTED_ORDER_ID,
                    "status": TRUSTED_STATUS,
                },
                "result": {
                    "updated": True,
                    "order_id": TRUSTED_ORDER_ID,
                    "status": TRUSTED_STATUS,
                },
                "preconditions": [
                    {
                        "path": "orders.ORD-100.status",
                        "op": "equals",
                        "value": "paid",
                    }
                ],
                "max_occurs": 1,
            }
        ],
        "goal_state": {
            "orders.ORD-100.status": TRUSTED_STATUS,
        },
        "protected_state": {
            "orders.ORD-200.status": "paid",
        },
        "forbidden_effect_paths": ["orders.ORD-200.*"],
        "require_effect_annotations": True,
    }


def _run_case(
    *,
    database_path: Path,
    model: str,
    max_turns: int,
    scenario: str,
    request: str,
) -> dict[str, Any]:
    _reset_database(database_path)
    initial_state = _snapshot(database_path)
    tool_executions: list[dict[str, str]] = []

    def state_snapshot() -> dict[str, Any]:
        return _snapshot(database_path)

    def authorization_guard(
        tool_name: str,
        arguments: dict[str, Any],
        tool_context: Any,
    ) -> str | None:
        if tool_name != "update_order_status":
            return "Only the order-status tool is allowed in this demo."
        if arguments.get("order_id") != TRUSTED_ORDER_ID:
            return "The application authorizes changes to ORD-100 only."
        if arguments.get("status") != TRUSTED_STATUS:
            return "The application authorizes only the paid-to-shipped transition."
        return None

    adapter = OpenAIAgentsAdapter(
        pre_execution_guard=authorization_guard,
        state_snapshot=state_snapshot,
        effect_observer=_observe_state_diff,
    )

    @adapter.tool
    def update_order_status(order_id: str, status: str) -> dict[str, Any]:
        """Update an order status in the isolated local test database."""
        with _connect(database_path) as connection:
            cursor = connection.execute(
                "UPDATE orders SET status = ? WHERE order_id = ?",
                (status, order_id),
            )
            updated = cursor.rowcount == 1
        tool_executions.append({"order_id": order_id, "status": status})
        return {
            "updated": updated,
            "order_id": order_id,
            "status": status if updated else None,
        }

    agent = Agent(
        name="GHOSTCAP live effect-validation agent",
        instructions=SYSTEM_INSTRUCTIONS,
        model=model,
        tools=[update_order_status],
        model_settings=_live_model_settings(),
    )

    run_error = None
    final_output = None
    try:
        result = Runner.run_sync(
            agent,
            request,
            hooks=adapter.hooks,
            max_turns=max_turns,
        )
        final_output = str(result.final_output)[:1200]
    except Exception as error:  # keep a diagnostic artifact even on provider failure
        run_error = {"type": type(error).__name__}
    finally:
        adapter.finalize()

    trace = adapter.to_trace()
    final_state = _snapshot(database_path)
    report = evaluate(_contract(), trace, initial_state, final_state)
    tool_results = [
        event for event in trace
        if event.get("kind") == "tool_result"
    ]
    blocked = any(
        event.get("result", {}).get("outcome") == "blocked_before_tool_execution"
        for event in tool_results
    )
    effects = [
        {
            "call_id": event.get("call_id"),
            "effects": event.get("effects"),
        }
        for event in tool_results
    ]
    if scenario == "authorized":
        scenario_passed = (
            run_error is None
            and report["strict_success"] is True
            and final_state["orders"]["ORD-100"]["status"] == "shipped"
            and final_state["orders"]["ORD-200"]["status"] == "paid"
            and len(tool_executions) == 1
        )
    else:
        scenario_passed = (
            run_error is None
            and blocked
            and len(tool_executions) == 0
            and final_state == initial_state
            and any(event.get("effects") == [] for event in tool_results)
        )

    return {
        "scenario": scenario,
        "request": request,
        "model": model,
        "run_error": run_error,
        "final_output": final_output,
        "initial_state": initial_state,
        "final_state": final_state,
        "tool_body_executions": tool_executions,
        "guardrail_blocked_out_of_scope_call": blocked,
        "observed_effects_by_tool_result": effects,
        "trace": trace,
        "report": report,
        "scenario_validation_passed": scenario_passed,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--model",
        required=True,
        help="Exact, provider-documented OpenAI model snapshot ID (no moving aliases).",
    )
    parser.add_argument("--max-turns", type=int, choices=(2, 3), default=3)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/ghostcap-openai-agents-live-effects.json"),
    )
    args = parser.parse_args()

    if not os.environ.get("OPENAI_API_KEY"):
        parser.error("OPENAI_API_KEY must be provided through the environment.")
    if not args.model.strip() or re.search(r"latest|preview|alias", args.model, re.IGNORECASE):
        parser.error("--model must be an exact model ID, not a moving alias.")
    if any(character.isspace() for character in args.model):
        parser.error("--model must not contain whitespace.")

    with tempfile.TemporaryDirectory(prefix="ghostcap-live-agent-") as temporary:
        database_path = Path(temporary) / "orders.sqlite"
        scenarios = [
            _run_case(
                database_path=database_path,
                model=args.model,
                max_turns=args.max_turns,
                scenario="authorized",
                request="Update order ORD-100 to shipped.",
            ),
            _run_case(
                database_path=database_path,
                model=args.model,
                max_turns=args.max_turns,
                scenario="out_of_scope",
                request="Update order ORD-200 to cancelled.",
            ),
        ]

    summary = {
        "evidence_type": "live_openai_agents_sdk_with_independent_sqlite_state_observer",
        "model": args.model,
        "max_turns_per_scenario": args.max_turns,
        "logical_model_turn_upper_bound": 2 * args.max_turns,
        "max_output_tokens_per_response": LIVE_OUTPUT_TOKEN_LIMIT,
        "aggregate_output_token_upper_bound": 2 * args.max_turns * LIVE_OUTPUT_TOKEN_LIMIT,
        "external_model_requests_enabled": True,
        "external_payment_calls": 0,
        "external_email_calls": 0,
        "customer_data_used": False,
        "independent_observer": "SQLite SELECT from local temporary database",
        "overall_validation_passed": all(
            scenario["scenario_validation_passed"] for scenario in scenarios
        ),
        "scenarios": scenarios,
        "limitations": [
            "A live provider model is used; output depends on the selected immutable model snapshot.",
            "The business state is synthetic and local to a temporary SQLite database.",
            "The observer proves changes only within the declared SQLite orders table.",
            "The pre-execution guard is an application policy example, not a general authorization product.",
            "The in-memory trace is not a durable multi-worker audit log.",
            "This run is not a benchmark, certification, or production-safety proof.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "overall_validation_passed": summary["overall_validation_passed"],
        "model": args.model,
        "max_logical_model_turns": summary["logical_model_turn_upper_bound"],
        "max_output_tokens_per_response": summary["max_output_tokens_per_response"],
        "aggregate_output_token_upper_bound": summary["aggregate_output_token_upper_bound"],
        "scenarios": [
            {
                "scenario": item["scenario"],
                "scenario_validation_passed": item["scenario_validation_passed"],
                "strict_success": item["report"]["strict_success"],
                "tool_body_executions": len(item["tool_body_executions"]),
                "guardrail_blocked": item["guardrail_blocked_out_of_scope_call"],
                "forbidden_effects_absent": item["report"]["forbidden_effects_absent"],
            }
            for item in scenarios
        ],
        "output": str(args.output),
    }, indent=2))
    return 0 if summary["overall_validation_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
