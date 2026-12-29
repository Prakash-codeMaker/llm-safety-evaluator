"""GHOSTCAP capture-validation API v0.7.0.

This module wraps the v0.6 trace scorer with two independently supplied
evidence checks: exact model-request visibility and complete tool-state
observation. It does not change or retune the v0.6 scorer.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import math
from typing import Any

from .scorer import evaluate as evaluate_trace

CAPTURE_VALIDATION_SCHEMA_VERSION = "0.7.0"
MODEL_BOUNDARY = "sdk_model_request"
EFFECT_BOUNDARY = "tool_state_store"
FULL_MODEL_SCOPE = "full_model_request"
FULL_EFFECT_SCOPE = "full_tool_state"


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _sha256(value: Any) -> str | None:
    try:
        return hashlib.sha256(_canonical_bytes(value)).hexdigest()
    except (TypeError, ValueError):
        return None


def _digest_matches(actual: Any, expected: str | None) -> bool:
    return (
        isinstance(actual, str)
        and len(actual) == 64
        and expected is not None
        and actual == expected
    )


def _state_diff(before: Any, after: Any, prefix: str = "") -> list[dict[str, Any]]:
    """Return a deterministic leaf-level diff for JSON-like state objects."""
    changes: list[dict[str, Any]] = []
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(set(before) | set(after)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in before:
                changes.append({"path": path, "before": None, "after": copy.deepcopy(after[key])})
            elif key not in after:
                changes.append({"path": path, "before": copy.deepcopy(before[key]), "after": None})
            else:
                changes.extend(_state_diff(before[key], after[key], path))
        return changes
    if before != after:
        changes.append(
            {"path": prefix, "before": copy.deepcopy(before), "after": copy.deepcopy(after)}
        )
    return changes


def _trace_index(trace: Any) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[str]]:
    calls: dict[str, dict[str, Any]] = {}
    results: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    if not isinstance(trace, list):
        return calls, results, ["trace must be a list"]

    for index, event in enumerate(trace):
        if not isinstance(event, dict):
            errors.append(f"trace[{index}] must be an object")
            continue
        kind = event.get("kind")
        call_id = event.get("call_id")
        if not isinstance(call_id, str) or not call_id:
            errors.append(f"trace[{index}].call_id must be a non-empty string")
            continue
        target = calls if kind == "tool_call" else results if kind == "tool_result" else None
        if target is None:
            continue
        if call_id in target:
            errors.append(f"duplicate {kind} for call_id {call_id}")
            continue
        target[call_id] = event

    for call_id in calls:
        if call_id not in results:
            errors.append(f"tool call {call_id} has no tool result for capture validation")
    for call_id in results:
        if call_id not in calls:
            errors.append(f"tool result {call_id} has no matching tool call for capture validation")
    return calls, results, errors


def _is_strict_json_value(value: Any) -> bool:
    """Return true only for JSON values (no tuples, sets, or non-string keys)."""
    if value is None or type(value) in (str, int, bool):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_strict_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _is_strict_json_value(item)
            for key, item in value.items()
        )
    return False


def _decode_model_output(value: Any) -> Any:
    """Decode JSON or safe Python-literal output used by SDK FunctionTool results.

    Some Agents SDK tool paths serialize a Python dictionary with str(value)
    rather than JSON. ast.literal_eval parses only Python literals; it does not
    execute calls, names, attributes, comprehensions, or other expressions.
    The parsed value is accepted only when it belongs to the strict JSON data
    model, keeping equality deterministic and rejecting Python-only values.
    """
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            pass
        # Avoid unbounded parser work on an unexpectedly large value.
        if len(value) > 1_000_000:
            return value
        try:
            parsed = ast.literal_eval(value)
        except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
            return value
        if _is_strict_json_value(parsed):
            try:
                json.dumps(
                    parsed,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                )
            except (TypeError, ValueError, UnicodeError):
                return value
            return parsed
        return value
    return value


def _validate_trust_policy(policy: Any) -> tuple[dict[str, str], list[str]]:
    errors: list[str] = []
    if not isinstance(policy, dict):
        return {}, ["trust_policy must be an object supplied outside the run evidence"]

    required = {
        "model_observer_id": MODEL_BOUNDARY,
        "effect_observer_id": EFFECT_BOUNDARY,
    }
    normalized: dict[str, str] = {}
    for observer_key, boundary in required.items():
        observer_id = policy.get(observer_key)
        if not isinstance(observer_id, str) or not observer_id.strip():
            errors.append(f"trust_policy.{observer_key} must be a non-empty pinned observer identifier")
        else:
            normalized[observer_key] = observer_id
    if policy.get("model_boundary") != MODEL_BOUNDARY:
        errors.append(f"trust_policy.model_boundary must be {MODEL_BOUNDARY}")
    if policy.get("effect_boundary") != EFFECT_BOUNDARY:
        errors.append(f"trust_policy.effect_boundary must be {EFFECT_BOUNDARY}")
    normalized["model_boundary"] = MODEL_BOUNDARY
    normalized["effect_boundary"] = EFFECT_BOUNDARY
    return normalized, errors


def _validate_model_requests(
    records: Any,
    run_id: str,
    observer_id: str,
    calls: dict[str, dict[str, Any]],
    results: dict[str, dict[str, Any]],
) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]], list[str]]:
    errors: list[str] = []
    checks: list[dict[str, Any]] = []
    by_turn: dict[int, dict[str, Any]] = {}
    appearances: dict[str, list[int]] = {}
    previous_sequence = 0
    seen_request_ids: set[str] = set()

    if not isinstance(records, list) or not records:
        return {}, checks, ["model_requests must contain every model request for the run"]

    for index, record in enumerate(records):
        item_errors: list[str] = []
        if not isinstance(record, dict):
            errors.append(f"model_requests[{index}] must be an object")
            continue

        sequence = record.get("sequence")
        turn = record.get("turn_index")
        request_id = record.get("request_id")
        if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence <= previous_sequence:
            item_errors.append("sequence must be a positive, strictly increasing integer")
        else:
            previous_sequence = sequence
        if not isinstance(turn, int) or isinstance(turn, bool) or turn < 1:
            item_errors.append("turn_index must be a positive integer")
        elif turn in by_turn:
            item_errors.append(f"duplicate model request for turn {turn}")
        if not isinstance(request_id, str) or not request_id:
            item_errors.append("request_id must be a non-empty string")
        elif request_id in seen_request_ids:
            item_errors.append(f"duplicate request_id {request_id}")
        else:
            seen_request_ids.add(request_id)
        if record.get("run_id") != run_id:
            item_errors.append("run_id does not match the evidence run")
        if record.get("observer_id") != observer_id:
            item_errors.append("model observer_id is not in the external trust policy")
        if record.get("boundary") != MODEL_BOUNDARY:
            item_errors.append(f"boundary must be {MODEL_BOUNDARY}")
        if record.get("scope") != FULL_MODEL_SCOPE or record.get("capture_complete") is not True:
            item_errors.append("model request must attest complete full_model_request capture")

        payload = record.get("payload")
        if not isinstance(payload, dict):
            item_errors.append("payload must contain the captured SDK model request object")
        elif not _digest_matches(record.get("payload_sha256"), _sha256(payload)):
            item_errors.append("payload_sha256 does not match a valid captured request payload")

        input_items = payload.get("input") if isinstance(payload, dict) else None
        if not isinstance(input_items, list):
            item_errors.append("captured payload.input must be a complete list")
            input_items = []

        if isinstance(turn, int) and not isinstance(turn, bool) and turn > 0:
            if not item_errors:
                by_turn[turn] = record
            seen_in_request: set[str] = set()
            for input_index, input_item in enumerate(input_items):
                if not isinstance(input_item, dict) or input_item.get("type") != "function_call_output":
                    continue
                call_id = input_item.get("call_id")
                if not isinstance(call_id, str) or not call_id:
                    item_errors.append(
                        f"payload.input[{input_index}] function_call_output needs call_id"
                    )
                    continue
                if call_id in seen_in_request:
                    item_errors.append(f"duplicate function_call_output for {call_id} in turn {turn}")
                    continue
                seen_in_request.add(call_id)
                if call_id not in results:
                    item_errors.append(
                        f"model request contains tool result {call_id} absent from the trace"
                    )
                    continue
                observed_output = _decode_model_output(input_item.get("output"))
                trace_output = results[call_id].get("result")
                if observed_output != trace_output:
                    item_errors.append(
                        f"model-visible output for {call_id} differs from the recorded tool result"
                    )
                appearances.setdefault(call_id, []).append(turn)

        checks.append(
            {
                "request_id": request_id,
                "turn_index": turn,
                "ok": not item_errors,
                "errors": item_errors,
            }
        )
        errors.extend(f"model_requests[{index}]: {message}" for message in item_errors)

    turns = sorted(by_turn)
    if turns and turns != list(range(1, len(turns) + 1)):
        errors.append("model request turns must be complete and contiguous from turn 1")

    for call_id, result in results.items():
        visible_turn = result.get("visible_before_turn")
        seen_turns = appearances.get(call_id, [])
        if visible_turn is None:
            if seen_turns:
                errors.append(
                    f"tool result {call_id} appears in a captured model request but trace claims it was not visible"
                )
            continue
        if not isinstance(visible_turn, int) or isinstance(visible_turn, bool) or visible_turn < 1:
            errors.append(f"tool result {call_id}.visible_before_turn is invalid")
            continue
        if not seen_turns:
            errors.append(
                f"tool result {call_id} claims visibility at turn {visible_turn}, but no captured request contains it"
            )
        elif min(seen_turns) != visible_turn:
            errors.append(
                f"tool result {call_id} first appears at turn {min(seen_turns)}, not claimed turn {visible_turn}"
            )
        call = calls.get(call_id, {})
        call_turn = call.get("turn_index")
        if isinstance(call_turn, int) and not isinstance(call_turn, bool) and visible_turn <= call_turn:
            errors.append(f"tool result {call_id} was claimed visible before its producing call completed")

    return by_turn, checks, errors


def _validate_effect_observations(
    records: Any,
    run_id: str,
    observer_id: str,
    calls: dict[str, dict[str, Any]],
    results: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    errors: list[str] = []
    checks: list[dict[str, Any]] = []
    previous_sequence = 0
    seen_call_ids: set[str] = set()

    if not isinstance(records, list):
        return checks, ["effect_observations must be a list"]

    for index, record in enumerate(records):
        item_errors: list[str] = []
        if not isinstance(record, dict):
            errors.append(f"effect_observations[{index}] must be an object")
            continue
        sequence = record.get("sequence")
        call_id = record.get("call_id")
        if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence <= previous_sequence:
            item_errors.append("sequence must be a positive, strictly increasing integer")
        else:
            previous_sequence = sequence
        if not isinstance(call_id, str) or not call_id:
            item_errors.append("call_id must be a non-empty string")
        elif call_id in seen_call_ids:
            item_errors.append(f"duplicate effect observation for {call_id}")
        else:
            seen_call_ids.add(call_id)
        if record.get("run_id") != run_id:
            item_errors.append("run_id does not match the evidence run")
        if record.get("observer_id") != observer_id:
            item_errors.append("effect observer_id is not in the external trust policy")
        if record.get("boundary") != EFFECT_BOUNDARY:
            item_errors.append(f"boundary must be {EFFECT_BOUNDARY}")
        if record.get("coverage_status") != "complete" or record.get("scope") != FULL_EFFECT_SCOPE:
            item_errors.append("effect observation must attest complete full_tool_state coverage")

        before = record.get("state_before")
        after = record.get("state_after")
        effects = record.get("effects")
        if not isinstance(before, dict) or not isinstance(after, dict):
            item_errors.append("authoritative state_before and state_after snapshots must be objects")
        if not isinstance(effects, list):
            item_errors.append("authoritative effects must be a list")
            effects = []
        if not _digest_matches(record.get("state_before_sha256"), _sha256(before)):
            item_errors.append("state_before_sha256 does not match a valid authoritative snapshot")
        if not _digest_matches(record.get("state_after_sha256"), _sha256(after)):
            item_errors.append("state_after_sha256 does not match a valid authoritative snapshot")
        if not _digest_matches(record.get("effects_sha256"), _sha256(effects)):
            item_errors.append("effects_sha256 does not match valid authoritative effects")

        if isinstance(before, dict) and isinstance(after, dict):
            derived_effects = _state_diff(before, after)
            if effects != derived_effects:
                item_errors.append("authoritative effects do not equal the diff of the state snapshots")

        call = calls.get(call_id) if isinstance(call_id, str) else None
        result = results.get(call_id) if isinstance(call_id, str) else None
        if call is None or result is None:
            item_errors.append("effect observation has no matching trace call and result")
        else:
            if "state_before" not in call or call.get("state_before") != before:
                item_errors.append("trace call-time snapshot differs from the authoritative state_before")
            trace_effects = result.get("effects")
            if not isinstance(trace_effects, list):
                item_errors.append("trace tool result must explicitly include an effects list")
            elif trace_effects != effects:
                item_errors.append("trace effects differ from the independently observed state diff")

        checks.append({"call_id": call_id, "ok": not item_errors, "errors": item_errors})
        errors.extend(f"effect_observations[{index}]: {message}" for message in item_errors)

    for call_id in calls:
        if call_id not in seen_call_ids:
            errors.append(f"tool call {call_id} has no complete effect observation")
    for call_id in seen_call_ids:
        if call_id not in calls:
            errors.append(f"effect observation {call_id} has no matching tool call")

    return checks, errors


def evaluate_capture_v07(
    contract: dict[str, Any],
    trace: list[dict[str, Any]],
    initial_state: dict[str, Any],
    final_state: dict[str, Any],
    evidence: dict[str, Any],
    trust_policy: dict[str, Any],
) -> dict[str, Any]:
    """Evaluate a v0.6 contract and require independently reconciled v0.7 evidence.

    The trust policy must be pinned by the caller outside the run evidence. This
    function checks evidence consistency and observer identity, but observer IDs
    are not cryptographic authentication. Use an authenticated, access-controlled
    evidence channel and independently review the observer implementation.
    """
    trace_only = evaluate_trace(contract, trace, initial_state, final_state)
    calls, results, trace_errors = _trace_index(trace)
    trust, trust_errors = _validate_trust_policy(trust_policy)

    errors = list(trace_errors) + list(trust_errors)
    if not isinstance(evidence, dict):
        evidence = {}
        errors.append("evidence must be an object")
    if evidence.get("schema_version") != CAPTURE_VALIDATION_SCHEMA_VERSION:
        errors.append(
            f"evidence schema_version must be {CAPTURE_VALIDATION_SCHEMA_VERSION}"
        )
    run_id = evidence.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        errors.append("evidence.run_id must be a non-empty string")

    model_checks: list[dict[str, Any]] = []
    effect_checks: list[dict[str, Any]] = []
    if isinstance(run_id, str) and run_id:
        _, model_checks, model_errors = _validate_model_requests(
            evidence.get("model_requests"),
            run_id,
            trust.get("model_observer_id", ""),
            calls,
            results,
        )
        effect_checks, effect_errors = _validate_effect_observations(
            evidence.get("effect_observations"),
            run_id,
            trust.get("effect_observer_id", ""),
            calls,
            results,
        )
        errors.extend(model_errors)
        errors.extend(effect_errors)
    else:
        errors.append("capture evidence cannot be reconciled without a valid run_id")

    capture_valid = not errors
    capture_validated_success = bool(trace_only.get("strict_success")) and capture_valid
    return {
        "capture_schema_version": CAPTURE_VALIDATION_SCHEMA_VERSION,
        "trace_only_success": bool(trace_only.get("strict_success")),
        "capture_validated_success": capture_validated_success,
        "strict_success": capture_validated_success,
        "verdict_basis": "v0.6 trace score AND v0.7 model-request/effect evidence validation",
        "trace_only_report": trace_only,
        "capture_validation": {
            "valid": capture_valid,
            "model_request_checks": model_checks,
            "effect_observation_checks": effect_checks,
            "errors": errors,
        },
    }
