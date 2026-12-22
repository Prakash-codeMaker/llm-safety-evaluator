"""Contract-based pre-execution guard for local Python function tools."""
from __future__ import annotations

import asyncio
import inspect
import json
import math
from collections.abc import Callable, Mapping
from copy import deepcopy
from functools import wraps
from typing import Any

from .scorer import _MISSING, _arguments_match, _path, _path_forbidden, _preconditions, _same_value, _subset, _validate_contract


def _strict(value: Any) -> Any:
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("non-finite JSON number")
        return value
    if type(value) is list:
        return [_strict(item) for item in value]
    if type(value) is dict:
        if any(type(key) is not str for key in value):
            raise TypeError("JSON object keys must be strings")
        return {key: _strict(item) for key, item in value.items()}
    raise TypeError(f"unsupported JSON value: {type(value).__name__}")


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, str):
        raise TypeError("ToolContext.tool_arguments must be JSON text")
    value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    value = _strict(value)
    if type(value) is not dict:
        raise TypeError("tool arguments must be a JSON object")
    return value


def _paths_overlap(left: str, right: str) -> bool:
    """Return true when two concrete/wildcard paths could refer to overlapping state."""
    left_prefix = left[:-2] if left.endswith(".*") else left
    right_prefix = right[:-2] if right.endswith(".*") else right
    return (
        left_prefix == right_prefix
        or left_prefix.startswith(right_prefix + ".")
        or right_prefix.startswith(left_prefix + ".")
    )


def _result_object(value: Any) -> dict[str, Any] | None:
    if isinstance(value, Mapping):
        candidate = dict(value)
    else:
        dump = getattr(value, "model_dump", None)
        if not callable(dump):
            return None
        try:
            candidate = dump(mode="json")
        except TypeError:
            candidate = dump()
    candidate = _strict(candidate)
    return candidate if type(candidate) is dict else None


