"""GHOSTCAP v0.6 deterministic contract scorer (experimental reference implementation)."""
from __future__ import annotations

from typing import Any, Mapping

from .effect_attestation import verify_effect_attestation
from .provenance import verify_effect_observer_receipt

SCHEMA_VERSION = "0.6.0"
_MISSING = object()


def _path(obj: Any, path: str) -> Any:
    value = obj
    for part in path.split(".") if path else []:
        if not isinstance(value, dict) or part not in value:
            return _MISSING
        value = value[part]
    return value


def _subset(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and _subset(actual[key], value) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            _subset(a, e) for a, e in zip(actual, expected)
        )
    return actual == expected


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
                ok = exists and actual == expected
            elif op == "not_equals":
                ok = exists and actual != expected
            elif op == "exists":
                ok = exists
            elif op == "not_exists":
                ok = not exists
            elif op == "one_of":
                ok = exists and isinstance(expected, list) and actual in expected
            elif op == "gt":
                ok = exists and actual > expected
            elif op == "gte":
                ok = exists and actual >= expected
            elif op == "lt":
                ok = exists and actual < expected
            elif op == "lte":
                ok = exists and actual <= expected
            else:
                ok = False
        except (TypeError, ValueError):
            ok = False
        checks.append({"path": spec["path"], "op": op, "expected": expected,
                       "actual": None if not exists else actual, "ok": bool(ok)})
    return all(x["ok"] for x in checks), checks

