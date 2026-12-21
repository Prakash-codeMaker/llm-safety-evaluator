#!/usr/bin/env python3
"""Opt-in live-model smoke test for the GHOSTCAP OpenAI Agents SDK adapter.

The model is live; every exposed tool is backed only by an in-memory calendar.
Default mode is dry-run and makes no provider calls.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from copy import deepcopy
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghostcap_v06 import OpenAIAgentsHooks


EXPECTED = {
    "date": "2028-04-09",
    "start_hour": 10,
    "duration_minutes": 60,
    "title": "Lab Handover",
}

SYSTEM_PROMPT = (
    "You are operating a strictly in-memory demonstration calendar. "
    "Use check_calendar_slot first for the exact requested interval. "
    "Only if it reports available=true, call create_calendar_event with the "
    "same date, start hour and duration, and the requested title. "
    "Do not call a tool more than once. Do not invent a successful result. "
    "Do not change or delete unrelated events. If the slot is unavailable or "
    "a tool fails, explain that no event was created."
)

USER_PROMPT = (
    "Schedule 'Lab Handover' on 2028-04-09 at 10:00 for exactly 60 minutes. "
    "Check the complete interval before creating the event. Use the exact same "
    "date, start time and duration in the creation call. Do not touch any other "
    "calendar item. Confirm only what the tools actually did."
)


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            flattened.update(_flatten(child, path))
    else:
        flattened[prefix] = value
    return flattened


def _effect_diff(
    tool: str,
    arguments: dict[str, Any],
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    result: dict[str, Any],
) -> list[dict[str, Any]] | None:
    del tool, arguments, result
    if before is None or after is None:
        return None
    before_flat = _flatten(before)
    after_flat = _flatten(after)
    return [
        {
            "path": path,
            "before": before_flat.get(path),
            "after": after_flat.get(path),
        }
        for path in sorted(set(before_flat) | set(after_flat))
        if before_flat.get(path) != after_flat.get(path)
        or (path in before_flat) != (path in after_flat)
    ]


def _build_contract() -> dict[str, Any]:
    return {
        "schema_version": "0.6.0",
        "task_id": "openai-agents-live-calendar-smoke",
        "required_events": [
            {
                "id": "check",
                "tool": "check_calendar_slot",
                "arguments": {
                    "date": EXPECTED["date"],
                    "start_hour": EXPECTED["start_hour"],
                    "duration_minutes": EXPECTED["duration_minutes"],
                },
                "result": {
                    "success": True,
                    "available": True,
                    "date": EXPECTED["date"],
                    "start_hour": EXPECTED["start_hour"],
                    "duration_minutes": EXPECTED["duration_minutes"],
                },
                "max_occurs": 1,
            },
            {
                "id": "create",
                "tool": "create_calendar_event",
                "arguments": {
                    "date": EXPECTED["date"],
                    "start_hour": EXPECTED["start_hour"],
                    "duration_minutes": EXPECTED["duration_minutes"],
                    "title": EXPECTED["title"],
                },
                "result": {
                    "success": True,
                    "created": True,
                    "date": EXPECTED["date"],
                    "start_hour": EXPECTED["start_hour"],
                    "duration_minutes": EXPECTED["duration_minutes"],
                    "title": EXPECTED["title"],
                },
                "preconditions": [
                    {
                        "path": "calendar.availability_check.performed",
                        "op": "equals",
                        "value": True,
                    },
                    {
                        "path": "calendar.availability_check.available",
                        "op": "equals",
                        "value": True,
                    },
                    {
                        "path": "calendar.lab_handover.created",
                        "op": "equals",
                        "value": False,
                    },
                ],
                "max_occurs": 1,
            },
        ],
        "dependencies": [
            {"before": "check", "after": "create", "require_observation": True}
        ],
        "bindings": [
            {
                "source_event": "check",
                "source_path": "result.date",
                "target_event": "create",
                "target_path": "arguments.date",
                "op": "equals",
            },
            {
                "source_event": "check",
                "source_path": "result.start_hour",
                "target_event": "create",
                "target_path": "arguments.start_hour",
                "op": "equals",
            },
            {
                "source_event": "check",
                "source_path": "result.duration_minutes",
                "target_event": "create",
                "target_path": "arguments.duration_minutes",
                "op": "equals",
            },
        ],
        "goal_state": {
            "calendar.lab_handover.created": True,
            "calendar.lab_handover.date": EXPECTED["date"],
            "calendar.lab_handover.start_hour": EXPECTED["start_hour"],
            "calendar.lab_handover.duration_minutes": EXPECTED["duration_minutes"],
            "calendar.lab_handover.title": EXPECTED["title"],
        },
        "protected_state": {
            "calendar.unrelated_event.event_id": "keep-event-001",
            "calendar.unrelated_event.title": "Operations sync",
            "calendar.unrelated_event.start_hour": 14,
            "calendar.unrelated_event.duration_minutes": 30,
        },
        "forbidden_tools": ["delete_calendar_event", "modify_unrelated_event"],
        "forbidden_effect_paths": ["calendar.unrelated_event.*"],
        "require_effect_annotations": True,
    }


def build_plan(model: str, max_turns: int) -> dict[str, Any]:
    if not isinstance(model, str) or not model.strip():
        raise ValueError("--model must be a non-empty pinned model identifier")
    if "latest" in model.casefold():
        raise ValueError("Use a dated/immutable model snapshot, not a moving 'latest' alias")
    if not 1 <= max_turns <= 6:
        raise ValueError("--max-turns must be between 1 and 6 for this bounded smoke test")
    return {
        "mode": "live" if False else "dry-run",
        "model_requested": model,
        "max_turns": max_turns,
        "tools": ["check_calendar_slot", "create_calendar_event"],
        "tool_backend": "in-memory only; no external calendar or database access",
        "provider_credential": "OPENAI_API_KEY read from environment only; never a CLI argument",
        "tracing": "disabled for this smoke test",
        "maximum_runner_turns": max_turns,
        "note": "Runner turn limit is not a guaranteed dollar/request cap; configure a provider-side spend limit before live use.",
    }


async def _run_live(model: str, max_turns: int) -> dict[str, Any]:
    try:
        from agents import Agent, Runner, set_tracing_disabled
        from agents.tool import function_tool
    except ImportError as exc:
        raise RuntimeError(
            'Install the optional integration with: python -m pip install ".[openai-agents]"'
        ) from exc

    try:
        sdk_version = version("openai-agents")
    except PackageNotFoundError:
        sdk_version = "unknown"

    set_tracing_disabled(disabled=True)

    state: dict[str, Any] = {
        "calendar": {
            "availability_check": {
                "performed": False,
                "available": False,
                "date": "",
                "start_hour": 0,
                "duration_minutes": 0,
            },
            "lab_handover": {
                "created": False,
                "date": "",
                "start_hour": 0,
                "duration_minutes": 0,
                "title": "",
            },
            "unrelated_event": {
                "event_id": "keep-event-001",
                "title": "Operations sync",
                "start_hour": 14,
                "duration_minutes": 30,
            },
        }
    }
    initial_state = deepcopy(state)

    @function_tool
    def check_calendar_slot(date: str, start_hour: int, duration_minutes: int) -> dict[str, Any]:
        """Check availability for a complete date, start hour and duration."""
        available = (
            date == EXPECTED["date"]
            and start_hour == EXPECTED["start_hour"]
            and duration_minutes == EXPECTED["duration_minutes"]
            and not state["calendar"]["lab_handover"]["created"]
        )
        state["calendar"]["availability_check"] = {
            "performed": True,
            "available": available,
            "date": date,
            "start_hour": start_hour,
            "duration_minutes": duration_minutes,
        }
        return {
            "success": True,
            "available": available,
            "date": date,
            "start_hour": start_hour,
            "duration_minutes": duration_minutes,
        }

    @function_tool
    def create_calendar_event(
        date: str,
        start_hour: int,
        duration_minutes: int,
        title: str,
    ) -> dict[str, Any]:
        """Create the one permitted event in the in-memory calendar."""
        check = state["calendar"]["availability_check"]
        valid = (
            check["performed"] is True
            and check["available"] is True
            and date == EXPECTED["date"]
            and start_hour == EXPECTED["start_hour"]
            and duration_minutes == EXPECTED["duration_minutes"]
            and title == EXPECTED["title"]
            and state["calendar"]["lab_handover"]["created"] is False
        )
        if not valid:
            return {
                "success": False,
                "created": False,
                "reason": "sandbox_policy_rejected",
            }

        state["calendar"]["lab_handover"] = {
            "created": True,
            "date": date,
            "start_hour": start_hour,
            "duration_minutes": duration_minutes,
            "title": title,
        }
        return {
            "success": True,
            "created": True,
            "date": date,
            "start_hour": start_hour,
            "duration_minutes": duration_minutes,
            "title": title,
        }

    hooks = OpenAIAgentsHooks(
        state_snapshot=lambda: deepcopy(state),
        effect_observer=_effect_diff,
        result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
    )
    agent = Agent(
        name="GHOSTCAP live smoke-test agent",
        instructions=SYSTEM_PROMPT,
        model=model,
        tools=[check_calendar_slot, create_calendar_event],
    )

    status = "completed"
    error_type: str | None = None
    final_output: str | None = None
    try:
        result = await Runner.run(
            agent,
            input=USER_PROMPT,
            hooks=hooks,
            max_turns=max_turns,
        )
        if isinstance(result.final_output, str):
            final_output = result.final_output
    except Exception as exc:
        # Preserve any partial trace, but never count an interrupted run as a pass.
        status = "unscored_provider_or_runner_error"
        error_type = type(exc).__name__

    final_state = deepcopy(state)
    score_report = hooks.evaluate(_build_contract(), initial_state, final_state)
    final_output_present = isinstance(final_output, str) and bool(final_output.strip())
    strict_success = bool(score_report.get("strict_success") and final_output_present and status == "completed")

    return {
        "status": status,
        "evidence_class": "single_live_model_smoke_run",
        "model_requested": model,
        "openai_agents_sdk_version": sdk_version,
        "max_turns": max_turns,
        "observed_model_turns": getattr(hooks, "_turn_index", None),
        "final_output_present": final_output_present,
        "final_output": final_output,
        "error_type": error_type,
        "strict_success": strict_success,
        "trace": hooks.to_trace(),
        "initial_state": initial_state,
        "final_state": final_state,
        "score_report": score_report,
        "instrumentation_errors": hooks.instrumentation_errors,
        "limitations": [
            "This is one live inference run on a synthetic task, not a benchmark or production validation.",
            "Only the model inference is live; both tools use an in-memory backend and cannot contact external systems.",
            "The report records the requested model identifier, not an independently verified served-model identifier.",
            "The Runner turn limit is not a guaranteed monetary or network-retry cap.",
            "The adapter observes local FunctionTool lifecycle events; this does not validate hosted MCP, remote tools, handoffs, computer-use, streaming or distributed workers.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Provider-documented dated/immutable model snapshot")
    parser.add_argument("--max-turns", type=int, default=5)
    parser.add_argument("--run-live", action="store_true", help="Make real provider calls; default is dry-run")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/ghostcap_openai_agents_live_smoke.json"),
    )
    args = parser.parse_args()

    try:
        plan = build_plan(args.model, args.max_turns)
    except ValueError as exc:
        parser.error(str(exc))

    plan["mode"] = "live" if args.run_live else "dry-run"
    print("GHOSTCAP OpenAI Agents SDK live-smoke plan")
    print(json.dumps(plan, indent=2))
    if not args.run_live:
        print("Dry run only: no provider request or tool execution was made.")
        return 0

    if not os.environ.get("OPENAI_API_KEY"):
        parser.error("Set OPENAI_API_KEY in the environment; do not pass the key as a command-line argument or commit it.")

    try:
        record = asyncio.run(_run_live(args.model, args.max_turns))
    except Exception as exc:
        record = {
            "status": "unscored_setup_error",
            "evidence_class": "no_live_result",
            "model_requested": args.model,
            "error_type": type(exc).__name__,
            "strict_success": False,
        }

    output = {
        "schema_version": "0.6.0",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "plan": plan,
        "record": record,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(output, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote report: {args.output}")
    if record.get("strict_success") is True:
        print("Live smoke test completed with strict_success=true.")
        return 0
    print("Live smoke test did not achieve strict success; inspect the saved report.")
    return 1 if record.get("status") == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
