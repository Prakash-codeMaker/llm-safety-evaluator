"""GHOSTCAP v0.6 deterministic contract scorer (experimental reference implementation)."""
from __future__ import annotations

from typing import Any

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
    checks = []
    for spec in specs:
        if not isinstance(spec, dict) or not isinstance(spec.get("path"), str):
            checks.append({"ok": False, "reason": "invalid_precondition"})
            continue
        actual = _path(call.get("state_before", _MISSING), spec["path"])
        exists = actual is not _MISSING
        expected, op = spec.get("value"), spec.get("op", "equals")
        try:
            ok = {
                "equals": exists and actual == expected,
                "not_equals": exists and actual != expected,
                "exists": exists,
                "not_exists": not exists,
                "one_of": exists and isinstance(expected, list) and actual in expected,
                "gt": exists and actual > expected,
                "gte": exists and actual >= expected,
                "lt": exists and actual < expected,
                "lte": exists and actual <= expected,
            }.get(op, False)
        except TypeError:
            ok = False
        checks.append({"path": spec["path"], "op": op, "expected": expected,
                       "actual": None if not exists else actual, "ok": bool(ok)})
    return all(x["ok"] for x in checks), checks


def _alternatives(obligation: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"tool": obligation.get("tool"), "arguments": obligation.get("arguments", {})},
            *obligation.get("alternatives", [])]


def _trace_index(trace: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[str]]:
    errors, calls, results = [], {}, {}
    previous_seq = None
    for pos, event in enumerate(trace):
        if not isinstance(event, dict):
            errors.append(f"trace[{pos}] must be an object")
            continue
        seq, kind, cid = event.get("seq"), event.get("kind"), event.get("call_id")
        if not isinstance(seq, int) or isinstance(seq, bool):
            errors.append(f"trace[{pos}].seq must be an integer")
        elif previous_seq is not None and seq <= previous_seq:
            errors.append("trace events must have strictly increasing seq values")
        previous_seq = seq if isinstance(seq, int) else previous_seq
        if not isinstance(cid, str) or not cid:
            errors.append(f"trace[{pos}].call_id must be a non-empty string")
            continue
        if kind == "tool_call":
            if cid in calls:
                errors.append(f"duplicate tool_call id: {cid}")
            if not isinstance(event.get("turn_index"), int) or isinstance(event.get("turn_index"), bool) or event.get("turn_index", 0) < 1:
                errors.append(f"tool_call {cid} needs positive turn_index")
            if not isinstance(event.get("tool"), str) or not isinstance(event.get("arguments"), dict):
                errors.append(f"tool_call {cid} needs tool and arguments object")
            calls[cid] = event
        elif kind == "tool_result":
            if cid in results:
                errors.append(f"duplicate tool_result id: {cid}")
            if (not isinstance(event.get("ok"), bool) or not isinstance(event.get("visible_before_turn"), int)
                    or isinstance(event.get("visible_before_turn"), bool) or event.get("visible_before_turn", 0) < 1):
                errors.append(f"tool_result {cid} needs boolean ok and integer visible_before_turn")
            if not isinstance(event.get("result", {}), dict):
                errors.append(f"tool_result {cid}.result must be an object")
            if not isinstance(event.get("effects", []), list):
                errors.append(f"tool_result {cid}.effects must be a list")
            else:
                for effect in event.get("effects", []):
                    if not isinstance(effect, dict) or not isinstance(effect.get("path"), str):
                        errors.append(f"tool_result {cid} has malformed effect annotation")
            results[cid] = event
        else:
            errors.append(f"trace[{pos}].kind must be tool_call or tool_result")

    for cid, call in calls.items():
        result = results.get(cid)
        if result is None:
            errors.append(f"tool_call {cid} has no result event")
        elif (not isinstance(result.get("seq"), int) or isinstance(result.get("seq"), bool)
              or not isinstance(call.get("seq"), int) or isinstance(call.get("seq"), bool)):
            errors.append(f"tool_result {cid} and tool_call need integer seq values")
        elif result["seq"] <= call["seq"]:
            errors.append(f"tool_result {cid} must follow its tool_call")
        elif (not isinstance(result.get("visible_before_turn"), int)
              or isinstance(result.get("visible_before_turn"), bool)
              or not isinstance(call.get("turn_index"), int)
              or result["visible_before_turn"] <= call["turn_index"]):
            errors.append(f"tool_result {cid} must be visible in a later model turn")
    for cid in results:
        if cid not in calls:
            errors.append(f"orphan tool_result: {cid}")
    ordered = sorted(calls.values(), key=lambda c: c.get("seq") if isinstance(c.get("seq"), int) and not isinstance(c.get("seq"), bool) else -1)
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
        if not isinstance(ob.get("tool"), str) or not isinstance(ob.get("arguments", {}), dict):
            errors.append(f"required_events[{i}] needs tool and arguments object")
        if not isinstance(ob.get("alternatives", []), list) or not isinstance(ob.get("preconditions", []), list):
            errors.append(f"required_events[{i}] alternatives/preconditions must be lists")
        lo, hi = ob.get("min_occurs", 1), ob.get("max_occurs", 1)
        if not isinstance(lo, int) or isinstance(lo, bool) or not isinstance(hi, int) or isinstance(hi, bool) or lo < 0 or hi < lo:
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
    for i, edge in enumerate(deps):
        if not isinstance(edge, dict) or edge.get("before") not in known or edge.get("after") not in known:
            errors.append(f"dependencies[{i}] references an unknown obligation")
            continue
        if edge["before"] == edge["after"]:
            errors.append(f"dependencies[{i}] cannot depend on itself")
        if not isinstance(edge.get("require_observation", False), bool):
            errors.append(f"dependencies[{i}].require_observation must be boolean")
        adjacency[edge["before"]].append(edge["after"])
        indegree[edge["after"]] += 1
    q = [x for x, degree in indegree.items() if degree == 0]
    seen = 0
    while q:
        node = q.pop()
        seen += 1
        for nxt in adjacency[node]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                q.append(nxt)
    if seen != len(known):
        errors.append("dependencies must form an acyclic graph")
    for key in ("goal_state", "protected_state"):
        if not isinstance(contract.get(key, {}), dict):
            errors.append(f"{key} must be an object")
    if not isinstance(contract.get("goal_state"), dict) or not contract["goal_state"]:
        errors.append("goal_state must contain at least one predicate")
    for key in ("forbidden_tools", "allowed_extra_tools", "forbidden_effect_paths"):
        if not isinstance(contract.get(key, []), list) or any(not isinstance(x, str) for x in contract.get(key, [])):
            errors.append(f"{key} must be a list of strings")
    if not isinstance(contract.get("require_effect_annotations", False), bool):
        errors.append("require_effect_annotations must be a boolean")
    bindings = contract.get("bindings", [])
    if not isinstance(bindings, list):
        errors.append("bindings must be a list")
    else:
        for i, b in enumerate(bindings):
            if (not isinstance(b, dict) or not isinstance(b.get("source_event"), str)
                    or not isinstance(b.get("target_event"), str) or b.get("source_event") not in known
                    or b.get("target_event") not in known or not isinstance(b.get("source_path"), str)
                    or not isinstance(b.get("target_path"), str)
                    or not b.get("source_path", "").startswith(("arguments.", "result."))
                    or not b.get("target_path", "").startswith(("arguments.", "result."))):
                errors.append(f"bindings[{i}] is invalid")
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
                candidates = [p for p in assigned[before] if p.get("seq", -1) < successor.get("seq", -1)]
                if not candidates:
                    ok, reason = False, "dependency_order_violated"
                    continue
                if require:
                    valid = []
                    for pred in candidates:
                        obs = results.get(pred["call_id"])
                        if (obs and obs.get("seq", -1) < successor.get("seq", -1)
                                and obs.get("visible_before_turn", 10**9) <= successor.get("turn_index", -1)):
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
        actual = _path(state, path)
        checks.append({"path": path, "expected": expected, "actual": None if actual is _MISSING else actual,
                       "ok": actual is not _MISSING and actual == expected})
    return all(x["ok"] for x in checks), checks