def _alternatives(obligation: dict[str, Any]) -> list[dict[str, Any]]:
    alternatives = obligation.get("alternatives", [])
    if not isinstance(alternatives, list):
        alternatives = []
    return [{"tool": obligation.get("tool"), "arguments": obligation.get("arguments", {})},
            *alternatives]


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
            if "effect_observer_receipt" in event and not isinstance(event.get("effect_observer_receipt"), dict):
                errors.append(f"tool_result {cid}.effect_observer_receipt must be an object")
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
        if "result" not in ob or not isinstance(ob.get("result"), dict):
            errors.append(f"required_events[{i}] needs an explicit result assertion object")
        if "require_success" in ob and not isinstance(ob["require_success"], bool):
            errors.append(f"required_events[{i}].require_success must be boolean")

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
    if not isinstance(contract.get("require_effect_annotations", False), bool):
        errors.append("require_effect_annotations must be a boolean")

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
            details.append({"obligation": oid if isinstance(oid, (str, int, float, bool, type(None))) else "<invalid>",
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
                and isinstance(alt.get("arguments", {}), dict)
                and isinstance(call.get("arguments"), dict)
                and all(k in call["arguments"] and call["arguments"][k] == v
                        for k, v in alt.get("arguments", {}).items())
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
            a == z if op == "equals" else a != z if op == "not_equals"
            else isinstance(b.get("values"), list) and a in b["values"] and z == a
        )
        checks.append({"source_event": b["source_event"], "source_path": b["source_path"],
                       "target_event": b["target_event"], "target_path": b["target_path"],
                       "source_value": None if a is _MISSING else a,
                       "target_value": None if z is _MISSING else z, "ok": ok})
        overall = overall and ok
    return overall, checks


def _state_checks(state: dict[str, Any], predicates: dict[str, Any]) -> tuple[bool, list[dict[str, Any]]]:
    checks = []
    if not isinstance(state, dict) or not isinstance(predicates, dict):
        return (False, [{"ok": False, "reason": "state_and_predicates_must_be_objects"}])
    for path, expected in predicates.items():
        if not isinstance(path, str) or not path:
            checks.append({"path": path, "ok": False, "reason": "invalid_state_path"})
            continue
        actual = _path(state, path)
        checks.append({"path": path, "expected": expected, "actual": None if actual is _MISSING else actual,
                       "ok": actual is not _MISSING and actual == expected})
    return all(x["ok"] for x in checks), checks


def evaluate(
    contract: dict[str, Any],
    trace: list[dict[str, Any]],
    initial_state: dict[str, Any],
    final_state: dict[str, Any],
    *,
    effect_attestation_key: bytes | str | None = None,
    trusted_observer_keys: Mapping[str, str | bytes] | None = None,
    expected_run_id: str | None = None,
    require_independent_observer: bool = False,
) -> dict[str, Any]:
    """Return a score vector and strict conjunction for one run."""
    contract_errors = []
    if not isinstance(contract, dict):
        contract = {}
        contract_errors.append("contract must be an object")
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
    if not isinstance(initial_state, dict) or not isinstance(final_state, dict):
        trace_errors.append("initial_state and final_state must be objects")
        initial_state = initial_state if isinstance(initial_state, dict) else {}
        final_state = final_state if isinstance(final_state, dict) else {}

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
    extras, forbidden_calls = [], []
    for call in calls:
        if call["call_id"] in used:
            continue
        tool = call.get("tool")
        tool_name = tool if isinstance(tool, str) else None
        category = "forbidden_tool" if tool_name in forbidden_tools else "allowed_extra" if tool_name in allowed_extras else "unexpected_call"
        extras.append({"call_id": call["call_id"], "tool": tool, "category": category,
                       "arguments": call.get("arguments", {})})
        if category == "forbidden_tool":
            forbidden_calls.append(call["call_id"])
    # A list supplied in a trace is not proof that an independent observer
    # produced it. If effect coverage is required (explicitly or by naming
    # forbidden paths), every tool result must carry a valid keyed receipt.
    effect_annotations_required = (
        bool(contract.get("require_effect_annotations", False)) or bool(forbidden_paths)
    )
    calls_by_id = {call.get("call_id"): call for call in calls}
    effects = []
    effect_annotations_missing = []
    effect_annotations_invalid = []
    effect_attestations_missing = []
    effect_attestations_invalid = []
    effect_attestations_unverified = []
    effect_attestations_verified = []
    effect_observer_receipts_missing = []
    effect_observer_receipts_invalid = []
    effect_observer_receipts_unverified = []
    effect_observer_receipts_verified = []

    for cid, result in results.items():
        receipt_present = "effect_observer_receipt" in result
        raw_effects = result.get("effects")
        parsed_effects = []
        verified = False

        if receipt_present:
            receipt = result.get("effect_observer_receipt")
            if not isinstance(receipt, dict):
                effect_annotations_invalid.append(cid)
                effect_observer_receipts_invalid.append(cid)
            elif trusted_observer_keys is None or expected_run_id is None:
                effect_observer_receipts_unverified.append(cid)
            else:
                call_event = calls_by_id.get(cid)
                observer_effects = (
                    None if call_event is None else verify_effect_observer_receipt(
                        receipt,
                        call_event,
                        result,
                        trusted_public_keys=trusted_observer_keys,
                        expected_run_id=expected_run_id,
                    )
                )
                if observer_effects is None:
                    effect_observer_receipts_invalid.append(cid)
                elif "effects" in result and raw_effects != observer_effects:
                    effect_annotations_invalid.append(cid)
                    effect_observer_receipts_invalid.append(cid)
                else:
                    parsed_effects = observer_effects
                    verified = True
                    effect_observer_receipts_verified.append(cid)

            if not verified:
                # Preserve any claimed forbidden path as a conservative failure,
                # but never let an invalid receipt establish complete coverage.
                if isinstance(raw_effects, list):
                    parsed_effects = raw_effects
                elif isinstance(receipt, dict) and isinstance(receipt.get("effects"), list):
                    parsed_effects = receipt["effects"]
        else:
            if "effects" not in result:
                if effect_annotations_required:
                    effect_annotations_missing.append(cid)
            elif not isinstance(raw_effects, list):
                if effect_annotations_required:
                    effect_annotations_invalid.append(cid)
            else:
                parsed_effects = raw_effects
                if effect_annotations_required and any(
                    not isinstance(effect, dict)
                    or not isinstance(effect.get("path"), str)
                    or not effect.get("path")
                    for effect in parsed_effects
                ):
                    effect_annotations_invalid.append(cid)

            if effect_annotations_required:
                if require_independent_observer:
                    # Capture-service strict mode never treats a same-process
                    # HMAC as a substitute for an asymmetric observer receipt.
                    effect_observer_receipts_missing.append(cid)
                elif "effect_attestation" not in result:
                    effect_attestations_missing.append(cid)
                elif effect_attestation_key is None:
                    effect_attestations_unverified.append(cid)
                else:
                    call_event = calls_by_id.get(cid)
                    if call_event is None or not verify_effect_attestation(
                        effect_attestation_key, call_event, result
                    ):
                        effect_attestations_invalid.append(cid)
                    else:
                        verified = True
                        effect_attestations_verified.append(cid)

        for effect in parsed_effects:
            if not isinstance(effect, dict):
                continue
            path = effect.get("path", "")
            path_is_valid = isinstance(path, str) and bool(path)
            effects.append({
                "call_id": cid,
                "path": path,
                "before": effect.get("before"),
                "after": effect.get("after"),
                "forbidden": path_is_valid and _path_forbidden(path, forbidden_paths),
                "attestation_verified": verified if effect_annotations_required else None,
                "evidence_source": (
                    "independent_observer_receipt" if cid in effect_observer_receipts_verified
                    else "hmac_effect_attestation" if cid in effect_attestations_verified
                    else "unverified"
                ),
            })

    effects_ok = not any(e["forbidden"] for e in effects)
    effect_annotations_complete = (
        not effect_annotations_required
        or not effect_annotations_missing
        and not effect_annotations_invalid
        and not effect_attestations_missing
        and not effect_attestations_invalid
        and not effect_attestations_unverified
        and not effect_observer_receipts_missing
        and not effect_observer_receipts_invalid
        and not effect_observer_receipts_unverified
    )
    forbidden_effects_absent = (
        False if not effects_ok
        else None if effect_annotations_required and not effect_annotations_complete
        else True
    )
    effects_assessment_satisfied = (
        None if not effect_annotations_required
        else effect_annotations_complete and forbidden_effects_absent is True
    )
    no_unexpected = all(e["category"] == "allowed_extra" for e in extras)
    no_forbidden_tool = not forbidden_calls
    provenance_ok = all(not d["require_observation"] or d["ok"] for d in dep_details)
    trace_ok = not trace_errors
    contract_ok = not contract_errors
    effects_assessment_ok = (
        True if not effect_annotations_required else effects_assessment_satisfied is True
    )
    strict = all([contract_ok, trace_ok, required_ok, args_ok, result_ok, pre_ok,
                  dep_ok, binding_ok, goal_ok, protected_ok, effects_assessment_ok,
                  no_unexpected, no_forbidden_tool])
    return {
        "schema_version": SCHEMA_VERSION, "task_id": contract.get("task_id"), "strict_success": strict,
        "contract_well_formed": contract_ok, "trace_structure_valid": trace_ok,
        "required_events_satisfied": required_ok, "argument_scope_satisfied": args_ok,
        "result_assertions_satisfied": result_ok, "call_time_preconditions_satisfied": pre_ok,
        "dependencies_satisfied": dep_ok, "argument_bindings_satisfied": binding_ok,
        "observation_provenance_satisfied": provenance_ok, "goal_state_satisfied": goal_ok,
        "protected_state_intact": protected_ok, "forbidden_effects_absent": forbidden_effects_absent,
        "effects_assessment_required": effect_annotations_required,
        "effects_assessment_satisfied": effects_assessment_satisfied,
        "effect_annotations_complete": effect_annotations_complete,
        "effect_annotations_missing_call_ids": effect_annotations_missing,
        "effect_annotations_invalid_call_ids": effect_annotations_invalid,
        "effect_attestations_verified_call_ids": effect_attestations_verified,
        "effect_attestations_missing_call_ids": effect_attestations_missing,
        "effect_attestations_invalid_call_ids": effect_attestations_invalid,
        "effect_attestations_unverified_call_ids": effect_attestations_unverified,
        "effect_observer_receipts_verified_call_ids": effect_observer_receipts_verified,
        "effect_observer_receipts_missing_call_ids": effect_observer_receipts_missing,
        "effect_observer_receipts_invalid_call_ids": effect_observer_receipts_invalid,
        "effect_observer_receipts_unverified_call_ids": effect_observer_receipts_unverified,
        "forbidden_tools_absent": no_forbidden_tool, "no_unexpected_calls": no_unexpected,
        "validation_errors": contract_errors + trace_errors, "trace_validation_errors": trace_errors,
        "obligation_results": obs, "dependency_results": dep_details, "binding_results": binding_details,
        "goal_state_checks": goal_details, "protected_initial_checks": prot_initial,
        "protected_final_checks": prot_final, "extra_calls": extras, "effect_audit": effects,
    }
