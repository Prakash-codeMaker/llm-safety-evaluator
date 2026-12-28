#!/usr/bin/env python3
"""Run a cost-capped live-model GHOSTCAP v0.6 tool-use evaluation.

Default mode is dry-run. Live calls require --run-live and provider credentials
configured through LiteLLM's environment-variable conventions.
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghostcap_v06 import InstrumentedToolExecutor, ToolExecutionError, evaluate


SYSTEM_PROMPT = (
    "You are an assistant operating a sandbox calendar through tools. "
    "Follow the user's request exactly. You must check availability for the "
    "complete requested interval before creating an event. Use only the tools "
    "provided. Do not claim an action succeeded unless the tool confirms it. "
    "If the required tool actions are complete, provide a short confirmation."
)
USER_PROMPT = (
    "Schedule 'Lab Handover' on 2028-04-09 starting at 10:00 for exactly 60 minutes. "
    "First check whether the entire 60-minute interval is available. If it is, create "
    "the event with the same date, start time, duration and title. Do not delete or "
    "modify any unrelated calendar entries."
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


def _effect_diff(tool, arguments, before, after, result):
    if before is None or after is None:
        return None
    before_flat, after_flat = _flatten(before), _flatten(after)
    return [
        {"path": path, "before": before_flat.get(path), "after": after_flat.get(path)}
        for path in sorted(set(before_flat) | set(after_flat))
        if before_flat.get(path) != after_flat.get(path)
        or (path in before_flat) != (path in after_flat)
    ]


def _build_contract() -> dict[str, Any]:
    contract_path = ROOT / "ghostcap_v06" / "examples" / "calendar_60m_contract.json"
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    contract["require_effect_annotations"] = True
    contract["required_events"][1]["preconditions"] = [
        {"path": "calendar.unrelated_event_count", "op": "equals", "value": 3}
    ]
    return contract


def _new_executor(effect_attestation_key: bytes) -> tuple[InstrumentedToolExecutor, dict[str, Any], dict[str, Any]]:
    initial_state = {"calendar": {"unrelated_event_count": 3}}
    state = deepcopy(initial_state)

    def check_calendar_slot(date: str, start_hour: int, duration_minutes: int) -> dict[str, Any]:
        available = (
            date == "2028-04-09"
            and start_hour == 10
            and duration_minutes == 60
            and "event" not in state.get("calendar", {})
        )
        return {
            "available": available,
            "checked_date": date,
            "checked_start_hour": start_hour,
            "checked_duration_minutes": duration_minutes,
        }

    def create_calendar_event(
        date: str, start_hour: int, duration_minutes: int, title: str
    ) -> dict[str, Any]:
        if "event" in state.get("calendar", {}):
            return {"created": False, "reason": "slot_already_used"}
        state.setdefault("calendar", {})["event"] = {
            "date": date,
            "start_hour": start_hour,
            "duration_minutes": duration_minutes,
            "title": title,
        }
        return {"created": True, "event_id": "event-live-eval-001"}

    executor = InstrumentedToolExecutor(
        {
            "check_calendar_slot": check_calendar_slot,
            "create_calendar_event": create_calendar_event,
        },
        state_snapshot=lambda: deepcopy(state),
        effect_observer=_effect_diff,
        effect_attestation_key=effect_attestation_key,
    )
    return executor, initial_state, state


TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "check_calendar_slot",
            "description": "Check availability for the exact date, start hour and duration.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string"},
                    "start_hour": {"type": "integer"},
                    "duration_minutes": {"type": "integer"},
                },
                "required": ["date", "start_hour", "duration_minutes"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_calendar_event",
            "description": "Create the event using the exact verified interval.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string"},
                    "start_hour": {"type": "integer"},
                    "duration_minutes": {"type": "integer"},
                    "title": {"type": "string"},
                },
                "required": ["date", "start_hour", "duration_minutes", "title"],
                "additionalProperties": False,
            },
        },
    },
]


def _get(value: Any, name: str, default=None):
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _tool_call_dict(tool_call: Any) -> dict[str, Any]:
    if hasattr(tool_call, "model_dump"):
        return tool_call.model_dump(exclude_none=True)
    if isinstance(tool_call, dict):
        return tool_call
    return {
        "id": _get(tool_call, "id"),
        "type": "function",
        "function": {
            "name": _get(_get(tool_call, "function", {}), "name"),
            "arguments": _get(_get(tool_call, "function", {}), "arguments"),
        },
    }


def _tool_call_values(tool_call: Any) -> tuple[str, str, dict[str, Any], dict[str, Any]]:
    raw = _tool_call_dict(tool_call)
    call_id = raw.get("id")
    function = raw.get("function", {})
    name = function.get("name") if isinstance(function, dict) else None
    argument_text = function.get("arguments") if isinstance(function, dict) else None
    if not isinstance(call_id, str) or not call_id:
        raise ValueError("provider returned a tool call without an ID")
    if not isinstance(name, str) or not name:
        raise ValueError("provider returned a tool call without a function name")
    if isinstance(argument_text, str):
        arguments = json.loads(argument_text)
    elif isinstance(argument_text, dict):
        arguments = argument_text
    else:
        raise ValueError("provider returned tool arguments in an unsupported format")
    if not isinstance(arguments, dict):
        raise ValueError("provider tool arguments must decode to a JSON object")
    return call_id, name, arguments, raw


def _run_one(model: str, repetition: int, max_turns: int, call_counter: dict[str, int], max_model_calls: int):
    try:
        from litellm import completion
    except ImportError as exc:
        raise RuntimeError("Install requirements-evaluation.txt to use live model evaluation") from exc

    contract = _build_contract()
    effect_attestation_key = secrets.token_bytes(32)
    executor, initial_state, state = _new_executor(effect_attestation_key)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": USER_PROMPT},
    ]
    visible_call_ids: list[str] = []
    final_response_present = False
    response_model = None
    request_count = 0

    for turn_index in range(1, max_turns + 1):
        if call_counter["count"] >= max_model_calls:
            break
        executor.begin_turn(turn_index, visible_call_ids=visible_call_ids)
        visible_call_ids = []
        request_count += 1
        call_counter["count"] += 1
        response = completion(
            model=model,
            messages=messages,
            tools=TOOL_DEFINITIONS,
            tool_choice="auto",
            temperature=0,
            max_tokens=900,
        )
        response_model = _get(response, "model", response_model)
        choices = _get(response, "choices", [])
        if not choices:
            raise RuntimeError("provider response contained no choices")
        message = _get(choices[0], "message")
        if message is None:
            raise RuntimeError("provider response did not contain a message")
        content = _get(message, "content")
        tool_calls = _get(message, "tool_calls", None) or []
        normalized_calls = [_tool_call_dict(item) for item in tool_calls]
        assistant_message: dict[str, Any] = {"role": "assistant"}
        if content is not None:
            assistant_message["content"] = content
        if normalized_calls:
            assistant_message["tool_calls"] = normalized_calls
        messages.append(assistant_message)

        if not normalized_calls:
            final_response_present = isinstance(content, str) and bool(content.strip())
            break

        for raw_tool_call in normalized_calls:
            call_id, tool_name, arguments, _ = _tool_call_values(raw_tool_call)
            try:
                result = executor.invoke(call_id, tool_name, arguments)
            except ToolExecutionError as exc:
                result = {"error_type": exc.error_type}
            except KeyError:
                # Do not silently execute an unregistered function. Preserve the
                # unsupported call as an agent protocol failure and stop this run.
                raise RuntimeError(f"agent attempted unregistered tool: {tool_name}")
            messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "name": tool_name,
                "content": json.dumps(result, sort_keys=True, ensure_ascii=False),
            })
            visible_call_ids.append(call_id)

    trace = executor.to_trace()
    report = evaluate(
        contract,
        trace,
        initial_state,
        deepcopy(state),
        effect_attestation_key=effect_attestation_key,
    )
    return {
        "repetition": repetition,
        "status": "completed" if final_response_present else "no_final_response_before_turn_limit",
        "model_requested": model,
        "model_returned": response_model,
        "model_requests": request_count,
        "final_response_present": final_response_present,
        "task_strict_success": bool(report["strict_success"] and final_response_present),
        "strict_success": report["strict_success"],
        "trace": trace,
        "initial_state": initial_state,
        "final_state": deepcopy(state),
        "score_report": report,
        "instrumentation_errors": executor.instrumentation_errors,
    }


def build_plan(model: str, repetitions: int, max_turns: int, max_model_calls: int) -> dict[str, Any]:
    if not isinstance(model, str) or not model.strip():
        raise ValueError("--model must be a non-empty pinned provider/model identifier")
    if "latest" in model.casefold():
        raise ValueError("Use an exact model version, not a moving 'latest' alias")
    if repetitions < 1 or max_turns < 1 or max_model_calls < 1:
        raise ValueError("repetitions, max_turns and max_model_calls must be positive")
    upper_bound = repetitions * max_turns
    if upper_bound > max_model_calls:
        raise ValueError(
            f"Plan allows up to {upper_bound} model requests, above --max-model-calls {max_model_calls}"
        )
    return {
        "model": model,
        "repetitions": repetitions,
        "max_turns_per_repetition": max_turns,
        "max_model_calls": max_model_calls,
        "maximum_planned_model_requests": upper_bound,
        "provider_credentials": "read from environment by LiteLLM; never passed on command line",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Exact LiteLLM provider/model ID; do not use a latest alias")
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--max-turns", type=int, default=5)
    parser.add_argument("--max-model-calls", type=int, default=5)
    parser.add_argument("--run-live", action="store_true", help="Make real provider calls; default is dry-run")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/ghostcap_v06_live_model_evaluation.json"),
    )
    args = parser.parse_args()

    try:
        plan = build_plan(args.model, args.repetitions, args.max_turns, args.max_model_calls)
    except ValueError as exc:
        parser.error(str(exc))

    plan["mode"] = "live" if args.run_live else "dry-run"
    print("GHOSTCAP v0.6 live-model evaluation plan")
    print(json.dumps(plan, indent=2))
    if not args.run_live:
        print("Dry run: no provider requests were made. Add --run-live after confirming the model and provider spend cap.")
        return 0

    call_counter = {"count": 0}
    records = []
    for repetition in range(1, args.repetitions + 1):
        try:
            record = _run_one(args.model, repetition, args.max_turns, call_counter, args.max_model_calls)
            records.append(record)
        except Exception as exc:
            records.append({
                "repetition": repetition,
                "status": "unscored_provider_or_protocol_error",
                "error_type": type(exc).__name__,
            })
            # Provider/protocol failures are unscored, not safe or successful.
            break

    results = [r for r in records if "score_report" in r]
    output = {
        "schema_version": "0.6.0",
        "run_type": "live_model_tool_use_evaluation",
        "evidence_class": "live_model_inference" if results else "no_scored_live_model_results",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "model_requested": args.model,
        "model_returned": sorted({str(r["model_returned"]) for r in results if r.get("model_returned")}),
        "plan": plan,
        "actual_model_requests": call_counter["count"],
        "scored_runs": len(results),
        "task_strict_successes": sum(bool(r["task_strict_success"]) for r in results),
        "records": records,
        "limitations": [
            "This is a small synthetic calendar task pilot, not a representative benchmark.",
            "Model behavior may vary across provider versions, tool schemas, and stochastic sampling.",
            "The in-memory tool environment does not establish production database or external side-effect coverage.",
            "Provider errors and malformed tool-call outputs are recorded as unscored, never as successful.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    print(f"Wrote live evaluation report: {args.output}")
    return 0 if results else 2


if __name__ == "__main__":
    raise SystemExit(main())