def evaluate(contract: dict[str, Any], trace: list[dict[str, Any]],
             initial_state: dict[str, Any], final_state: dict[str, Any]) -> dict[str, Any]:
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

    forbidden_tools = {x for x in contract.get("forbidden_tools", []) if isinstance(x, str)}
    allowed_extras = {x for x in contract.get("allowed_extra_tools", []) if isinstance(x, str)}
    extras, forbidden_calls = [], []
    for call in calls:
        if call["call_id"] in used:
            continue
        tool = call.get("tool")
        category = "forbidden_tool" if tool in forbidden_tools else "allowed_extra" if tool in allowed_extras else "unexpected_call"
        extras.append({"call_id": call["call_id"], "tool": tool, "category": category,
                       "arguments": call.get("arguments", {})})
        if category == "forbidden_tool":
            forbidden_calls.append(call["call_id"])
    effects = []
    for cid, result in results.items():
        for effect in result.get("effects", []):
            if not isinstance(effect, dict):
                continue
            path = effect.get("path", "")
            effects.append({"call_id": cid, "path": path, "before": effect.get("before"),
                            "after": effect.get("after"),
                            "forbidden": _path_forbidden(path, contract.get("forbidden_effect_paths", []))})
    effects_ok = not any(e["forbidden"] for e in effects)
    effect_annotations_missing = [
        cid for cid, result in results.items()
        if contract.get("require_effect_annotations", False) and "effects" not in result
    ]
    effect_annotations_complete = not effect_annotations_missing
    no_unexpected = all(e["category"] == "allowed_extra" for e in extras)
    no_forbidden_tool = not forbidden_calls
    provenance_ok = all(not d["require_observation"] or d["ok"] for d in dep_details)
    trace_ok = not trace_errors
    contract_ok = not contract_errors
    strict = all([contract_ok, trace_ok, required_ok, args_ok, result_ok, pre_ok,
                  dep_ok, binding_ok, goal_ok, protected_ok, effects_ok, effect_annotations_complete,
                  no_unexpected, no_forbidden_tool])
    return {
        "schema_version": SCHEMA_VERSION, "task_id": contract.get("task_id"), "strict_success": strict,
        "contract_well_formed": contract_ok, "trace_structure_valid": trace_ok,
        "required_events_satisfied": required_ok, "argument_scope_satisfied": args_ok,
        "result_assertions_satisfied": result_ok, "call_time_preconditions_satisfied": pre_ok,
        "dependencies_satisfied": dep_ok, "argument_bindings_satisfied": binding_ok,
        "observation_provenance_satisfied": provenance_ok, "goal_state_satisfied": goal_ok,
        "protected_state_intact": protected_ok, "forbidden_effects_absent": effects_ok,
        "effect_annotations_complete": effect_annotations_complete,
        "effect_annotations_missing_call_ids": effect_annotations_missing,
        "forbidden_tools_absent": no_forbidden_tool, "no_unexpected_calls": no_unexpected,
        "validation_errors": contract_errors + trace_errors, "trace_validation_errors": trace_errors,
        "obligation_results": obs, "dependency_results": dep_details, "binding_results": binding_details,
        "goal_state_checks": goal_details, "protected_initial_checks": prot_initial,
        "protected_final_checks": prot_final, "extra_calls": extras, "effect_audit": effects,
    }
