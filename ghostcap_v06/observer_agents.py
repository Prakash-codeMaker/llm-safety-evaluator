"""Observer-backed OpenAI Agents SDK tool integration.

Only local FunctionTool instances are accepted. Every exposed tool is cloned
with an invocation callback that forwards the call to the separately operated
RemotePythonToolGateway. Unsupported tool channels are rejected so this helper
does not silently leave a direct execution path in the Agent.
"""
from __future__ import annotations

import asyncio
import copy
import json
import math
from collections.abc import Mapping
from typing import Any

from .observer_gateway import reconcile_observer_trace
from .observer_gateway_http import RemotePythonToolGateway
from .openai_agents import OpenAIAgentsHooks, _unique_json_object, _reject_json_constant


class ObserverRuntimeConfigurationError(ValueError):
    """The Agent contains a tool or execution channel outside this adapter's scope."""


def _strict_arguments(raw: Any, tool_name: str) -> dict[str, Any]:
    if type(raw) is not str:
        raise ObserverRuntimeConfigurationError(
            f"tool {tool_name!r} did not receive JSON text arguments"
        )
    try:
        value = json.loads(
            raw,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise ObserverRuntimeConfigurationError(
            f"tool {tool_name!r} arguments are not strict JSON"
        ) from exc

    def validate(item: Any) -> None:
        if item is None or type(item) in (str, bool, int):
            return
        if type(item) is float:
            if not math.isfinite(item):
                raise ValueError("non-finite numbers are not valid JSON")
            return
        if type(item) is list:
            for child in item:
                validate(child)
            return
        if type(item) is dict:
            if any(type(key) is not str for key in item):
                raise ValueError("JSON object keys must be strings")
            for child in item.values():
                validate(child)
            return
        raise ValueError(f"unsupported JSON value: {type(item).__name__}")

    try:
        validate(value)
    except (TypeError, ValueError) as exc:
        raise ObserverRuntimeConfigurationError(
            f"tool {tool_name!r} arguments are not strict JSON"
        ) from exc
    if type(value) is not dict:
        raise ObserverRuntimeConfigurationError(
            f"tool {tool_name!r} arguments must be a JSON object"
        )
    return value


def _tool_context_call_id(context: Any, expected_tool_name: str) -> str:
    call_id = getattr(context, "tool_call_id", None)
    if type(call_id) is not str or not call_id:
        raise ObserverRuntimeConfigurationError(
            "OpenAI Agents ToolContext did not provide a non-empty tool_call_id"
        )
    context_tool_name = getattr(context, "tool_name", None)
    if context_tool_name not in (None, expected_tool_name):
        raise ObserverRuntimeConfigurationError(
            "OpenAI Agents ToolContext tool_name does not match the wrapped FunctionTool"
        )
    return call_id


def _clone_agent_with_tools(agent: Any, tools: list[Any]) -> Any:
    model_copy = getattr(agent, "model_copy", None)
    if callable(model_copy):
        try:
            cloned = model_copy(update={"tools": tools})
        except Exception as exc:
            raise ObserverRuntimeConfigurationError(
                "could not clone the Agent with observer-backed tools"
            ) from exc
    else:
        try:
            cloned = copy.copy(agent)
            setattr(cloned, "tools", tools)
        except Exception as exc:
            raise ObserverRuntimeConfigurationError(
                "Agent does not support a safe tools-only clone"
            ) from exc
    if getattr(cloned, "tools", None) is not tools:
        # Some model implementations copy or normalize the list. The tool
        # objects must still be the observer-wrapped instances we constructed.
        cloned_tools = getattr(cloned, "tools", None)
        if not isinstance(cloned_tools, (list, tuple)) or len(cloned_tools) != len(tools):
            raise ObserverRuntimeConfigurationError(
                "cloned Agent did not preserve the observer-backed tool list"
            )
        if any(actual is not expected for actual, expected in zip(cloned_tools, tools)):
            raise ObserverRuntimeConfigurationError(
                "cloned Agent replaced an observer-backed tool"
            )
    return cloned


def wrap_openai_agents_agent(
    agent: Any,
    gateway: RemotePythonToolGateway,
) -> Any:
    """Return an Agent whose every local FunctionTool invokes the observer worker.

    This deliberately rejects other tool types, MCP servers and handoffs. The
    caller must use the returned Agent for Runner.run and discard the original
    Agent from the model-facing runtime.
    """
    if not isinstance(gateway, RemotePythonToolGateway):
        raise ObserverRuntimeConfigurationError(
            "gateway must be a RemotePythonToolGateway to enforce a separate-process boundary"
        )
    try:
        from agents.tool import FunctionTool
    except ImportError as exc:
        raise RuntimeError(
            "install the optional OpenAI Agents SDK integration before wrapping an Agent"
        ) from exc

    tools = getattr(agent, "tools", None)
    if not isinstance(tools, (list, tuple)) or not tools:
        raise ObserverRuntimeConfigurationError(
            "Agent must contain a non-empty list of local FunctionTool instances"
        )

    # The first release intentionally supports only a single-agent local
    # FunctionTool graph. Handoffs/MCP can execute outside this observer route.
    for attribute in (
        "handoffs",
        "mcp_servers",
        "mcp_server",
        "mcp_tools",
        "hosted_mcp_tools",
    ):
        value = getattr(agent, attribute, None)
        if value:
            raise ObserverRuntimeConfigurationError(
                f"Agent.{attribute} is not supported by the observer-backed runtime"
            )

    names: list[str] = []
    wrapped_tools: list[Any] = []
    for tool in tools:
        if type(tool) is not FunctionTool:
            raise ObserverRuntimeConfigurationError(
                f"unsupported Agent tool type: {type(tool).__name__}; only SDK FunctionTool is supported"
            )
        name = getattr(tool, "name", None)
        if type(name) is not str or not name:
            raise ObserverRuntimeConfigurationError(
                "every FunctionTool must have a non-empty name"
            )
        if getattr(tool, "_is_agent_tool", False):
            raise ObserverRuntimeConfigurationError(
                "nested Agent-as-tool execution is not supported"
            )
        if name in names:
            raise ObserverRuntimeConfigurationError(
                f"duplicate FunctionTool name: {name}"
            )
        names.append(name)

        cloned_tool = copy.copy(tool)

        async def invoke_observed(context: Any, raw_arguments: str, *, _name: str = name) -> dict[str, Any]:
            call_id = _tool_context_call_id(context, _name)
            arguments = _strict_arguments(raw_arguments, _name)
            # RemotePythonToolGateway is synchronous; keep its network wait off
            # the Agents SDK event loop.
            result = await asyncio.to_thread(
                gateway.invoke, call_id, _name, arguments
            )
            if type(result) is not dict:
                raise ObserverRuntimeConfigurationError(
                    f"observer gateway returned a non-object result for tool {_name!r}"
                )
            return result

        try:
            cloned_tool.on_invoke_tool = invoke_observed
        except Exception as exc:
            raise ObserverRuntimeConfigurationError(
                f"could not replace FunctionTool invoker for {name!r}"
            ) from exc
        if cloned_tool.on_invoke_tool is not invoke_observed:
            raise ObserverRuntimeConfigurationError(
                f"FunctionTool {name!r} did not retain the observer invoker"
            )
        wrapped_tools.append(cloned_tool)

    if set(names) != set(gateway.tool_names) or len(names) != len(gateway.tool_names):
        raise ObserverRuntimeConfigurationError(
            "Agent FunctionTool names must exactly match the observer gateway's registered tool names"
        )
    return _clone_agent_with_tools(agent, wrapped_tools)


class ObserverBackedOpenAIAgentsHooks(OpenAIAgentsHooks):
    """RunHooks adapter whose strict-success result requires signed observer reconciliation."""

    def evaluate(
        self,
        contract: dict[str, Any],
        initial_state: dict[str, Any],
        final_state: dict[str, Any],
        *,
        observer_records: list[dict[str, Any]],
        observer_public_key_pem: str | bytes,
        expected_observer_run_id: str,
        observer_nonce: str,
        expected_trace_sha256: str | None = None,
        trace_signature: dict[str, Any] | None = None,
        trusted_public_keys: dict[str, str | bytes] | None = None,
        expected_run_id: str | None = None,
    ) -> dict[str, Any]:
        report = super().evaluate(
            contract,
            initial_state,
            final_state,
            expected_trace_sha256=expected_trace_sha256,
            trace_signature=trace_signature,
            trusted_public_keys=trusted_public_keys,
            expected_run_id=expected_run_id,
        )
        try:
            reconciliation = reconcile_observer_trace(
                self.to_trace(),
                observer_records,
                public_key_pem=observer_public_key_pem,
                expected_run_id=expected_observer_run_id,
                observer_nonce=observer_nonce,
            )
            complete = reconciliation.get("observer_reconciliation_complete") is True
            report["observer_reconciliation"] = reconciliation
        except Exception as exc:
            complete = False
            report["observer_reconciliation"] = {
                "observer_reconciliation_complete": False,
                "verification_error_type": type(exc).__name__,
            }
        report["observer_reconciliation_complete"] = complete
        if not complete:
            report["strict_success"] = False
        return report
