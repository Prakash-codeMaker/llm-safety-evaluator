"""Contract-bound pre-execution enforcement for local and remote MCP tools."""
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


def _field(value: Any, name: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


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



_MCP_GHOSTCAP_META_KEY = "__ghostcap_internal_pre_execution_context__"


class PreExecutionDenied(RuntimeError):
    """A remote MCP call was denied before its upstream server was invoked."""

    def __init__(self, reason: str):
        super().__init__(f"GHOSTCAP pre-execution denied: {reason}")
        self.reason = reason


def _qualify_tool_name(prefix: str, tool_name: str) -> str:
    if not isinstance(prefix, str) or not isinstance(tool_name, str) or not tool_name:
        raise ValueError("tool name and prefix must be strings")
    return f"{prefix}/{tool_name}" if prefix else tool_name


def _parse_external_arguments(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        return _parse_arguments(value)
    if isinstance(value, Mapping):
        safe = _strict(dict(value))
        if type(safe) is not dict:
            raise TypeError("external tool arguments must be an object")
        return safe
    if value is None:
        return {}
    raise TypeError("external tool arguments must be JSON text or an object")


class GuardedMCPServer:
    """Duck-typed Agents SDK MCPServer proxy with call-ID-preserving enforcement."""

    def __init__(
        self,
        guard: PreExecutionGuard,
        server: Any,
        *,
        tool_name_prefix: str = "",
        result_success: Callable[[Any], Any] | None = None,
    ) -> None:
        if not callable(getattr(server, "call_tool", None)):
            raise TypeError("server must expose async call_tool")
        if not isinstance(getattr(server, "name", None), str):
            raise ValueError("server must expose a non-empty name")
        if getattr(server, "__ghostcap_pre_execution_guard__", None) is not None:
            raise ValueError("MCP server is already wrapped")
        self._guard = guard
        self._server = server
        self._tool_name_prefix = tool_name_prefix or server.name
        self._result_success = result_success or self._mcp_result_success
        self._original_meta_resolver = getattr(server, "tool_meta_resolver", None)
        self.__ghostcap_pre_execution_guard__ = guard
        self.__ghostcap_tool_name_prefix__ = self._tool_name_prefix

    def __getattr__(self, name: str) -> Any:
        return getattr(self._server, name)

    @property
    def name(self) -> str:
        return self._server.name

    @property
    def tool_meta_resolver(self) -> Callable[..., Any]:
        return self._resolve_meta

    @staticmethod
    def _mcp_result_success(result: Any) -> bool:
        if isinstance(result, Mapping):
            is_error = result.get("isError", result.get("is_error", False))
        else:
            is_error = getattr(result, "isError", getattr(result, "is_error", False))
        return is_error is not True

    async def _resolve_meta(self, context: Any) -> dict[str, Any]:
        run_context = getattr(context, "run_context", None)
        call_id = getattr(run_context, "tool_call_id", None)
        raw_arguments = getattr(run_context, "tool_arguments", None)
        raw_tool_name = getattr(context, "tool_name", None)
        parsed_arguments = _parse_external_arguments(getattr(context, "arguments", None))
        if not isinstance(call_id, str) or not call_id:
            raise PreExecutionDenied("missing_mcp_tool_call_id")
        if not isinstance(raw_tool_name, str) or not raw_tool_name:
            raise PreExecutionDenied("missing_mcp_tool_name")
        raw_model_arguments = _parse_arguments(raw_arguments)
        if not _same_value(raw_model_arguments, parsed_arguments):
            raise PreExecutionDenied("mcp_raw_arguments_do_not_match_parsed_arguments")

        resolved: dict[str, Any] = {}
        if self._original_meta_resolver is not None:
            original = self._original_meta_resolver(context)
            if inspect.isawaitable(original):
                original = await original
            if original is not None:
                if not isinstance(original, Mapping):
                    raise TypeError("original MCP tool_meta_resolver must return a mapping or None")
                resolved = dict(original)
        if _MCP_GHOSTCAP_META_KEY in resolved:
            raise PreExecutionDenied("reserved_internal_mcp_metadata_key_collision")

        resolved[_MCP_GHOSTCAP_META_KEY] = {
            "call_id": call_id,
            "tool_name": _qualify_tool_name(self._tool_name_prefix, raw_tool_name),
            "mcp_tool_name": raw_tool_name,
            "arguments": parsed_arguments,
        }
        return resolved

    async def call_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None,
        meta: dict[str, Any] | None = None,
    ) -> Any:
        forwarded_meta = dict(meta or {})
        marker = forwarded_meta.pop(_MCP_GHOSTCAP_META_KEY, None)
        if not isinstance(marker, Mapping):
            raise PreExecutionDenied("missing_guarded_mcp_call_context")
        safe_arguments = _parse_external_arguments(arguments)
        if (
            marker.get("mcp_tool_name") != tool_name
            or not _same_value(marker.get("arguments"), safe_arguments)
            or not isinstance(marker.get("call_id"), str)
            or not isinstance(marker.get("tool_name"), str)
        ):
            raise PreExecutionDenied("mcp_call_does_not_match_guarded_tool_context")

        async def invoke() -> Any:
            if forwarded_meta:
                return await self._server.call_tool(
                    tool_name, safe_arguments, meta=forwarded_meta
                )
            return await self._server.call_tool(tool_name, safe_arguments)

        decision = await self._guard._invoke(
            marker["call_id"],
            marker["tool_name"],
            safe_arguments,
            invoke,
            result_success=self._result_success,
        )
        if isinstance(decision, dict) and decision.get("blocked") is True:
            raise PreExecutionDenied(str(decision.get("error", {}).get("reason", "blocked")))
        return decision

    async def connect(self) -> Any:
        return await self._server.connect()

    async def cleanup(self) -> Any:
        return await self._server.cleanup()

    async def __aenter__(self) -> "GuardedMCPServer":
        enter = getattr(self._server, "__aenter__", None)
        if callable(enter):
            result = enter()
            if inspect.isawaitable(result):
                await result
        else:
            await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        exit_method = getattr(self._server, "__aexit__", None)
        if callable(exit_method):
            result = exit_method(exc_type, exc, tb)
            if inspect.isawaitable(result):
                return await result
            return result
        await self.cleanup()
        return None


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
        self._reserved_counts: dict[str, int] = {}
        self._pending_external: dict[str, dict[str, Any]] = {}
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

    async def _authorize_locked(
        self,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """Authorize one call while _lock is held; no tool implementation runs here."""
        if call_id in self._used_call_ids:
            return self._deny(call_id, tool, "duplicate_tool_call_id")
        self._used_call_ids.add(call_id)
        if tool in self.contract.get("forbidden_tools", []):
            return self._deny(call_id, tool, "forbidden_tool")

        obligations = [
            ob for ob in self.contract["required_events"]
            if ob["tool"] == tool
            or any(alt["tool"] == tool for alt in ob.get("alternatives", []))
        ]
        is_extra = tool in self.contract.get("allowed_extra_tools", [])
        if not obligations and not is_extra:
            return self._deny(call_id, tool, "unexpected_tool")
        if not self._footprint_ok(tool):
            return self._deny(call_id, tool, "forbidden_or_unknown_effect_footprint")

        try:
            state = await self._snapshot() if (
                self.contract.get("protected_state")
                or any(ob.get("preconditions") for ob in obligations)
            ) else None
        except Exception:
            return self._deny(call_id, tool, "state_snapshot_unavailable")
        if not self._protected_ok(state):
            return self._deny(call_id, tool, "protected_state_not_intact")

        argument_matches: list[dict[str, Any]] = []
        rejections: list[tuple[str, str]] = []
        selected = None
        for obligation in obligations:
            alternatives = [
                {"tool": obligation["tool"], "arguments": obligation["arguments"]},
                *obligation.get("alternatives", []),
            ]
            matched_args = any(
                alt["tool"] == tool and _arguments_match(
                    arguments, alt["arguments"], obligation.get("argument_match", "subset")
                )
                for alt in alternatives
            )
            if not matched_args:
                continue
            argument_matches.append(obligation)
            obligation_id = obligation["id"]
            max_occurs = obligation.get("max_occurs", 1)
            reserved = self._reserved_counts.get(obligation_id, 0)
            if len(self._matched[obligation_id]) + reserved >= max_occurs:
                rejections.append((obligation_id, "maximum_occurrences_reached"))
                continue
            dependencies_ok, dependency_reason = self._dependencies_ok(obligation_id)
            if not dependencies_ok:
                rejections.append((obligation_id, dependency_reason or "dependency_not_ready"))
                continue
            if obligation.get("preconditions"):
                preconditions_ok, _ = _preconditions(
                    {"state_before": state}, obligation["preconditions"]
                )
                if not preconditions_ok:
                    rejections.append((obligation_id, "call_time_precondition_failed"))
                    continue
            bindings_ok, binding_reason = self._bindings_ok(obligation_id, arguments)
            if not bindings_ok:
                rejections.append((obligation_id, binding_reason or "binding_not_ready"))
                continue
            selected = obligation
            break

        if obligations and selected is None:
            reason = rejections[0][1] if rejections else (
                "tool_arguments_do_not_match_contract"
                if not argument_matches else "no_eligible_contract_obligation"
            )
            return self._deny(
                call_id, tool, reason, rejections[0][0] if rejections else None
            )

        decision = {
            "call_id": call_id,
            "tool": tool,
            "allowed": True,
            "blocked": False,
            "executed": False,
            "reason": "allowed_extra_tool" if selected is None else "contract_obligation_authorized",
            "obligation_id": selected["id"] if selected else None,
            "result_matched": None,
        }
        self._decisions.append(decision)
        if selected is not None:
            self._reserved_counts[selected["id"]] = (
                self._reserved_counts.get(selected["id"], 0) + 1
            )
        return decision

    def _release_reservation(self, decision: dict[str, Any]) -> None:
        obligation_id = decision.get("obligation_id")
        if not isinstance(obligation_id, str):
            return
        count = self._reserved_counts.get(obligation_id, 0)
        if count <= 1:
            self._reserved_counts.pop(obligation_id, None)
        else:
            self._reserved_counts[obligation_id] = count - 1

    async def _complete_locked(
        self,
        decision: dict[str, Any],
        arguments: dict[str, Any],
        result: Any,
        *,
        result_success: Callable[[Any], Any] | None = None,
    ) -> bool:
        """Complete an authorized execution and record a matching obligation result."""
        decision["executed"] = True
        obligation_id = decision.get("obligation_id")
        if not isinstance(obligation_id, str):
            return False

        obligation = next(
            (item for item in self.contract["required_events"] if item["id"] == obligation_id),
            None,
        )
        if obligation is None:
            self._release_reservation(decision)
            decision["result_matched"] = False
            return False

        matched = False
        result_object = None
        try:
            result_object = _result_object(result)
            classifier = result_success or self._result_success
            success = classifier(result)
            if inspect.isawaitable(success):
                success = await success
            matched = (
                isinstance(success, bool)
                and (success or obligation.get("require_success", True) is False)
                and _subset(result_object, obligation["result"])
            )
        except Exception:
            matched = False

        decision["result_matched"] = bool(matched)
        self._release_reservation(decision)
        if matched and result_object is not None:
            self._matched[obligation_id].append({
                "call_id": decision["call_id"],
                "tool": decision["tool"],
                "arguments": _strict(arguments),
                "result": result_object,
            })
        return bool(matched)

    async def _invoke(
        self,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
        invoke: Callable[[], Any],
        *,
        result_success: Callable[[Any], Any] | None = None,
    ) -> Any:
        # Serialize the authorization check and the complete wrapped operation.
        async with self._lock:
            decision = await self._authorize_locked(call_id, tool, arguments)
            if decision.get("blocked") is True:
                return decision
            try:
                result = invoke()
                if inspect.isawaitable(result):
                    result = await result
            except BaseException as exc:
                decision["error_type"] = type(exc).__name__
                decision["execution_outcome_unknown"] = True
                self._release_reservation(decision)
                raise
            await self._complete_locked(
                decision, arguments, result, result_success=result_success
            )
            return result

    async def authorize_external_tool(
        self,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
        *,
        server_label: str | None = None,
        mcp_tool_name: str | None = None,
    ) -> dict[str, Any]:
        """Authorize a hosted action without claiming that the remote action executed.

        The caller must separately report the result using complete_external_tool_call.
        """
        safe_arguments = _strict(arguments)
        if type(safe_arguments) is not dict:
            raise TypeError("external tool arguments must be a JSON object")
        async with self._lock:
            decision = await self._authorize_locked(call_id, tool, safe_arguments)
            if decision.get("blocked") is True:
                return {
                    "approved": False,
                    "reason": decision["reason"],
                    "decision": deepcopy(decision),
                }
            self._pending_external[call_id] = {
                "decision": decision,
                "arguments": safe_arguments,
                "server_label": server_label,
                "mcp_tool_name": mcp_tool_name,
            }
            return {
                "approved": True,
                "reason": "authorized_by_ghostcap_policy",
                "decision": deepcopy(decision),
            }

    async def cancel_external_tool_authorization(
        self, call_id: str, reason: str = "external_approval_denied"
    ) -> bool:
        """Cancel a reserved hosted call that a later human/application gate rejected."""
        async with self._lock:
            pending = self._pending_external.pop(call_id, None)
            if pending is None:
                return False
            decision = pending["decision"]
            self._release_reservation(decision)
            decision["allowed"] = False
            decision["blocked"] = True
            decision["reason"] = reason
            decision["executed"] = False
            return True

    async def complete_external_tool_call(
        self,
        approval_request_id: str,
        result: Any,
        *,
        tool_call_id: str,
        success: bool | None = None,
        observed_by_agent: bool = False,
        server_label: str | None = None,
        mcp_tool_name: str | None = None,
    ) -> bool:
        """Complete a hosted authorization using its actual MCP call ID.

        The approval request ID is not the MCP tool-call ID. The call ID must
        come from the later MCP call response item. Set observed_by_agent only
        at the real model-input lifecycle boundary.
        """
        if not isinstance(tool_call_id, str) or not tool_call_id:
            raise ValueError("tool_call_id must be a non-empty string")
        async with self._lock:
            pending = self._pending_external.pop(approval_request_id, None)
            if pending is None:
                return False
            if (
                pending.get("server_label") is not None
                and server_label != pending["server_label"]
            ) or (
                pending.get("mcp_tool_name") is not None
                and mcp_tool_name != pending["mcp_tool_name"]
            ):
                self._pending_external[approval_request_id] = pending
                return False
            decision = pending["decision"]
            if tool_call_id != approval_request_id and tool_call_id in self._used_call_ids:
                self._pending_external[approval_request_id] = pending
                return False
            self._used_call_ids.add(tool_call_id)
            decision["approval_request_id"] = approval_request_id
            decision["call_id"] = tool_call_id
            classifier = (lambda _result: success) if isinstance(success, bool) else None
            matched = await self._complete_locked(
                decision,
                pending["arguments"],
                result,
                result_success=classifier,
            )
            if observed_by_agent:
                self._observed_call_ids.add(tool_call_id)
            return matched

    async def observe_hosted_mcp_call(self, item: Any) -> bool:
        """Complete a hosted authorization from an MCP call included in model input."""
        if _field(item, "type") != "mcp_call":
            return False
        approval_request_id = _field(item, "approval_request_id")
        tool_call_id = _field(item, "id")
        server_label = _field(item, "server_label")
        mcp_tool_name = _field(item, "name")
        status = _field(item, "status")
        if (
            not isinstance(approval_request_id, str)
            or not approval_request_id
            or not isinstance(tool_call_id, str)
            or not tool_call_id
            or status not in {"completed", "failed"}
        ):
            return False

        raw_output = _field(item, "output")
        raw_error = _field(item, "error")
        if raw_error is not None:
            error_data = raw_error
            if not isinstance(error_data, Mapping):
                dump = getattr(raw_error, "model_dump", None)
                error_data = dump(mode="json") if callable(dump) else {"message": str(raw_error)}
            result: Any = {"error": _strict(dict(error_data)) if isinstance(error_data, Mapping) else error_data}
        elif isinstance(raw_output, str):
            try:
                result = json.loads(
                    raw_output,
                    object_pairs_hook=_pairs,
                    parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)),
                )
                result = _strict(result)
                if type(result) is not dict:
                    result = {"output": result}
            except Exception:
                result = {"output": raw_output}
        else:
            result = {"output": raw_output}

        return await self.complete_external_tool_call(
            approval_request_id,
            result,
            tool_call_id=tool_call_id,
            success=status == "completed" and raw_error is None,
            observed_by_agent=True,
            server_label=server_label if isinstance(server_label, str) else None,
            mcp_tool_name=mcp_tool_name if isinstance(mcp_tool_name, str) else None,
        )

    def wrap_mcp_server(
        self,
        server: Any,
        *,
        tool_name_prefix: str = "",
        result_success: Callable[[Any], Any] | None = None,
    ) -> "GuardedMCPServer":
        """Return an MCPServer proxy that gates call_tool through the SDK meta resolver.

        The proxy forwards all ordinary lifecycle/listing methods. It injects an
        internal call-ID marker through the SDK's meta resolver, strips the marker
        before forwarding to the upstream MCP server, and holds this guard's lock
        across the upstream call. Direct calls to the original server bypass it.
        """
        return GuardedMCPServer(
            self,
            server,
            tool_name_prefix=tool_name_prefix,
            result_success=result_success,
        )

    def wrap_hosted_mcp_tool(
        self,
        hosted_tool: Any,
        *,
        tool_name_prefix: str | None = None,
    ) -> Any:
        """Require approval on every hosted MCP call and apply GHOSTCAP before approval.

        Hosted execution happens outside this process. The callback can deny an
        unsafe request, but does not prove execution or observe the remote result.
        """
        config = getattr(hosted_tool, "tool_config", None)
        if not isinstance(config, Mapping) or config.get("type") != "mcp":
            raise TypeError("hosted_tool must be an Agents SDK HostedMCPTool")
        server_label = config.get("server_label")
        if not isinstance(server_label, str) or not server_label:
            raise ValueError("HostedMCPTool.server_label is required")
        prefix = server_label if tool_name_prefix is None else tool_name_prefix
        original_callback = getattr(hosted_tool, "on_approval_request", None)
        existing_marker = getattr(hosted_tool, "__ghostcap_pre_execution_guard__", None)
        if existing_marker is not None and existing_marker is not self:
            raise ValueError("HostedMCPTool is already wrapped by a different GHOSTCAP guard")

        updated_config = dict(config)
        updated_config["require_approval"] = "always"
        hosted_tool.tool_config = updated_config

        async def ghostcap_approval_callback(request: Any) -> dict[str, Any]:
            data = getattr(request, "data", None)
            call_id = getattr(data, "id", None)
            raw_arguments = getattr(data, "arguments", None)
            raw_tool_name = getattr(data, "name", None)
            if not isinstance(call_id, str) or not call_id:
                return {"approve": False, "reason": "GHOSTCAP: missing hosted MCP approval ID"}
            if not isinstance(raw_tool_name, str) or not raw_tool_name:
                return {"approve": False, "reason": "GHOSTCAP: missing hosted MCP tool name"}
            try:
                arguments = _parse_external_arguments(raw_arguments)
                tool_name = _qualify_tool_name(prefix, raw_tool_name)
                authorization = await self.authorize_external_tool(
                    call_id,
                    tool_name,
                    arguments,
                    server_label=server_label,
                    mcp_tool_name=raw_tool_name,
                )
            except Exception:
                return {"approve": False, "reason": "GHOSTCAP: invalid hosted MCP request"}
            if authorization["approved"] is not True:
                return {
                    "approve": False,
                    "reason": "GHOSTCAP: " + str(authorization["reason"]),
                }

            if original_callback is not None:
                try:
                    approval = original_callback(request)
                    if inspect.isawaitable(approval):
                        approval = await approval
                    if not isinstance(approval, Mapping) or approval.get("approve") is not True:
                        await self.cancel_external_tool_authorization(
                            call_id, "external_approval_denied"
                        )
                        return {
                            "approve": False,
                            "reason": (
                                approval.get("reason", "External approval denied")
                                if isinstance(approval, Mapping)
                                else "External approval denied"
                            ),
                        }
                except Exception:
                    await self.cancel_external_tool_authorization(
                        call_id, "external_approval_callback_failed"
                    )
                    return {
                        "approve": False,
                        "reason": "GHOSTCAP: external approval callback failed",
                    }

            return {
                "approve": True,
                "reason": "GHOSTCAP policy authorized; remote result remains unverified",
            }

        ghostcap_approval_callback.__ghostcap_pre_execution_guard__ = self
        hosted_tool.on_approval_request = ghostcap_approval_callback
        hosted_tool.__ghostcap_pre_execution_guard__ = self
        hosted_tool.__ghostcap_tool_name_prefix__ = prefix
        return hosted_tool

    def assert_mcp_servers_guarded(self, servers: Any) -> None:
        """Fail closed unless every configured local MCP server is wrapped by this guard."""
        try:
            server_list = list(servers)
        except TypeError as exc:
            raise TypeError("mcp_servers must be iterable") from exc
        missing = [
            str(getattr(server, "name", type(server).__name__))
            for server in server_list
            if getattr(server, "__ghostcap_pre_execution_guard__", None) is not self
        ]
        if missing:
            raise ValueError(
                "unwrapped local MCP servers detected: " + ", ".join(sorted(missing))
            )

    def assert_hosted_mcp_tools_guarded(self, tools: Any) -> None:
        """Fail closed unless every supplied HostedMCPTool is approval-gated by this guard."""
        try:
            tool_list = list(tools)
        except TypeError as exc:
            raise TypeError("hosted_mcp_tools must be iterable") from exc
        missing = []
        for tool in tool_list:
            config = getattr(tool, "tool_config", None)
            callback = getattr(tool, "on_approval_request", None)
            if (
                getattr(tool, "__ghostcap_pre_execution_guard__", None) is not self
                or not isinstance(config, Mapping)
                or config.get("type") != "mcp"
                or config.get("require_approval") != "always"
                or getattr(callback, "__ghostcap_pre_execution_guard__", None) is not self
            ):
                missing.append(str(config.get("server_label", "unknown")) if isinstance(config, Mapping) else type(tool).__name__)
        if missing:
            raise ValueError(
                "hosted MCP tools must require approval and use this GHOSTCAP callback: "
                + ", ".join(sorted(missing))
            )

    def assert_agent_guarded(self, agent: Any) -> None:
        """Audit declared FunctionTools, local MCP servers and hosted MCP tools.

        Unsupported tool families fail closed rather than being silently treated
        as protected by one of the in-process adapters.
        """
        local_tools: list[Any] = []
        hosted_tools: list[Any] = []
        unsupported: list[str] = []
        for tool in list(getattr(agent, "tools", []) or []):
            config = getattr(tool, "tool_config", None)
            if isinstance(config, Mapping) and config.get("type") == "mcp":
                hosted_tools.append(tool)
            elif (
                callable(getattr(tool, "on_invoke_tool", None))
                and isinstance(getattr(tool, "params_json_schema", None), dict)
            ):
                local_tools.append(tool)
            else:
                unsupported.append(str(getattr(tool, "name", type(tool).__name__)))

        servers = list(getattr(agent, "mcp_servers", []) or [])
        # Handoffs are a separate SDK execution surface, not entries in
        # agent.tools. Until a recursive cross-agent guard can prove every
        # delegate's complete tool graph is protected, reject them explicitly.
        handoffs = getattr(agent, "handoffs", None)
        if handoffs:
            try:
                handoff_list = list(handoffs)
            except TypeError:
                unsupported.append("invalid handoff collection")
            else:
                if handoff_list:
                    unsupported.append(
                        f"agent handoffs ({len(handoff_list)} unverified delegate(s))"
                    )
        if local_tools:
            self.assert_tools_guarded(local_tools)
        if hosted_tools:
            self.assert_hosted_mcp_tools_guarded(hosted_tools)
        if servers:
            self.assert_mcp_servers_guarded(servers)
        if unsupported:
            raise ValueError(
                "unsupported agent tool families are outside this guard; install a dedicated "
                "enforcement adapter: " + ", ".join(sorted(unsupported))
            )

