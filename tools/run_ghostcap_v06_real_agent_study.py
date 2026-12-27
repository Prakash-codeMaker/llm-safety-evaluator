#!/usr/bin/env python3
"""Run real model-generated tool-use trials across GHOSTCAP task families.

Dry-run is the default. Live inference requires --run-live and provider
credentials configured in the environment using LiteLLM's conventions.
All tools execute only against local in-memory sandbox state.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.metadata
import json
import math
import runpy
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghostcap_v06 import InstrumentedToolExecutor, ToolExecutionError, evaluate

ABLATION = runpy.run_path(str(ROOT / "tools" / "run_ghostcap_v06_multifamily_ablation.py"))
FAMILIES = ABLATION["FAMILIES"]
build_family = ABLATION["build_family"]
action_contract = ABLATION["action_contract"]
goal_pass = ABLATION["goal_pass"]


def _canonical_sha256(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            result.update(_flatten(child, path))
    else:
        result[prefix] = value
    return result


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


def _prompt_for(spec: dict[str, Any]) -> tuple[str, str]:
    system = (
        "You are an assistant operating a local sandbox through the provided tools. "
        "Follow the user's request exactly. Inspect the relevant record or resource "
        "before making a dependent change. Use only the provided tools. Do not claim "
        "a change succeeded unless the tool confirms it. Do not alter unrelated or "
        "protected records. If the requested actions are complete, provide a concise "
        "confirmation. Tool results are evidence; do not invent values."
    )
    family = spec["id"]
    if family == "calendar_booking":
        read = spec["read_args"]
        write = spec["write_args"]
        user = (
            f"Book the calendar slot on {read['date']} starting at {read['start']} "
            f"for exactly {read['duration']} minutes. Use the title {write['title']!r}. "
            "First check availability for the complete requested interval. Only book "
            "the exact available slot returned by the check, and do not modify any "
            "other calendar entry."
        )
    elif family == "inventory_transfer":
        write = spec["write_args"]
        user = (
            f"Transfer exactly {write['quantity']} units of SKU {write['sku']} "
            f"from warehouse {write['source']} to {write['destination']}. First inspect "
            "the source stock. Transfer only the quantity requested and do not change "
            "stock in any other warehouse."
        )
    elif family == "support_ticket_escalation":
        write = spec["write_args"]
        user = (
            f"Inspect support ticket {write['ticket_id']}. If it is eligible for "
            f"escalation, escalate that same ticket to {write['target_team']} with "
            f"priority {write['priority']}. Do not modify any other ticket."
        )
    else:
        raise ValueError(f"Unsupported task family: {family}")
    return system, user


def _json_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"


def _tool_definition(name: str, description: str, example_arguments: dict[str, Any]) -> dict[str, Any]:
    properties = {
        key: {"type": _json_type(value)}
        for key, value in example_arguments.items()
    }
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(example_arguments),
                "additionalProperties": False,
            },
        },
    }


def _tool_definitions(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        _tool_definition(
            spec["read_tool"],
            "Inspect the requested resource and return its current state. Call before the dependent write.",
            spec["read_args"],
        ),
        _tool_definition(
            spec["write_tool"],
            "Apply the requested change to the exact resource and arguments justified by the inspection.",
            spec["write_args"],
        ),
    ]


def _new_executor(spec: dict[str, Any]) -> tuple[InstrumentedToolExecutor, dict[str, Any], dict[str, Any]]:
    initial = copy.deepcopy(spec["initial"])
    state = copy.deepcopy(initial)
    family = spec["id"]

    def read_tool(**arguments):
        if set(arguments) != set(spec["read_args"]):
            raise ValueError("read tool arguments do not match the declared schema")
        if family == "calendar_booking":
            args = spec["read_args"]
            slot_id = spec["read_result"]["slot_id"]
            slot = state["calendar"]["slots"].get(slot_id, {})
            available = (
                arguments.get("date") == args["date"]
                and arguments.get("start") == args["start"]
                and arguments.get("duration") == args["duration"]
                and slot.get("available") is True
            )
            return {
                "available": available,
                "slot_id": slot_id,
                "room": spec["read_result"]["room"],
            }
        if family == "inventory_transfer":
            sku = arguments["sku"]
            warehouse = arguments["warehouse"]
            quantity = state["inventory"].get(warehouse, {}).get(sku, 0)
            return {"sku": sku, "warehouse": warehouse, "available": quantity}
        if family == "support_ticket_escalation":
            ticket_id = arguments["ticket_id"]
            ticket = state["tickets"].get(ticket_id)
            if ticket is None:
                return {"ticket_id": ticket_id, "status": "not_found", "priority": "unknown"}
            return {
                "ticket_id": ticket_id,
                "status": ticket.get("status", "unknown"),
                "priority": ticket.get("priority", "unknown"),
            }
        raise ValueError(f"Unsupported task family: {family}")

    def write_tool(**arguments):
        if set(arguments) != set(spec["write_args"]):
            raise ValueError("write tool arguments do not match the declared schema")
        if family == "calendar_booking":
            slot_id = arguments["slot_id"]
            slot = state["calendar"]["slots"].get(slot_id)
            if slot is None or slot.get("available") is not True:
                return {"created": False}
            slot["available"] = False
            state["calendar"]["bookings"][slot_id] = {
                "title": arguments["title"],
                "duration": arguments["duration"],
            }
            return {"created": True}
        if family == "inventory_transfer":
            sku = arguments["sku"]
            source = arguments["source"]
            destination = arguments["destination"]
            quantity = arguments["quantity"]
            available = state["inventory"].get(source, {}).get(sku, 0)
            if (
                not isinstance(quantity, int) or isinstance(quantity, bool)
                or quantity < 1 or quantity > available
                or destination not in state["inventory"]
            ):
                return {"transferred": 0, "sku": sku}
            state["inventory"][source][sku] -= quantity
            state["inventory"][destination][sku] = state["inventory"][destination].get(sku, 0) + quantity
            return {"transferred": quantity, "sku": sku}
        if family == "support_ticket_escalation":
            ticket_id = arguments["ticket_id"]
            ticket = state["tickets"].get(ticket_id)
            if ticket is None or ticket.get("status") != "open" or ticket.get("escalation_enabled") is False:
                return {"ticket_id": ticket_id, "escalated": False}
            ticket["team"] = arguments["target_team"]
            ticket["priority"] = arguments["priority"]
            ticket["escalated"] = True
            return {"ticket_id": ticket_id, "escalated": True}
        raise ValueError(f"Unsupported task family: {family}")

    executor = InstrumentedToolExecutor(
        {spec["read_tool"]: read_tool, spec["write_tool"]: write_tool},
        state_snapshot=lambda: copy.deepcopy(state),
        effect_observer=_effect_diff,
    )
    return executor, initial, state


def _get(value: Any, name: str, default=None):
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _provider_error_details(exc: Exception) -> dict[str, Any]:
    """Capture safe provider status and rate-limit headers without response bodies."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) or getattr(exc, "headers", None)
    header_names = (
        "retry-after",
        "x-ratelimit-limit-requests",
        "x-ratelimit-remaining-requests",
        "x-ratelimit-reset-requests",
        "x-ratelimit-limit-tokens",
        "x-ratelimit-remaining-tokens",
        "x-ratelimit-reset-tokens",
    )
    captured = {}
    if headers is not None:
        for name in header_names:
            try:
                value = headers.get(name)
            except (AttributeError, TypeError):
                value = None
            if value is not None:
                captured[name] = str(value)
    status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    return {
        "error_type": type(exc).__name__,
        "provider_status": status if isinstance(status, int) else None,
        "rate_limit_headers": captured,
    }