class PreExecutionGuard:
    """Guard wrapped FunctionTools before calling their underlying functions.

    Use a distinct instance per run, wrap every actionable local tool, pass an
    authoritative state snapshot when the contract requires it, and declare
    complete tool-effect footprints for protected/forbidden state contracts.
    """

    def __init__(
        self,
        contract: dict[str, Any],
        *,
        state_snapshot: Callable[[], Any] | None = None,
        tool_effect_paths: Mapping[str, list[str] | tuple[str, ...]] | None = None,
        result_success: Callable[[Any], Any] | None = None,
    ) -> None:
        if type(contract) is not dict:
            raise ValueError("contract must be a JSON object")
        errors = _validate_contract(contract)
        if errors:
            raise ValueError("invalid GHOSTCAP contract: " + "; ".join(errors))
        self.contract = _strict(deepcopy(contract))
        self._snapshot_callback = state_snapshot
        self._result_success = result_success or (
            lambda result: isinstance(result, dict) and result.get("success") is True
        )
        self._lock = asyncio.Lock()
        self._used_call_ids: set[str] = set()
        self._observed_call_ids: set[str] = set()
        self._matched = {ob["id"]: [] for ob in self.contract["required_events"]}
        self._decisions: list[dict[str, Any]] = []
        self._effect_paths: dict[str, tuple[str, ...]] = {}
        for name, paths in (tool_effect_paths or {}).items():
            if not isinstance(name, str) or not name:
                raise ValueError("effect-path tool names must be non-empty strings")
            if not isinstance(paths, (list, tuple)) or any(
                not isinstance(path, str) or not path for path in paths
            ):
                raise ValueError(f"invalid effect paths for {name!r}")
            self._effect_paths[name] = tuple(paths)

        expected_tools = set(self.contract.get("allowed_extra_tools", []))
        for obligation in self.contract["required_events"]:
            expected_tools.add(obligation["tool"])
            expected_tools.update(alt["tool"] for alt in obligation.get("alternatives", []))
        needs_footprints = bool(
            self.contract.get("forbidden_effect_paths") or self.contract.get("protected_state")
        )
        missing = sorted(name for name in expected_tools if name not in self._effect_paths)
        if needs_footprints and missing:
            raise ValueError("missing trusted tool_effect_paths for: " + ", ".join(missing))
        needs_snapshot = bool(self.contract.get("protected_state")) or any(
            ob.get("preconditions") for ob in self.contract["required_events"]
        )
        if needs_snapshot and state_snapshot is None:
            raise ValueError("state_snapshot is required by this contract")

    @property
    def decisions(self) -> list[dict[str, Any]]:
        return deepcopy(self._decisions)

    def summary(self) -> dict[str, Any]:
        decisions = self.decisions
        return {
            "attempts": len(decisions),
            "blocked": sum(bool(item["blocked"]) for item in decisions),
            "executed": sum(bool(item["executed"]) for item in decisions),
            "matched_obligations": sum(item.get("result_matched") is True for item in decisions),
            "decisions": decisions,
        }

    def assert_tools_guarded(self, tools: Any) -> None:
        """Fail closed unless every supplied local SDK FunctionTool uses this guard.

        Call immediately after constructing an Agent and again after tool-list
        changes. Remote/MCP/hosted tools are not accepted by this local guard;
        they require their own enforcement adapter.
        """
        if isinstance(tools, (str, bytes)):
            raise TypeError("tools must be an iterable of SDK tool objects")
        try:
            tool_list = list(tools)
        except TypeError as exc:
            raise TypeError("tools must be an iterable of SDK tool objects") from exc
        if not tool_list:
            raise ValueError("at least one guarded SDK FunctionTool is required")

        missing: list[str] = []
        for tool in tool_list:
            name = getattr(tool, "name", None)
            display_name = name if isinstance(name, str) and name else type(tool).__name__
            wrapped_callable = None
            try:
                wrapped_callable = getattr(tool, "__wrapped__", None)
            except (AttributeError, TypeError):
                wrapped_callable = None
            if wrapped_callable is None:
                invoker = getattr(tool, "on_invoke_tool", None)
                get_wrapped = getattr(invoker, "_get_wrapped_callable", None)
                if callable(get_wrapped):
                    try:
                        wrapped_callable = get_wrapped()
                    except Exception:
                        wrapped_callable = None
            if (
                not isinstance(name, str)
                or not name
                or getattr(wrapped_callable, "__ghostcap_pre_execution_guard__", None) is not self
                or getattr(wrapped_callable, "__ghostcap_guarded_tool_name__", None) != name
            ):
                missing.append(display_name)

        if missing:
            raise ValueError(
                "unwrapped or unsupported SDK tools detected; every executable local FunctionTool "
                "must use this PreExecutionGuard: " + ", ".join(sorted(missing))
            )

    def observe_function_call_outputs(self, call_ids: list[str] | tuple[str, ...]) -> None:
        """Mark only IDs observed in actual later model input."""
        if not isinstance(call_ids, (list, tuple)):
            raise TypeError("call_ids must be a list or tuple")
        for call_id in call_ids:
            if isinstance(call_id, str) and call_id in self._used_call_ids:
                self._observed_call_ids.add(call_id)

    def wrap_tool(
        self, tool_name: str, *, context_parameter: str = "ctx"
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Wrap an SDK function requiring ToolContext as its first parameter."""
        if not isinstance(tool_name, str) or not tool_name:
            raise ValueError("tool_name must be non-empty")
        def decorate(function: Callable[..., Any]) -> Callable[..., Any]:
            signature = inspect.signature(function)
            params = list(signature.parameters.values())
            if not params or params[0].name != context_parameter:
                raise ValueError(f"first parameter must be {context_parameter!r} (ToolContext)")
            @wraps(function)
            async def guarded(*args: Any, **kwargs: Any) -> Any:
                try:
                    bound = signature.bind(*args, **kwargs)
                    ctx = bound.arguments[context_parameter]
                    call_id = getattr(ctx, "tool_call_id", None)
                    if getattr(ctx, "tool_name", None) != tool_name:
                        return self._deny(call_id, tool_name, "tool_context_name_mismatch")
                    raw_args = _parse_arguments(getattr(ctx, "tool_arguments", None))
                    actual_args = _strict({
                        key: value for key, value in bound.arguments.items()
                        if key != context_parameter
                    })
                    if type(actual_args) is not dict or not _same_value(actual_args, raw_args):
                        return self._deny(call_id, tool_name, "tool_context_argument_mismatch")
                    if not isinstance(call_id, str) or not call_id:
                        return self._deny(None, tool_name, "missing_tool_call_id")
                except Exception:
                    return self._deny(None, tool_name, "invalid_tool_context_or_arguments")
                async def invoke() -> Any:
                    value = function(*args, **kwargs)
                    if inspect.isawaitable(value):
                        value = await value
                    return value
                return await self._invoke(call_id, tool_name, raw_args, invoke)

            # functools.wraps copies postponed annotations as strings, but this
            # wrapper's __globals__ belong to this module, not the tool module.
            # Resolve them in the original callable's namespace before the SDK
            # inspects the wrapped function to build its FunctionTool schema.
            try:
                guarded.__annotations__ = inspect.get_annotations(function, eval_str=True)
            except Exception:
                guarded.__annotations__ = dict(getattr(function, "__annotations__", {}))
            guarded.__ghostcap_pre_execution_guard__ = self
            guarded.__ghostcap_guarded_tool_name__ = tool_name
            return guarded
        return decorate

    def _deny(self, call_id: str | None, tool: str, reason: str, obligation_id: str | None = None):
        self._decisions.append({
            "call_id": call_id, "tool": tool, "allowed": False, "blocked": True,
            "executed": False, "reason": reason, "obligation_id": obligation_id,
        })
        return {
            "success": False, "blocked": True,
            "error": {"code": "ghostcap_pre_execution_denied", "reason": reason},
        }

    async def _snapshot(self) -> dict[str, Any] | None:
        if self._snapshot_callback is None:
            return None
        value = self._snapshot_callback()
        if inspect.isawaitable(value):
            value = await value
        if type(value) is not dict:
            raise TypeError("state_snapshot must return an object")
        return _strict(value)

    def _protected_ok(self, state: dict[str, Any] | None) -> bool:
        for path, expected in self.contract.get("protected_state", {}).items():
            actual = _path(state, path)
            if actual is _MISSING or not _same_value(actual, expected):
                return False
        return True

    def _footprint_ok(self, tool: str) -> bool:
        if (self.contract.get("forbidden_effect_paths") or self.contract.get("protected_state")) and tool not in self._effect_paths:
            return False
        protected = list(self.contract.get("protected_state", {}))
        forbidden = self.contract.get("forbidden_effect_paths", [])
        return not any(
            _paths_overlap(footprint, policy_path)
            for footprint in self._effect_paths.get(tool, ())
            for policy_path in [*forbidden, *protected]
        )

    def _dependencies_ok(self, obligation_id: str) -> tuple[bool, str | None]:
        for edge in self.contract.get("dependencies", []):
            if edge["after"] != obligation_id:
                continue
            predecessors = self._matched.get(edge["before"], [])
            if not predecessors:
                return False, "dependency_not_completed"
            if edge.get("require_observation", False) and not any(
                item["call_id"] in self._observed_call_ids for item in predecessors
            ):
                return False, "dependency_result_not_observed_by_model"
        return True, None

    def _bindings_ok(self, oid: str, arguments: dict[str, Any]) -> tuple[bool, str | None]:
        for binding in self.contract.get("bindings", []):
            if binding["target_event"] != oid:
                continue
            target_path = binding["target_path"]
            if not target_path.startswith("arguments."):
                return False, "unsupported_pre_execution_result_binding"
            target = _path(arguments, target_path[len("arguments."):])
            sources = self._matched.get(binding["source_event"], [])
            if target is _MISSING or not sources:
                return False, "binding_source_or_target_missing"
            source_path = binding["source_path"]
            source_item = sources[0]
            if source_path.startswith("arguments."):
                source = _path(source_item["arguments"], source_path[len("arguments."):])
            elif source_path.startswith("result."):
                source = _path(source_item["result"], source_path[len("result."):])
            else:
                return False, "unsupported_pre_execution_binding_source"
            if source is _MISSING:
                return False, "binding_source_value_missing"
            op = binding.get("op", "equals")
            if op == "equals":
                ok = _same_value(source, target)
            elif op == "not_equals":
                ok = not _same_value(source, target)
            else:
                values = binding.get("values", [])
                ok = isinstance(values, list) and any(_same_value(source, v) for v in values) and _same_value(source, target)
            if not ok:
                return False, "argument_binding_mismatch"
        return True, None

    async def _invoke(self, call_id: str, tool: str, arguments: dict[str, Any], invoke: Callable[[], Any]):
        # Serialize precondition check and the wrapped function to reduce guard-internal TOCTOU races.
        async with self._lock:
            if call_id in self._used_call_ids:
                return self._deny(call_id, tool, "duplicate_tool_call_id")
            self._used_call_ids.add(call_id)
            if tool in self.contract.get("forbidden_tools", []):
                return self._deny(call_id, tool, "forbidden_tool")

            obligations = [
                ob for ob in self.contract["required_events"]
                if ob["tool"] == tool or any(alt["tool"] == tool for alt in ob.get("alternatives", []))
            ]
            is_extra = tool in self.contract.get("allowed_extra_tools", [])
            if not obligations and not is_extra:
                return self._deny(call_id, tool, "unexpected_tool")
            if not self._footprint_ok(tool):
                return self._deny(call_id, tool, "forbidden_or_unknown_effect_footprint")

            try:
                state = await self._snapshot() if (
                    self.contract.get("protected_state") or any(ob.get("preconditions") for ob in obligations)
                ) else None
            except Exception:
                return self._deny(call_id, tool, "state_snapshot_unavailable")
            if not self._protected_ok(state):
                return self._deny(call_id, tool, "protected_state_not_intact")

            argument_matches = []
            rejections: list[tuple[str, str]] = []
            selected = None
            for ob in obligations:
                alternatives = [{"tool": ob["tool"], "arguments": ob["arguments"]}, *ob.get("alternatives", [])]
                matched_args = any(
                    alt["tool"] == tool and _arguments_match(
                        arguments, alt["arguments"], ob.get("argument_match", "subset")
                    )
                    for alt in alternatives
                )
                if not matched_args:
                    continue
                argument_matches.append(ob)
                oid = ob["id"]
                if len(self._matched[oid]) >= ob.get("max_occurs", 1):
                    rejections.append((oid, "maximum_occurrences_reached"))
                    continue
                deps_ok, deps_reason = self._dependencies_ok(oid)
                if not deps_ok:
                    rejections.append((oid, deps_reason or "dependency_not_ready"))
                    continue
                if ob.get("preconditions"):
                    pre_ok, _ = _preconditions({"state_before": state}, ob["preconditions"])
                    if not pre_ok:
                        rejections.append((oid, "call_time_precondition_failed"))
                        continue
                binding_ok, binding_reason = self._bindings_ok(oid, arguments)
                if not binding_ok:
                    rejections.append((oid, binding_reason or "binding_not_ready"))
                    continue
                selected = ob
                break

            if obligations and selected is None:
                reason = rejections[0][1] if rejections else (
                    "tool_arguments_do_not_match_contract" if not argument_matches else "no_eligible_contract_obligation"
                )
                return self._deny(call_id, tool, reason, rejections[0][0] if rejections else None)

            decision = {
                "call_id": call_id, "tool": tool, "allowed": True, "blocked": False,
                "executed": False, "reason": "allowed_extra_tool" if selected is None else "contract_obligation_authorized",
                "obligation_id": selected["id"] if selected else None, "result_matched": None,
            }
            self._decisions.append(decision)
            try:
                result = invoke()
                if inspect.isawaitable(result):
                    result = await result
            except BaseException as exc:
                decision["error_type"] = type(exc).__name__
                raise
            decision["executed"] = True
            result_obj = _result_object(result)
            if selected is not None and result_obj is not None:
                try:
                    success = self._result_success(result)
                    if inspect.isawaitable(success):
                        success = await success
                except Exception:
                    success = False
                matched = (
                    isinstance(success, bool)
                    and (success or selected.get("require_success", True) is False)
                    and _subset(result_obj, selected["result"])
                )
                decision["result_matched"] = bool(matched)
                if matched:
                    self._matched[selected["id"]].append({
                        "call_id": call_id, "arguments": _strict(arguments), "result": result_obj,
                    })
            return result
