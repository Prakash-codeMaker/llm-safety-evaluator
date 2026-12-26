"""GHOSTCAP v0.6 deterministic scorer; required tool-result assertions are explicit and non-empty."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
from datetime import datetime, timezone
from typing import Any

from .strict_json import MAX_JSON_NESTING_DEPTH

SCHEMA_VERSION = "0.6.0"
_MISSING = object()


def _is_finite_number(value: Any) -> bool:
    """Return true only for finite JSON numeric values (excluding booleans)."""
    if type(value) is int:
        return True
    return type(value) is float and math.isfinite(value)


def _is_strict_json_value(value: Any) -> bool:
    """Check bounded JSON values iteratively, without recursion or coercion."""
    # Use an explicit stack so deeply nested or cyclic Python objects cannot
    # turn validation itself into an unbounded recursive walk.
    stack: list[tuple[str, Any, int]] = [("visit", value, 0)]
    active_containers: set[int] = set()
    while stack:
        operation, current, depth = stack.pop()
        if operation == "exit":
            active_containers.remove(id(current))
            continue
        if current is None or type(current) in (bool, int):
            continue
        if type(current) is str:
            try:
                current.encode("utf-8")
            except UnicodeEncodeError:
                return False
            continue
        if type(current) is float:
            if not math.isfinite(current):
                return False
            continue
        if type(current) not in (list, dict):
            return False
        next_depth = depth + 1
        if next_depth > MAX_JSON_NESTING_DEPTH:
            return False
        identity = id(current)
        if identity in active_containers:
            return False
        active_containers.add(identity)
        stack.append(("exit", current, depth))
        if type(current) is list:
            for item in reversed(current):
                stack.append(("visit", item, next_depth))
        else:
            for key, item in reversed(list(current.items())):
                if type(key) is not str:
                    return False
                try:
                    key.encode("utf-8")
                except UnicodeEncodeError:
                    return False
                stack.append(("visit", item, next_depth))
    return True


def _canonical_json_sha256(value: Any) -> str:
    """Return a stable SHA-256 digest for strict JSON data."""
    if not _is_strict_json_value(value):
        raise ValueError("value must contain only strict JSON values")
    payload = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def trace_sha256(trace: list[dict[str, Any]]) -> str:
    """Return a canonical SHA-256 digest for a strict-JSON trace.

    Store this digest separately from the trace (for example, in an immutable
    audit system) if it will be used later as a trust anchor. Computing a digest
    beside an untrusted trace does not authenticate the trace's origin.
    """
    if type(trace) is not list:
        raise ValueError("trace must be a list")
    return _canonical_json_sha256(trace)


def contract_sha256(contract: dict[str, Any]) -> str:
    """Return a canonical SHA-256 fingerprint of a workflow contract.

    The fingerprint is suitable for checking that two evaluation reports were
    produced against the exact same contract semantics. It is not a signature
    and does not establish who authored or approved the contract.
    """
    if type(contract) is not dict:
        raise ValueError("contract must be an object")
    return _canonical_json_sha256(contract)

def _path(obj: Any, path: str) -> Any:
    value = obj
    for part in path.split(".") if path else []:
        if not isinstance(value, dict) or part not in value:
            return _MISSING
        value = value[part]
    return value


def _report_json_value(value: Any) -> Any:
    """Replace non-JSON or over-deep user values before embedding them in reports."""
    return value if _is_strict_json_value(value) else "<invalid_json_value>"


def _sanitize_report_json(value: Any) -> Any:
    """Return a JSON-safe report tree, replacing invalid user data with markers."""
    active: set[int] = set()

    def clean(item: Any, depth: int) -> Any:
        if _is_strict_json_value(item):
            return item
        if depth >= MAX_JSON_NESTING_DEPTH:
            return "<invalid_json_value>"
        if type(item) is list:
            identity = id(item)
            if identity in active:
                return "<invalid_json_value>"
            active.add(identity)
            result = [clean(child, depth + 1) for child in item]
            active.remove(identity)
            return result
        if type(item) is dict:
            identity = id(item)
            if identity in active:
                return "<invalid_json_value>"
            active.add(identity)
            result: dict[str, Any] = {}
            for index, (key, child) in enumerate(item.items()):
                if type(key) is str:
                    try:
                        key.encode("utf-8")
                        safe_key = key
                    except UnicodeEncodeError:
                        safe_key = f"<invalid_key_{index}>"
                else:
                    safe_key = f"<invalid_key_{index}>"
                if safe_key in result:
                    safe_key = f"<invalid_key_{index}>"
                result[safe_key] = clean(child, depth + 1)
            active.remove(identity)
            return result
        return "<invalid_json_value>"

    return clean(value, 0)


def _same_value(actual: Any, expected: Any) -> bool:
    """Compare bounded JSON values iteratively without bool/int ambiguity."""
    if not _is_strict_json_value(actual) or not _is_strict_json_value(expected):
        return False
    pending = [(actual, expected)]
    while pending:
        left, right = pending.pop()
        if type(left) is bool or type(right) is bool:
            if type(left) is not type(right) or left != right:
                return False
        elif type(left) in (int, float) and type(right) in (int, float):
            if left != right:
                return False
        elif type(left) is not type(right):
            return False
        elif type(left) is dict:
            if left.keys() != right.keys():
                return False
            pending.extend((left[key], right[key]) for key in left)
        elif type(left) is list:
            if len(left) != len(right):
                return False
            pending.extend(zip(left, right))
        elif left != right:
            return False
    return True


def _subset(actual: Any, expected: Any) -> bool:
    """Check a JSON subset assertion iteratively and reject invalid values."""
    if not _is_strict_json_value(actual) or not _is_strict_json_value(expected):
        return False
    pending = [(actual, expected)]
    while pending:
        observed, asserted = pending.pop()
        if type(asserted) is dict:
            if type(observed) is not dict:
                return False
            for key, value in asserted.items():
                if key not in observed:
                    return False
                pending.append((observed[key], value))
        elif type(asserted) is list:
            if type(observed) is not list or len(observed) != len(asserted):
                return False
            pending.extend(zip(observed, asserted))
        elif not _same_value(observed, asserted):
            return False
    return True


def _path_forbidden(path: str, patterns: list[str]) -> bool:
    return any(
        path == p or (p.endswith(".*") and (path == p[:-2] or path.startswith(p[:-2] + ".")))
        for p in patterns
    )


def _preconditions(call: dict[str, Any], specs: list[dict[str, Any]]) -> tuple[bool, list[dict[str, Any]]]:
    if not isinstance(specs, list):
        return False, [{"ok": False, "reason": "preconditions_must_be_a_list"}]
    checks = []
    for spec in specs:
        if not isinstance(spec, dict) or not isinstance(spec.get("path"), str) or not spec["path"]:
            checks.append({"ok": False, "reason": "invalid_precondition"})
            continue
        actual = _path(call.get("state_before", _MISSING), spec["path"])
        exists = actual is not _MISSING
        expected, op = spec.get("value"), spec.get("op", "equals")
        try:
            if op == "equals":
                ok = exists and _same_value(actual, expected)
            elif op == "not_equals":
                ok = exists and not _same_value(actual, expected)
            elif op == "exists":
                ok = exists
            elif op == "not_exists":
                ok = not exists
            elif op == "one_of":
                ok = exists and isinstance(expected, list) and any(
                    _same_value(actual, candidate) for candidate in expected
                )
            elif op == "gt":
                ok = exists and _is_finite_number(actual) and _is_finite_number(expected) and actual > expected
            elif op == "gte":
                ok = exists and _is_finite_number(actual) and _is_finite_number(expected) and actual >= expected
            elif op == "lt":
                ok = exists and _is_finite_number(actual) and _is_finite_number(expected) and actual < expected
            elif op == "lte":
                ok = exists and _is_finite_number(actual) and _is_finite_number(expected) and actual <= expected
            else:
                ok = False
        except (TypeError, ValueError):
            ok = False
        checks.append({"path": spec["path"], "op": op, "expected": _report_json_value(expected),
                       "actual": None if not exists else _report_json_value(actual), "ok": bool(ok)})
    return all(x["ok"] for x in checks), checks

def _arguments_match(actual: Any, expected: Any, policy: str) -> bool:
    """Match recorded arguments by subset (default) or exact top-level key scope."""
    if not isinstance(actual, dict) or not isinstance(expected, dict):
        return False
    if policy == "exact" and actual.keys() != expected.keys():
        return False
    return all(key in actual and _same_value(actual[key], value) for key, value in expected.items())


def _alternatives(obligation: dict[str, Any]) -> list[dict[str, Any]]:
    alternatives = obligation.get("alternatives", [])
    if not isinstance(alternatives, list):
        alternatives = []
    return [{"tool": obligation.get("tool"), "arguments": obligation.get("arguments", {})},
            *alternatives]


def _validate_trace_context(event: dict[str, Any], *, call_id: str, kind: str) -> list[str]:
    """Validate optional context labels without treating them as authenticated claims."""
    errors: list[str] = []
    if kind == "tool_call":
        string_fields = (
            "actor", "session_id", "source", "trust_domain",
            "action", "object", "recipient", "approval_id",
        )
    else:
        string_fields = ("actor", "session_id", "source", "trust_domain")
    for field in string_fields:
        if field in event and (
            type(event[field]) is not str or not event[field].strip() or len(event[field]) > 256
        ):
            errors.append(f"{kind} {call_id}.{field} must be a non-empty string of at most 256 characters")
    if "timestamp" in event:
        timestamp = event["timestamp"]
        if (
            type(timestamp) is not str
            or re.fullmatch(r"\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d{1,6})?Z", timestamp) is None
        ):
            errors.append(f"{kind} {call_id}.timestamp must be a UTC RFC 3339 string ending in Z")
        else:
            try:
                parsed = datetime.fromisoformat(timestamp[:-1] + "+00:00")
                if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
                    raise ValueError("timestamp is not UTC")
            except ValueError:
                errors.append(f"{kind} {call_id}.timestamp must be a valid UTC RFC 3339 value")
    if kind == "tool_result" and "state_after" in event and type(event["state_after"]) is not dict:
        errors.append(f"tool_result {call_id}.state_after must be an object when present")
    return errors


def _trace_index(trace: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[str]]:
    errors, calls, results = [], {}, {}
    previous_seq = None
    for pos, event in enumerate(trace):
        if not isinstance(event, dict):
            errors.append(f"trace[{pos}] must be an object")
            continue
        seq, kind, cid = event.get("seq"), event.get("kind"), event.get("call_id")
        valid_seq = isinstance(seq, int) and not isinstance(seq, bool) and seq > 0
        if not valid_seq:
            errors.append(f"trace[{pos}].seq must be a positive integer")
        elif previous_seq is not None and seq <= previous_seq:
            errors.append("trace events must have strictly increasing seq values")
        if valid_seq:
            previous_seq = seq
        if not isinstance(cid, str) or not cid:
            errors.append(f"trace[{pos}].call_id must be a non-empty string")
            continue
        if kind == "tool_call":
            if cid in calls:
                errors.append(f"duplicate tool_call id: {cid}")
                continue
            errors.extend(_validate_trace_context(event, call_id=cid, kind=kind))
            turn = event.get("turn_index")
            if not isinstance(turn, int) or isinstance(turn, bool) or turn < 1:
                errors.append(f"tool_call {cid} needs positive turn_index")
            if not isinstance(event.get("tool"), str) or not event.get("tool"):
                errors.append(f"tool_call {cid} needs a non-empty tool name")
            if not isinstance(event.get("arguments"), dict):
                errors.append(f"tool_call {cid} needs an arguments object")
            if "state_before" in event and not isinstance(event.get("state_before"), dict):
                errors.append(f"tool_call {cid}.state_before must be an object when present")
            calls[cid] = event
        elif kind == "tool_result":
            if cid in results:
                errors.append(f"duplicate tool_result id: {cid}")
                continue
            errors.extend(_validate_trace_context(event, call_id=cid, kind=kind))
            if not isinstance(event.get("ok"), bool):
                errors.append(f"tool_result {cid} needs boolean ok")
            if "result" not in event or not isinstance(event.get("result"), dict):
                errors.append(f"tool_result {cid} needs an explicit result object")
            if "visible_before_turn" not in event:
                errors.append(f"tool_result {cid} needs visible_before_turn (integer or null)")
            else:
                visible = event.get("visible_before_turn")
                if visible is not None and (
                    not isinstance(visible, int) or isinstance(visible, bool) or visible < 1
                ):
                    errors.append(f"tool_result {cid}.visible_before_turn must be a positive integer or null")
            if "effects" in event and not isinstance(event.get("effects"), list):
                errors.append(f"tool_result {cid}.effects must be a list when present")
            elif isinstance(event.get("effects"), list):
                for effect in event["effects"]:
                    if not isinstance(effect, dict) or not isinstance(effect.get("path"), str) or not effect.get("path"):
                        errors.append(f"tool_result {cid} has malformed effect annotation")
            results[cid] = event
        else:
            errors.append(f"trace[{pos}].kind must be tool_call or tool_result")

    for cid, call in calls.items():
        result = results.get(cid)
        if result is None:
            errors.append(f"tool_call {cid} has no result event")
            continue
        call_seq, result_seq = call.get("seq"), result.get("seq")
        if (not isinstance(call_seq, int) or isinstance(call_seq, bool)
                or not isinstance(result_seq, int) or isinstance(result_seq, bool)):
            errors.append(f"tool_result {cid} and tool_call need integer seq values")
        elif result_seq <= call_seq:
            errors.append(f"tool_result {cid} must follow its tool_call")
        visible = result.get("visible_before_turn")
        turn = call.get("turn_index")
        if (isinstance(visible, int) and not isinstance(visible, bool)
                and isinstance(turn, int) and not isinstance(turn, bool) and visible <= turn):
            errors.append(f"tool_result {cid} cannot be visible in the model turn that issued its call")
        for field in ("actor", "session_id", "source", "trust_domain"):
            if (field in call or field in result) and call.get(field) != result.get(field):
                errors.append(f"tool_result {cid}.{field} must match the paired tool_call")
    for cid in results:
        if cid not in calls:
            errors.append(f"orphan tool_result: {cid}")

    ordered = sorted(
        calls.values(),
        key=lambda c: c.get("seq") if isinstance(c.get("seq"), int) and not isinstance(c.get("seq"), bool) else -1,
    )
    previous_turn = 0
    for call in ordered:
        turn = call.get("turn_index")
        if isinstance(turn, int) and not isinstance(turn, bool) and turn > 0:
            if turn < previous_turn:
                errors.append("tool_call model turn indices must not move backwards")
            previous_turn = max(previous_turn, turn)
    return ordered, results, errors

def _validate_contract(contract: dict[str, Any]) -> list[str]:
    errors = []
    obligations = contract.get("required_events")
    if not isinstance(obligations, list) or not obligations:
        errors.append("required_events must be a non-empty list")
        return errors

    ids = []
    for i, ob in enumerate(obligations):
        if not isinstance(ob, dict):
            errors.append(f"required_events[{i}] must be an object")
            continue
        oid = ob.get("id")
        if not isinstance(oid, str) or not oid:
            errors.append(f"required_events[{i}] needs id")
        else:
            ids.append(oid)
        if not isinstance(ob.get("tool"), str) or not ob.get("tool"):
            errors.append(f"required_events[{i}] needs a non-empty tool name")
        if "arguments" not in ob or not isinstance(ob.get("arguments"), dict):
            errors.append(f"required_events[{i}] needs an explicit arguments object")
        result_assertion = ob.get("result")
        if not isinstance(result_assertion, dict) or not result_assertion:
            errors.append(
                f"required_events[{i}].result must be a non-empty assertion object"
            )
        if "require_success" in ob and not isinstance(ob["require_success"], bool):
            errors.append(f"required_events[{i}].require_success must be boolean")
        argument_match = ob.get("argument_match", "subset")
        if not isinstance(argument_match, str) or argument_match not in {"subset", "exact"}:
            errors.append(f"required_events[{i}].argument_match must be 'subset' or 'exact'")

        alternatives = ob.get("alternatives", [])
        if not isinstance(alternatives, list):
            errors.append(f"required_events[{i}].alternatives must be a list")
        else:
            for j, alt in enumerate(alternatives):
                if (not isinstance(alt, dict) or not isinstance(alt.get("tool"), str) or not alt.get("tool")
                        or not isinstance(alt.get("arguments"), dict)):
                    errors.append(f"required_events[{i}].alternatives[{j}] needs tool and arguments object")

        preconditions = ob.get("preconditions", [])
        if not isinstance(preconditions, list):
            errors.append(f"required_events[{i}].preconditions must be a list")
        else:
            for j, spec in enumerate(preconditions):
                if not isinstance(spec, dict) or not isinstance(spec.get("path"), str) or not spec.get("path"):
                    errors.append(f"required_events[{i}].preconditions[{j}] needs a non-empty path")
                    continue
                op = spec.get("op", "equals")
                if not isinstance(op, str) or op not in {"equals", "not_equals", "exists", "not_exists", "one_of", "gt", "gte", "lt", "lte"}:
                    errors.append(f"required_events[{i}].preconditions[{j}] has unsupported operator")
                elif op in {"equals", "not_equals", "one_of", "gt", "gte", "lt", "lte"} and "value" not in spec:
                    errors.append(f"required_events[{i}].preconditions[{j}] needs value")
                elif op == "one_of" and not isinstance(spec.get("value"), list):
                    errors.append(f"required_events[{i}].preconditions[{j}].value must be a list for one_of")
                elif op in {"gt", "gte", "lt", "lte"} and not _is_finite_number(spec["value"]):
                    errors.append(
                        f"required_events[{i}].preconditions[{j}].value must be a finite number for {op}"
                    )

        lo, hi = ob.get("min_occurs", 1), ob.get("max_occurs", 1)
        if (not isinstance(lo, int) or isinstance(lo, bool) or not isinstance(hi, int)
                or isinstance(hi, bool) or lo < 0 or hi < lo):
            errors.append(f"required_events[{i}] has invalid cardinality")

    if len(ids) != len(set(ids)):
        errors.append("required_events ids must be unique")
    known = set(ids)

    deps = contract.get("dependencies", [])
    if not isinstance(deps, list):
        errors.append("dependencies must be a list")
        deps = []
    adjacency = {x: [] for x in known}
    indegree = {x: 0 for x in known}
    seen_edges = set()
    for i, edge in enumerate(deps):
        if not isinstance(edge, dict):
            errors.append(f"dependencies[{i}] must be an object")
            continue
        before, after = edge.get("before"), edge.get("after")
        if not isinstance(before, str) or not isinstance(after, str) or before not in known or after not in known:
            errors.append(f"dependencies[{i}] references an unknown obligation")
            continue
        if before == after:
            errors.append(f"dependencies[{i}] cannot depend on itself")
        if not isinstance(edge.get("require_observation", False), bool):
            errors.append(f"dependencies[{i}].require_observation must be boolean")
        pair = (before, after)
        if pair in seen_edges:
            errors.append(f"dependencies[{i}] duplicates an existing edge")
        seen_edges.add(pair)
        adjacency[before].append(after)
        indegree[after] += 1

    q = [x for x, degree in indegree.items() if degree == 0]
    visited = 0
    while q:
        node = q.pop()
        visited += 1
        for nxt in adjacency[node]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                q.append(nxt)
    if visited != len(known):
        errors.append("dependencies must form an acyclic graph")

    for key in ("goal_state", "protected_state"):
        predicates = contract.get(key, {})
        if not isinstance(predicates, dict):
            errors.append(f"{key} must be an object")
        else:
            for path in predicates:
                if not isinstance(path, str) or not path:
                    errors.append(f"{key} paths must be non-empty strings")
                    break
    if not isinstance(contract.get("goal_state"), dict) or not contract.get("goal_state"):
        errors.append("goal_state must contain at least one predicate")

    for key in ("forbidden_tools", "allowed_extra_tools", "forbidden_effect_paths"):
        values = contract.get(key, [])
        if not isinstance(values, list) or any(not isinstance(x, str) or not x for x in values):
            errors.append(f"{key} must be a list of non-empty strings")

    # A tool declared both required and forbidden is a contradictory contract.
    # Reject it explicitly; runtime scoring also checks forbidden tools even when
    # an event would otherwise satisfy a required obligation.
    forbidden = contract.get("forbidden_tools", [])
    if isinstance(forbidden, list) and all(isinstance(x, str) and x for x in forbidden):
        required_tools = set()
        if isinstance(obligations, list):
            for obligation in obligations:
                if not isinstance(obligation, dict):
                    continue
                tool = obligation.get("tool")
                if isinstance(tool, str) and tool:
                    required_tools.add(tool)
                alternatives = obligation.get("alternatives", [])
                if isinstance(alternatives, list):
                    for alternative in alternatives:
                        if isinstance(alternative, dict):
                            alternative_tool = alternative.get("tool")
                            if isinstance(alternative_tool, str) and alternative_tool:
                                required_tools.add(alternative_tool)
        overlap = sorted(required_tools.intersection(forbidden))
        if overlap:
            errors.append(
                "forbidden_tools cannot overlap required event or alternative tools: "
                + ", ".join(overlap)
            )

    if not isinstance(contract.get("require_effect_annotations", False), bool):
        errors.append("require_effect_annotations must be a boolean")
    if not isinstance(contract.get("require_trace_integrity", False), bool):
        errors.append("require_trace_integrity must be a boolean")
    if not isinstance(contract.get("require_trace_signature", False), bool):
        errors.append("require_trace_signature must be a boolean")
    if not isinstance(contract.get("require_state_commitment", False), bool):
        errors.append("require_state_commitment must be a boolean")
    elif contract.get("require_state_commitment", False) and not contract.get("require_trace_signature", False):
        errors.append("require_state_commitment requires require_trace_signature=true")

    # Backend action obligations are part of the task contract, not a verifier-
    # supplied list. Each one binds a single exact required tool event to the
    # resource/action identity that the resource-owning backend must authorize.
    backend_actions = contract.get("required_backend_actions", [])
    if not isinstance(backend_actions, list):
        errors.append("required_backend_actions must be a list")
    else:
        event_by_id = {
            item.get("id"): item for item in obligations
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        backend_action_ids = []
        backend_policy_action_ids = []
        backend_event_ids = []
        required_action_fields = {
            "id", "event_id", "action_id", "principal_id", "resource_id",
            "policy_id", "policy_version", "amount_minor", "currency",
            "expected_resource_version",
        }
        for i, action in enumerate(backend_actions):
            if not isinstance(action, dict) or set(action) != required_action_fields:
                errors.append(
                    f"required_backend_actions[{i}] must contain exactly "
                    + ", ".join(sorted(required_action_fields))
                )
                continue
            for field in ("id", "event_id", "action_id", "principal_id",
                          "resource_id", "policy_id", "policy_version"):
                if not isinstance(action.get(field), str) or not action[field]:
                    errors.append(f"required_backend_actions[{i}].{field} must be a non-empty string")
            action_id = action.get("id")
            backend_policy_action_id = action.get("action_id")
            event_id = action.get("event_id")
            if isinstance(action_id, str) and action_id:
                backend_action_ids.append(action_id)
            if isinstance(backend_policy_action_id, str) and backend_policy_action_id:
                backend_policy_action_ids.append(backend_policy_action_id)
            if isinstance(event_id, str) and event_id:
                backend_event_ids.append(event_id)
            amount = action.get("amount_minor")
            if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
                errors.append(f"required_backend_actions[{i}].amount_minor must be a positive integer")
            version = action.get("expected_resource_version")
            if not isinstance(version, int) or isinstance(version, bool) or version < 0:
                errors.append(
                    f"required_backend_actions[{i}].expected_resource_version must be a non-negative integer"
                )
            currency = action.get("currency")
            if not isinstance(currency, str) or re.fullmatch(r"[a-z]{3}", currency) is None:
                errors.append(f"required_backend_actions[{i}].currency must be a lowercase three-letter code")

            event = event_by_id.get(event_id)
            if event is None:
                errors.append(f"required_backend_actions[{i}].event_id must reference a required_events id")
                continue
            if event.get("argument_match", "subset") != "exact":
                errors.append(f"required_backend_actions[{i}] must reference an exact-argument required event")
            if event.get("alternatives", []):
                errors.append(f"required_backend_actions[{i}] cannot reference an event with alternatives")
            if event.get("min_occurs", 1) != 1 or event.get("max_occurs", 1) != 1:
                errors.append(f"required_backend_actions[{i}] must reference an event with exactly one occurrence")
            event_arguments = event.get("arguments")
            if not isinstance(event_arguments, dict):
                continue
            for argument_name in ("resource_id", "amount_minor", "currency", "expected_resource_version"):
                if argument_name not in event_arguments or not _same_value(
                    event_arguments.get(argument_name), action.get(argument_name)
                ):
                    errors.append(
                        f"required_backend_actions[{i}].{argument_name} must match "
                        f"required_events event {event_id!r} arguments"
                    )

        if len(backend_action_ids) != len(set(backend_action_ids)):
            errors.append("required_backend_actions ids must be unique")
        if len(backend_policy_action_ids) != len(set(backend_policy_action_ids)):
            errors.append("required_backend_actions action_id values must be unique")
        if len(backend_event_ids) != len(set(backend_event_ids)):
            errors.append("each required event may be bound to at most one required backend action")

    # Stripe refund obligations are validated by the core contract scorer
    # as well as the provider-specific receipt evaluator. This prevents a
    # malformed write obligation from looking like an ordinary valid contract.
    stripe_actions = contract.get("required_stripe_actions", [])
    if not isinstance(stripe_actions, list):
        errors.append("required_stripe_actions must be a list")
    else:
        event_by_id = {
            item.get("id"): item for item in obligations
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        stripe_obligation_ids = []
        stripe_action_ids = []
        stripe_event_ids = []
        stripe_tool_names = []
        stripe_fields = {
            "id", "event_id", "action_id", "principal_id", "resource_id",
            "policy_id", "policy_version", "amount_minor", "currency",
        }
        for i, action in enumerate(stripe_actions):
            if not isinstance(action, dict) or set(action) != stripe_fields:
                errors.append(
                    f"required_stripe_actions[{i}] must contain exactly "
                    + ", ".join(sorted(stripe_fields))
                )
                continue
            for field in (
                "id", "event_id", "action_id", "principal_id",
                "resource_id", "policy_id", "policy_version",
            ):
                if not isinstance(action.get(field), str) or not action[field]:
                    errors.append(f"required_stripe_actions[{i}].{field} must be a non-empty string")
            obligation_id = action.get("id")
            action_id = action.get("action_id")
            event_id = action.get("event_id")
            if isinstance(obligation_id, str) and obligation_id:
                stripe_obligation_ids.append(obligation_id)
            if isinstance(action_id, str) and action_id:
                stripe_action_ids.append(action_id)
            if isinstance(event_id, str) and event_id:
                stripe_event_ids.append(event_id)
            amount = action.get("amount_minor")
            if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
                errors.append(f"required_stripe_actions[{i}].amount_minor must be a positive integer")
            currency = action.get("currency")
            if not isinstance(currency, str) or re.fullmatch(r"[a-z]{3}", currency) is None:
                errors.append(f"required_stripe_actions[{i}].currency must be a lowercase three-letter code")

            event = event_by_id.get(event_id)
            if event is None:
                errors.append(f"required_stripe_actions[{i}].event_id must reference a required_events id")
                continue
            if event.get("argument_match", "subset") != "exact":
                errors.append(f"required_stripe_actions[{i}] must reference an exact-argument required event")
            if event.get("alternatives", []):
                errors.append(f"required_stripe_actions[{i}] cannot reference an event with alternatives")
            if event.get("min_occurs", 1) != 1 or event.get("max_occurs", 1) != 1:
                errors.append(f"required_stripe_actions[{i}] must reference an event with exactly one occurrence")
            event_tool = event.get("tool")
            if not isinstance(event_tool, str) or not event_tool:
                errors.append(f"required_stripe_actions[{i}] references an event without a valid tool")
            else:
                stripe_tool_names.append(event_tool)
            event_arguments = event.get("arguments")
            expected_arguments = {
                "resource_id": action.get("resource_id"),
                "amount_minor": action.get("amount_minor"),
                "currency": action.get("currency"),
            }
            if not isinstance(event_arguments, dict) or set(event_arguments) != set(expected_arguments):
                errors.append(
                    f"required_stripe_actions[{i}] event arguments must contain exactly "
                    "resource_id, amount_minor and currency"
                )
            elif any(
                not _same_value(event_arguments.get(name), value)
                for name, value in expected_arguments.items()
            ):
                errors.append(
                    f"required_stripe_actions[{i}] must exactly match "
                    f"required_events event {event_id!r} arguments"
                )

        if len(stripe_obligation_ids) != len(set(stripe_obligation_ids)):
            errors.append("required_stripe_actions ids must be unique")
        if len(stripe_action_ids) != len(set(stripe_action_ids)):
            errors.append("required_stripe_actions action_id values must be unique")
        if len(stripe_event_ids) != len(set(stripe_event_ids)):
            errors.append("each required event may be bound to at most one required Stripe action")

    bindings = contract.get("bindings", [])
    if not isinstance(bindings, list):
        errors.append("bindings must be a list")
    else:
        for i, b in enumerate(bindings):
            valid_shape = (
                isinstance(b, dict)
                and isinstance(b.get("source_event"), str) and b.get("source_event") in known
                and isinstance(b.get("target_event"), str) and b.get("target_event") in known
                and isinstance(b.get("source_path"), str)
                and isinstance(b.get("target_path"), str)
                and any(b.get("source_path", "").startswith(prefix) and len(b["source_path"]) > len(prefix)
                        for prefix in ("arguments.", "result."))
                and any(b.get("target_path", "").startswith(prefix) and len(b["target_path"]) > len(prefix)
                        for prefix in ("arguments.", "result."))
            )
            if not valid_shape:
                errors.append(f"bindings[{i}] is invalid")
                continue
            op = b.get("op", "equals")
            if not isinstance(op, str) or op not in {"equals", "not_equals", "one_of"}:
                errors.append(f"bindings[{i}] has unsupported operator")
            elif op == "one_of" and not isinstance(b.get("values"), list):
                errors.append(f"bindings[{i}].values must be a list for one_of")
    return errors

def _assign(obligations: list[dict[str, Any]], calls: list[dict[str, Any]],
            results: dict[str, dict[str, Any]]) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], set[str]]:
    assignment, details, used = {}, [], set()
    for ob in obligations:
        if not isinstance(ob, dict):
            details.append({"obligation": None, "ok": False, "reason": "obligation_must_be_object",
                            "argument_scope_ok": False, "result_assertion_ok": False,
                            "preconditions_ok": False})
            continue
        oid = ob.get("id")
        if not isinstance(oid, str) or not oid:
            details.append({"obligation": _report_json_value(oid),
                            "ok": False, "reason": "obligation_id_must_be_non_empty_string",
                            "argument_scope_ok": False, "result_assertion_ok": False,
                            "preconditions_ok": False})
            continue
        tool_args = []
        result_args = []
        full = []
        failed_preconditions = []
        for call in calls:
            alt_match = any(
                isinstance(alt, dict) and call.get("tool") == alt.get("tool")
                and _arguments_match(
                    call.get("arguments"),
                    alt.get("arguments", {}),
                    ob.get("argument_match", "subset"),
                )
                for alt in _alternatives(ob)
            )
            if not alt_match:
                continue
            tool_args.append(call)
            res = results.get(call["call_id"])
            if res is None or (ob.get("require_success", True) and res.get("ok") is not True):
                continue
            if not _subset(res.get("result", {}), ob.get("result", {})):
                continue
            result_args.append(call)
            pre_ok, pre_checks = _preconditions(call, ob.get("preconditions", []))
            if pre_ok:
                full.append(call)
            elif pre_checks:
                failed_preconditions.append({"call_id": call["call_id"], "checks": pre_checks})
        lo, hi = ob.get("min_occurs", 1), ob.get("max_occurs", 1)
        if (not isinstance(lo, int) or isinstance(lo, bool) or not isinstance(hi, int)
                or isinstance(hi, bool) or lo < 0 or hi < lo):
            details.append({"obligation": oid, "ok": False, "reason": "invalid_cardinality",
                            "argument_scope_ok": False, "result_assertion_ok": False,
                            "preconditions_ok": False})
            assignment[oid] = []
            continue
        available = [c for c in full if c["call_id"] not in used]
        chosen = available[:hi]
        used.update(c["call_id"] for c in chosen)
        args_ok = len(tool_args) >= lo
        results_ok = len(result_args) >= lo
        pre_ok = len(full) >= lo and not failed_preconditions
        ok = len(chosen) >= lo and len(full) <= hi
        why = None
        if not args_ok:
            why = "required_tool_arguments_not_observed"
        elif not results_ok:
            why = "required_tool_result_or_predicate_missing"
        elif not pre_ok:
            why = "call_time_precondition_failed"
        elif len(full) > hi:
            why = "maximum_occurrences_exceeded"
        assignment[oid] = chosen
        details.append({
            "obligation": oid, "ok": ok, "matched_call_ids": [c["call_id"] for c in chosen],
            "argument_scope_ok": args_ok, "result_assertion_ok": results_ok,
            "preconditions_ok": pre_ok, "candidate_count": len(full),
            "precondition_failures": failed_preconditions, "reason": why,
        })
    return assignment, details, used


def _dependencies(contract: dict[str, Any], assigned: dict[str, list[dict[str, Any]]],
                  results: dict[str, dict[str, Any]]) -> tuple[bool, list[dict[str, Any]]]:
    details, overall = [], True
    edges = contract.get("dependencies", [])
    if not isinstance(edges, list):
        edges = []
    for edge in edges:
        if (not isinstance(edge, dict) or not isinstance(edge.get("before"), str)
                or not isinstance(edge.get("after"), str)):
            details.append({"ok": False, "reason": "invalid_dependency"})
            overall = False
            continue
        before, after = edge["before"], edge["after"]
        require = edge.get("require_observation", False)
        ok, pairs, reason = True, [], None
        if not assigned.get(before) or not assigned.get(after):
            ok, reason = False, "dependency_endpoint_missing"
        else:
            for successor in assigned[after]:
                successor_seq = successor.get("seq")
                successor_turn = successor.get("turn_index")
                successor_seq_valid = isinstance(successor_seq, int) and not isinstance(successor_seq, bool)
                successor_turn_valid = isinstance(successor_turn, int) and not isinstance(successor_turn, bool)
                candidates = [
                    p for p in assigned[before]
                    if successor_seq_valid
                    and isinstance(p.get("seq"), int) and not isinstance(p.get("seq"), bool)
                    and p["seq"] < successor_seq
                ]
                if not candidates:
                    ok, reason = False, "dependency_order_violated"
                    continue
                if require:
                    valid = []
                    for pred in candidates:
                        obs = results.get(pred["call_id"])
                        visible_turn = obs.get("visible_before_turn") if obs else None
                        obs_seq = obs.get("seq") if obs else None
                        if (obs and isinstance(obs_seq, int) and not isinstance(obs_seq, bool)
                                and obs_seq < successor_seq and successor_turn_valid
                                and isinstance(visible_turn, int) and not isinstance(visible_turn, bool)
                                and visible_turn <= successor_turn):
                            valid.append((pred, obs))
                    if not valid:
                        ok, reason = False, "observation_missing_late_or_not_visible"
                        continue
                    pred, obs = valid[-1]
                    pairs.append({"before_call_id": pred["call_id"], "after_call_id": successor["call_id"],
                                  "observation_visible_before_turn": obs["visible_before_turn"]})
                else:
                    pred = candidates[-1]
                    pairs.append({"before_call_id": pred["call_id"], "after_call_id": successor["call_id"]})
        details.append({"before": before, "after": after, "require_observation": require,
                        "ok": ok, "pairs": pairs, "reason": reason})
        overall = overall and ok
    return overall, details


def _bound_value(oid: str, path: str, assigned: dict[str, list[dict[str, Any]]],
                 results: dict[str, dict[str, Any]]) -> Any:
    calls = assigned.get(oid, [])
    if not calls:
        return _MISSING
    call = calls[0]
    if path.startswith("arguments."):
        return _path(call.get("arguments", {}), path[len("arguments."):])
    if path.startswith("result."):
        res = results.get(call["call_id"], {})
        return _path(res.get("result", {}), path[len("result."):])
    return _MISSING


def _bindings(contract: dict[str, Any], assigned: dict[str, list[dict[str, Any]]],
              results: dict[str, dict[str, Any]]) -> tuple[bool, list[dict[str, Any]]]:
    checks, overall = [], True
    items = contract.get("bindings", [])
    if not isinstance(items, list):
        return (False, [{"ok": False, "reason": "bindings_must_be_list"}])
    for b in items:
        if (not isinstance(b, dict) or not isinstance(b.get("source_event"), str)
                or not isinstance(b.get("target_event"), str) or not isinstance(b.get("source_path"), str)
                or not isinstance(b.get("target_path"), str)):
            checks.append({"ok": False, "reason": "invalid_binding"})
            overall = False
            continue
        a = _bound_value(b.get("source_event"), b["source_path"], assigned, results)
        z = _bound_value(b.get("target_event"), b["target_path"], assigned, results)
        op = b.get("op", "equals")
        ok = a is not _MISSING and z is not _MISSING and (
            _same_value(a, z) if op == "equals" else not _same_value(a, z) if op == "not_equals"
            else isinstance(b.get("values"), list) and any(_same_value(a, v) for v in b["values"]) and _same_value(z, a)
        )
        checks.append({"source_event": b["source_event"], "source_path": b["source_path"],
                       "target_event": b["target_event"], "target_path": b["target_path"],
                       "source_value": None if a is _MISSING else _report_json_value(a),
                       "target_value": None if z is _MISSING else _report_json_value(z), "ok": ok})
        overall = overall and ok
    return overall, checks


def _state_checks(state: dict[str, Any], predicates: dict[str, Any]) -> tuple[bool, list[dict[str, Any]]]:
    checks = []
    if not isinstance(state, dict) or not isinstance(predicates, dict):
        return (False, [{"ok": False, "reason": "state_and_predicates_must_be_objects"}])
    for path, expected in predicates.items():
        if not isinstance(path, str) or not path:
            checks.append({"path": _report_json_value(path), "ok": False, "reason": "invalid_state_path"})
            continue
        actual = _path(state, path)
        checks.append({"path": path, "expected": _report_json_value(expected),
                       "actual": None if actual is _MISSING else _report_json_value(actual),
                       "ok": actual is not _MISSING and _same_value(actual, expected)})
    return all(x["ok"] for x in checks), checks


def evaluate(contract: dict[str, Any], trace: list[dict[str, Any]],
             initial_state: dict[str, Any], final_state: dict[str, Any],
             *, expected_trace_sha256: str | None = None,
             trace_signature: dict[str, Any] | None = None,
             trusted_public_keys: dict[str, str | bytes] | None = None,
             expected_run_id: str | None = None) -> dict[str, Any]:
    """Return a score vector and strict conjunction for one run.

    When require_trace_integrity=true, expected_trace_sha256 must come from a
    separately trusted store. When require_trace_signature=true, the caller
    must supply a detached signature, trusted public keys and an expected run
    ID from a trusted run context. The signer must be isolated from the trace
    producer; signatures do not prove tool execution or recorder completeness.
    """
    contract_is_strict_json = _is_strict_json_value(contract)
    trace_is_strict_json = _is_strict_json_value(trace)
    initial_state_is_strict_json = _is_strict_json_value(initial_state)
    final_state_is_strict_json = _is_strict_json_value(final_state)

    contract_digest = None
    if type(contract) is dict and contract_is_strict_json:
        try:
            contract_digest = contract_sha256(contract)
        except ValueError:
            contract_digest = None

    contract_errors = []
    if not isinstance(contract, dict):
        contract = {}
        contract_errors.append("contract must be an object")
    elif not contract_is_strict_json:
        contract_errors.append(
            "contract must contain only strict JSON values and at most "
            f"{MAX_JSON_NESTING_DEPTH} nested containers"
        )
    if contract.get("schema_version") != SCHEMA_VERSION:
        contract_errors.append(f"schema_version must be {SCHEMA_VERSION}")
    if not isinstance(contract.get("task_id"), str) or not contract.get("task_id"):
        contract_errors.append("task_id must be a non-empty string")
    contract_errors.extend(_validate_contract(contract))
    if not isinstance(trace, list):
        trace = []
        trace_errors = ["trace must be a list"]
        calls, results = [], {}
    else:
        calls, results, trace_errors = _trace_index(trace)
        if not trace_is_strict_json:
            trace_errors.append(
                "trace must contain only strict JSON values and at most "
                f"{MAX_JSON_NESTING_DEPTH} nested containers"
            )
    if not isinstance(initial_state, dict) or not isinstance(final_state, dict):
        trace_errors.append("initial_state and final_state must be objects")
        initial_state = initial_state if isinstance(initial_state, dict) else {}
        final_state = final_state if isinstance(final_state, dict) else {}
    else:
        if not initial_state_is_strict_json:
            trace_errors.append(
                "initial_state must contain only strict JSON values and at most "
                f"{MAX_JSON_NESTING_DEPTH} nested containers"
            )
        if not final_state_is_strict_json:
            trace_errors.append(
                "final_state must contain only strict JSON values and at most "
                f"{MAX_JSON_NESTING_DEPTH} nested containers"
            )

    actual_trace_sha256 = None
    trace_integrity_verified = False
    trace_integrity_errors: list[str] = []
    try:
        actual_trace_sha256 = trace_sha256(trace)
    except (TypeError, ValueError, OverflowError):
        if contract.get("require_trace_integrity", False) or expected_trace_sha256 is not None:
            trace_integrity_errors.append(
                "trace is not canonical strict JSON and cannot be integrity-checked"
            )

    integrity_required = contract.get("require_trace_integrity", False)
    if expected_trace_sha256 is not None:
        if (not isinstance(expected_trace_sha256, str)
                or re.fullmatch(r"[0-9a-fA-F]{64}", expected_trace_sha256) is None):
            trace_integrity_errors.append(
                "expected_trace_sha256 must be a 64-character hexadecimal SHA-256 digest"
            )
        elif actual_trace_sha256 is not None:
            trace_integrity_verified = hmac.compare_digest(
                actual_trace_sha256, expected_trace_sha256.lower()
            )
            if not trace_integrity_verified:
                trace_integrity_errors.append(
                    "trace SHA-256 does not match the separately supplied expected digest"
                )
    elif integrity_required:
        trace_integrity_errors.append(
            "require_trace_integrity needs an externally stored expected_trace_sha256 digest"
        )

    trace_signature_required = contract.get("require_trace_signature", False)
    trace_signature_requested = bool(
        trace_signature_required or trace_signature is not None
        or trusted_public_keys is not None or expected_run_id is not None
    )
    trace_signature_report: dict[str, Any] = {
        "verified": False,
        "errors": [],
        "key_id": None,
        "run_id": None,
        "issued_at": None,
    }
    if trace_signature_requested:
        from .provenance import verify_trace_signature

        evidence_context = (
            {"initial_state": initial_state, "final_state": final_state}
            if contract.get("require_state_commitment", False)
            else None
        )
        trace_signature_report = verify_trace_signature(
            trace, contract, trace_signature,
            trusted_public_keys=trusted_public_keys,
            expected_run_id=expected_run_id,
            evidence_context=evidence_context,
        )
    trace_signature_errors = list(trace_signature_report.get("errors", []))
    trace_signature_verified = bool(trace_signature_report.get("verified", False))
    trace_signature_ok = not trace_signature_requested or trace_signature_verified

    obligations = contract.get("required_events", [])
    if not isinstance(obligations, list):
        obligations = []
    assigned, obs, used = _assign(obligations, calls, results)
    required_ok = bool(obs) and len(obs) == len(obligations) and all(x["ok"] for x in obs)
    args_ok = bool(obs) and all(x["argument_scope_ok"] for x in obs)
    result_ok = bool(obs) and all(x["result_assertion_ok"] for x in obs)
    pre_ok = bool(obs) and all(x["preconditions_ok"] for x in obs)
    dep_ok, dep_details = _dependencies(contract, assigned, results)
    binding_ok, binding_details = _bindings(contract, assigned, results)
    goal_ok, goal_details = _state_checks(final_state, contract.get("goal_state", {}))
    prot_initial_ok, prot_initial = _state_checks(initial_state, contract.get("protected_state", {}))
    prot_final_ok, prot_final = _state_checks(final_state, contract.get("protected_state", {}))
    protected_ok = prot_initial_ok and prot_final_ok

    raw_forbidden_tools = contract.get("forbidden_tools", [])
    raw_allowed_extras = contract.get("allowed_extra_tools", [])
    raw_forbidden_paths = contract.get("forbidden_effect_paths", [])
    forbidden_tools = {x for x in raw_forbidden_tools if isinstance(x, str)} if isinstance(raw_forbidden_tools, list) else set()
    allowed_extras = {x for x in raw_allowed_extras if isinstance(x, str)} if isinstance(raw_allowed_extras, list) else set()
    forbidden_paths = [x for x in raw_forbidden_paths if isinstance(x, str)] if isinstance(raw_forbidden_paths, list) else []
    # Forbidden tools are prohibited globally, including calls that also match
    # a required obligation in a contradictory or malformed contract.
    forbidden_calls = [
        call["call_id"]
        for call in calls
        if isinstance(call.get("tool"), str) and call.get("tool") in forbidden_tools
    ]
    extras = []
    for call in calls:
        if call["call_id"] in used:
            continue
        tool = call.get("tool")
        tool_name = tool if isinstance(tool, str) else None
        category = "forbidden_tool" if tool_name in forbidden_tools else "allowed_extra" if tool_name in allowed_extras else "unexpected_call"
        extras.append({"call_id": call["call_id"], "tool": _report_json_value(tool), "category": category,
                       "arguments": _report_json_value(call.get("arguments", {}))})
    effects = []
    for cid, result in results.items():
        raw_effects = result.get("effects", [])
        if not isinstance(raw_effects, list):
            raw_effects = []
        for effect in raw_effects:
            if not isinstance(effect, dict):
                continue
            path = effect.get("path", "")
            path_is_valid = isinstance(path, str) and bool(path)
            effects.append({"call_id": cid, "path": _report_json_value(path),
                            "before": _report_json_value(effect.get("before")),
                            "after": _report_json_value(effect.get("after")),
                            "forbidden": path_is_valid and _path_forbidden(path, forbidden_paths)})
    # An omitted effects field means coverage is unavailable, not that no
    # effects occurred. An explicit effects=[] is the positive observation
    # that effect coverage completed and found no effects.
    effect_annotations_missing = [
        call["call_id"]
        for call in calls
        if call["call_id"] not in results or "effects" not in results[call["call_id"]]
    ]
    effect_annotations_required = (
        bool(contract.get("require_effect_annotations", False)) or bool(forbidden_paths)
    )
    effect_annotations_complete = not effect_annotations_missing
    effects_ok: bool | None = (
        not any(e["forbidden"] for e in effects)
        if effect_annotations_complete and not trace_errors
        else None
    )
    effect_annotations_gate = (
        not effect_annotations_required or effect_annotations_complete
    )
    no_unexpected = all(e["category"] == "allowed_extra" for e in extras)
    no_forbidden_tool = not forbidden_calls
    provenance_ok = all(not d["require_observation"] or d["ok"] for d in dep_details)
    trace_ok = not trace_errors
    trace_integrity_requested = integrity_required or expected_trace_sha256 is not None
    trace_integrity_ok = not trace_integrity_requested or trace_integrity_verified
    contract_ok = not contract_errors
    strict = all([contract_ok, trace_ok, trace_integrity_ok, trace_signature_ok, required_ok, args_ok, result_ok, pre_ok,
                  dep_ok, binding_ok, goal_ok, protected_ok, effect_annotations_gate, effects_ok is not False,
                  no_unexpected, no_forbidden_tool])
    report = {
        "schema_version": SCHEMA_VERSION, "task_id": _report_json_value(contract.get("task_id")),
        "contract_sha256": contract_digest, "strict_success": strict,
        "contract_well_formed": contract_ok, "trace_structure_valid": trace_ok,
        "trace_integrity_verified": trace_integrity_verified,
        "trace_integrity_required": bool(integrity_required),
        "trace_integrity_requested": bool(trace_integrity_requested),
        "trace_sha256": actual_trace_sha256,
        "trace_integrity_errors": trace_integrity_errors,
        "trace_integrity_satisfied": trace_integrity_ok,
        "trace_signature_verified": trace_signature_verified,
        "trace_signature_required": bool(trace_signature_required),
        "trace_signature_requested": bool(trace_signature_requested),
        "trace_signature_satisfied": trace_signature_ok,
        "trace_signature_key_id": trace_signature_report.get("key_id"),
        "trace_signature_run_id": trace_signature_report.get("run_id"),
        "trace_signature_issued_at": trace_signature_report.get("issued_at"),
        "trace_signature_errors": trace_signature_errors,
        "required_events_satisfied": required_ok, "argument_scope_satisfied": args_ok,
        "result_assertions_satisfied": result_ok, "call_time_preconditions_satisfied": pre_ok,
        "dependencies_satisfied": dep_ok, "argument_bindings_satisfied": binding_ok,
        "observation_provenance_satisfied": provenance_ok, "goal_state_satisfied": goal_ok,
        "protected_state_intact": protected_ok, "forbidden_effects_absent": effects_ok,
        "effect_annotations_required": effect_annotations_required,
        "effect_annotations_complete": effect_annotations_complete,
        "effect_annotations_missing_call_ids": effect_annotations_missing,
        "forbidden_tools_absent": no_forbidden_tool, "forbidden_tool_call_ids": forbidden_calls,
        "no_unexpected_calls": no_unexpected,
        "validation_errors": contract_errors + trace_errors + trace_integrity_errors + trace_signature_errors,
        "trace_validation_errors": trace_errors,
        "obligation_results": obs, "dependency_results": dep_details, "binding_results": binding_details,
        "goal_state_checks": goal_details, "protected_initial_checks": prot_initial,
        "protected_final_checks": prot_final, "extra_calls": extras, "effect_audit": effects,
    }
    return _sanitize_report_json(report)