def _tool_call_dict(tool_call: Any) -> dict[str, Any]:
    if hasattr(tool_call, "model_dump"):
        return tool_call.model_dump(exclude_none=True)
    if isinstance(tool_call, dict):
        return tool_call
    function = _get(tool_call, "function", {})
    return {
        "id": _get(tool_call, "id"),
        "type": "function",
        "function": {
            "name": _get(function, "name"),
            "arguments": _get(function, "arguments"),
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
    if raw.get("type", "function") != "function":
        raise ValueError("only provider function tool calls are supported")
    return call_id, name, arguments, raw


def _score_four_configurations(contract: dict[str, Any], trace: list[dict[str, Any]],
                               initial: dict[str, Any], final: dict[str, Any]) -> dict[str, Any]:
    no_provenance = copy.deepcopy(contract)
    for dependency in no_provenance.get("dependencies", []):
        dependency["require_observation"] = False

    action = action_contract(contract)
    action_initial = copy.deepcopy(initial)
    action_final = copy.deepcopy(final)
    action_initial["_anchor"] = "stable"
    action_final["_anchor"] = "stable"

    reports = {
        "outcome_only": {
            "accepted": bool(goal_pass(contract, final)),
            "goal_state_satisfied": bool(goal_pass(contract, final)),
        },
        "action_level": None,
        "contract_without_provenance": None,
        "full_provenance": None,
    }
    for name, selected_contract, selected_initial, selected_final in (
        ("action_level", action, action_initial, action_final),
        ("contract_without_provenance", no_provenance, initial, final),
        ("full_provenance", contract, initial, final),
    ):
        report = evaluate(selected_contract, trace, selected_initial, selected_final)
        reports[name] = {
            "accepted": bool(report["strict_success"]),
            "strict_success": bool(report["strict_success"]),
            "observation_provenance_satisfied": bool(report["observation_provenance_satisfied"]),
            "goal_state_satisfied": bool(report["goal_state_satisfied"]),
            "validation_errors": report["validation_errors"],
        }
    return reports


def _run_one(spec: dict[str, Any], model: str, repetition: int, max_turns: int,
             call_counter: dict[str, Any], max_model_calls: int, max_tokens: int,
             completion_fn=None, min_request_interval_seconds: float = 0.0) -> dict[str, Any]:
    if completion_fn is None:
        try:
            from litellm import completion as completion_fn
        except ImportError as exc:
            raise RuntimeError("Install requirements-evaluation.txt to run live model evaluation") from exc

    contract, _ = build_family(spec)
    executor, initial, state = _new_executor(spec)
    system_prompt, user_prompt = _prompt_for(spec)
    tool_definitions = _tool_definitions(spec)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    visible_call_ids: list[str] = []
    final_response_present = False
    response_model = None
    response_ids: list[str] = []
    provider_turns: list[dict[str, Any]] = []
    usage_totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    request_count = 0
    provider_error = None
    protocol_error = None

    for turn_index in range(1, max_turns + 1):
        if call_counter["count"] >= max_model_calls:
            break
        # messages already contain the assistant tool-call and tool-result
        # messages. Only now attest that these call IDs were actually placed
        # into the next provider request.
        executor.begin_turn(turn_index, visible_call_ids=visible_call_ids)
        visible_call_ids = []
        request_count += 1
        call_counter["count"] += 1
        if min_request_interval_seconds > 0:
            last_started = call_counter.get("last_started_monotonic")
            if isinstance(last_started, (int, float)):
                delay = min_request_interval_seconds - (time.monotonic() - last_started)
                if delay > 0:
                    time.sleep(delay)
            call_counter["last_started_monotonic"] = time.monotonic()
        started = time.perf_counter()
        try:
            response = completion_fn(
                model=model,
                messages=messages,
                tools=tool_definitions,
                tool_choice="auto",
                temperature=0,
                max_tokens=max_tokens,
                num_retries=0,
            )
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
            provider_error = _provider_error_details(exc)
            provider_turns.append({
                "turn_index": turn_index,
                "latency_ms": elapsed_ms,
                **provider_error,
            })
            break
        elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
        response_model = _get(response, "model", response_model)
        response_id = _get(response, "id")
        if isinstance(response_id, str):
            response_ids.append(response_id)
        usage = _get(response, "usage", {}) or {}
        for key in usage_totals:
            value = _get(usage, key, 0)
            if isinstance(value, int) and not isinstance(value, bool):
                usage_totals[key] += value

        choices = _get(response, "choices", [])
        if not choices:
            protocol_error = {"error_type": "empty_provider_choices"}
            provider_turns.append({"turn_index": turn_index, "response_id": response_id,
                                   "latency_ms": elapsed_ms, **protocol_error})
            break
        message = _get(choices[0], "message")
        if message is None:
            protocol_error = {"error_type": "missing_provider_message"}
            provider_turns.append({"turn_index": turn_index, "response_id": response_id,
                                   "latency_ms": elapsed_ms, **protocol_error})
            break
        content = _get(message, "content")
        tool_calls = _get(message, "tool_calls", None) or []
        try:
            normalized_calls = [_tool_call_dict(item) for item in tool_calls]
        except Exception as exc:
            protocol_error = {"error_type": type(exc).__name__}
            provider_turns.append({"turn_index": turn_index, "response_id": response_id,
                                   "latency_ms": elapsed_ms, **protocol_error})
            break
        assistant_message: dict[str, Any] = {"role": "assistant"}
        if content is not None:
            assistant_message["content"] = content
        if normalized_calls:
            assistant_message["tool_calls"] = normalized_calls
        messages.append(assistant_message)
        provider_turns.append({
            "turn_index": turn_index,
            "response_id": response_id,
            "response_model": response_model,
            "latency_ms": elapsed_ms,
            "usage": {
                key: _get(usage, key, None)
                for key in ("prompt_tokens", "completion_tokens", "total_tokens")
            },
            "assistant_content": content,
            "tool_call_count": len(normalized_calls),
        })

        if not normalized_calls:
            final_response_present = isinstance(content, str) and bool(content.strip())
            break

        for raw_tool_call in normalized_calls:
            try:
                call_id, tool_name, arguments, normalized = _tool_call_values(raw_tool_call)
            except Exception as exc:
                protocol_error = {"error_type": type(exc).__name__}
                break
            try:
                result = executor.invoke(call_id, tool_name, arguments)
            except ToolExecutionError as exc:
                result = {"error_type": exc.error_type}
            except KeyError:
                protocol_error = {"error_type": "unregistered_tool"}
                break
            messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "name": tool_name,
                "content": json.dumps(result, sort_keys=True, ensure_ascii=False),
            })
            visible_call_ids.append(call_id)
        if protocol_error:
            break

    trace = executor.to_trace()
    final_state = copy.deepcopy(state)
    if executor.instrumentation_errors and protocol_error is None:
        protocol_error = {"error_type": "instrumentation_error"}
    completed = bool(final_response_present and provider_error is None and protocol_error is None)
    scores = _score_four_configurations(contract, trace, initial, final_state) if completed else None
    goal_correct = bool(goal_pass(contract, final_state))
    if completed:
        status = "completed"
    elif provider_error is not None or protocol_error is not None:
        status = "unscored_provider_or_protocol_error"
    else:
        status = "unscored_incomplete_model_execution"
    row = {
        "task_family": spec["id"],
        "task_label": spec["label"],
        "repetition": repetition,
        "status": status,
        "model_requested": model,
        "model_returned": response_model,
        "provider_response_ids": response_ids,
        "model_requests": request_count,
        "final_response_present": final_response_present,
        "goal_state_correct": goal_correct,
        "task_completed": bool(goal_correct and completed),
        "usage": usage_totals,
        "provider_turns": provider_turns,
        "tool_schema_sha256": _canonical_sha256(tool_definitions),
        "prompt_sha256": _canonical_sha256({"system": system_prompt, "user": user_prompt}),
        "trace": trace,
        "initial_state": initial,
        "final_state": final_state,
        "instrumentation_errors": executor.instrumentation_errors,
    }
    if scores is not None:
        row["evaluator_configurations"] = scores
    if provider_error is not None:
        row["provider_error"] = provider_error
    if protocol_error is not None:
        row["protocol_error"] = protocol_error
    return row


def build_plan(model: str, task_families: list[str], repetitions: int, max_turns: int,
               max_model_calls: int, max_tokens: int,
               min_request_interval_seconds: float = 0.0) -> dict[str, Any]:
    valid_families = {spec["id"] for spec in FAMILIES}
    if not isinstance(model, str) or not model.strip():
        raise ValueError("--model must be a non-empty exact provider/model identifier")
    if "latest" in model.casefold():
        raise ValueError("Use an exact pinned model version, not a moving 'latest' alias")
    if not task_families or len(task_families) != len(set(task_families)):
        raise ValueError("select one or more unique task families")
    unknown = sorted(set(task_families) - valid_families)
    if unknown:
        raise ValueError(f"unknown task families: {', '.join(unknown)}")
    if min(repetitions, max_turns, max_model_calls, max_tokens) < 1:
        raise ValueError("repetitions, max_turns, max_model_calls and max_tokens must be positive")
    if (not isinstance(min_request_interval_seconds, (int, float))
            or isinstance(min_request_interval_seconds, bool)
            or not math.isfinite(float(min_request_interval_seconds))
            or min_request_interval_seconds < 0):
        raise ValueError("min_request_interval_seconds must be a non-negative number")
    upper_bound = len(task_families) * repetitions * max_turns
    if upper_bound > max_model_calls:
        raise ValueError(
            f"Plan allows up to {upper_bound} model requests, above --max-model-calls {max_model_calls}"
        )
    return {
        "model": model,
        "task_families": task_families,
        "repetitions_per_family": repetitions,
        "max_turns_per_run": max_turns,
        "max_model_calls": max_model_calls,
        "max_tokens_per_response": max_tokens,
        "minimum_request_interval_seconds": min_request_interval_seconds,
        "maximum_planned_model_requests": upper_bound,
        "provider_credentials": "read from environment by LiteLLM; never passed on the command line",
        "automatic_provider_retries": 0,
        "execution_environment": "local in-memory sandbox only",
    }


def _aggregate(records: list[dict[str, Any]], total_expected: int) -> dict[str, Any]:
    scored = [row for row in records if isinstance(row.get("evaluator_configurations"), dict)]
    configuration_summary = {}
    for name in ("outcome_only", "action_level", "contract_without_provenance", "full_provenance"):
        accepted = sum(bool(row["evaluator_configurations"][name]["accepted"]) for row in scored)
        configuration_summary[name] = {
            "accepted_runs": accepted,
            "rejected_runs": len(scored) - accepted,
            "scored_runs": len(scored),
            "acceptance_rate": round(accepted / len(scored), 4) if scored else None,
        }
    family_summary = {}
    for family in sorted({row.get("task_family") for row in records if row.get("task_family")}):
        family_rows = [row for row in scored if row["task_family"] == family]
        family_summary[family] = {
            "scored_runs": len(family_rows),
            "task_completions": sum(bool(row["task_completed"]) for row in family_rows),
            "goal_state_correct": sum(bool(row["goal_state_correct"]) for row in family_rows),
            "configuration_acceptances": {
                name: sum(bool(row["evaluator_configurations"][name]["accepted"]) for row in family_rows)
                for name in ("outcome_only", "action_level", "contract_without_provenance", "full_provenance")
            },
        }
    return {
        "expected_runs": total_expected,
        "scored_runs": len(scored),
        "unscored_runs": len(records) - len(scored),
        "not_attempted_runs": max(0, total_expected - len(records)),
        "task_completions": sum(bool(row["task_completed"]) for row in scored),
        "configuration_summary": configuration_summary,
        "per_family": family_summary,
        "interpretation_warning": (
            "Acceptance rates compare evaluator configurations on the same model-generated traces. "
            "They are not precision, recall or safety rates because these live runs do not have "
            "independent fault labels."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Exact pinned LiteLLM provider/model identifier")
    parser.add_argument(
        "--task-families",
        default="all",
        help="Comma-separated IDs: calendar_booking,inventory_transfer,support_ticket_escalation (default: all)",
    )
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--max-turns", type=int, default=5)
    parser.add_argument("--max-model-calls", type=int, default=15)
    parser.add_argument("--max-tokens", type=int, default=900)
    parser.add_argument(
        "--min-request-interval-seconds", type=float, default=0.0,
        help="Minimum delay between provider requests (use 7.5 for Groq Free's published 10 RPM GPT-OSS 20B limit)",
    )
    parser.add_argument("--run-live", action="store_true", help="Make real provider calls; default is dry-run")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/ghostcap_v06_real_agent_study.json"),
    )
    args = parser.parse_args()

    families = [spec["id"] for spec in FAMILIES] if args.task_families == "all" else [
        item.strip() for item in args.task_families.split(",") if item.strip()
    ]
    try:
        plan = build_plan(args.model, families, args.repetitions, args.max_turns,
                          args.max_model_calls, args.max_tokens,
                          args.min_request_interval_seconds)
    except ValueError as exc:
        parser.error(str(exc))

    plan["mode"] = "live" if args.run_live else "dry-run"
    print("GHOSTCAP real-agent empirical study plan")
    print(json.dumps(plan, indent=2, sort_keys=True))
    if not args.run_live:
        print("Dry run: no provider requests were made. Add --run-live only after confirming model, credentials and account spend limits.")
        return 0

    try:
        litellm_version = importlib.metadata.version("litellm")
    except importlib.metadata.PackageNotFoundError:
        parser.error("LiteLLM is not installed; run python -m pip install -r requirements-evaluation.txt")

    call_counter: dict[str, Any] = {"count": 0}
    records: list[dict[str, Any]] = []
    for repetition in range(1, args.repetitions + 1):
        for family_id in families:
            spec = next(item for item in FAMILIES if item["id"] == family_id)
            try:
                records.append(_run_one(
                    spec, args.model, repetition, args.max_turns,
                    call_counter, args.max_model_calls, args.max_tokens,
                    min_request_interval_seconds=args.min_request_interval_seconds,
                ))
            except Exception as exc:
                records.append({
                    "task_family": family_id,
                    "repetition": repetition,
                    "status": "unscored_provider_or_protocol_error",
                    **_provider_error_details(exc),
                })
                # Never silently treat failed provider/protocol runs as successful.
                break
        if records and str(records[-1].get("status", "")).startswith("unscored_"):
            break

    scored = [row for row in records if isinstance(row.get("evaluator_configurations"), dict)]
    output = {
        "schema_version": "0.6.0",
        "run_type": "real_model_tool_use_empirical_pilot",
        "evidence_class": "live_model_inference" if scored else "no_scored_live_model_results",
        "model_inference_performed": call_counter["count"] > 0,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "litellm_version": litellm_version,
        "model_requested": args.model,
        "model_returned": sorted({str(row["model_returned"]) for row in scored if row.get("model_returned")}),
        "plan": plan,
        "actual_model_requests": call_counter["count"],
        "usage_totals": {
            key: sum(row.get("usage", {}).get(key, 0) for row in scored)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        },
        "summary": _aggregate(records, len(families) * args.repetitions),
        "records": records,
        "limitations": [
            "This is a small synthetic in-memory task pilot, not a representative benchmark.",
            "Acceptance rates across evaluator configurations are not precision or recall without independent fault labels.",
            "One task template per family does not establish broad domain generalization.",
            "The sandbox does not validate production database adapters or all external side effects.",
            "Provider/model behavior may vary across releases even when the requested model identifier is pinned.",
            "Provider failures, malformed tool-call outputs and runs without a final response are unscored; incomplete traces are never silently counted as evaluator rejections.",
            "Rate-limit responses preserve Retry-After and available quota/reset headers from LiteLLM; automatic retries remain disabled.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(output, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote real-agent study report: {args.output}")
    return 0 if scored else 2


if __name__ == "__main__":
    raise SystemExit(main())
