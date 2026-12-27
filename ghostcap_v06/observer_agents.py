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

from .action_gateway import BackendRefundPolicy
from .action_receipt_assurance import (
    build_required_actions_from_contract,
    verify_action_receipt_assurance,
)
from .observer_gateway import reconcile_observer_trace
from .observer_gateway_http import RemotePythonToolGateway
from .openai_agents import (
    OpenAIAgentsHooks,
    _extract_action_receipt_packages,
    _unique_json_object,
    _reject_json_constant,
)
from .scorer import contract_sha256
from .stripe_action_gateway import (
    StripeRefundPolicy,
    build_required_stripe_actions_from_contract,
    verify_stripe_action_receipt_assurance,
)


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

    async def _emit_capture_action_receipt(
        self,
        package: dict[str, Any],
        call_id: str,
    ) -> None:
        """Keep observer-returned receipts in-band when no separate capture sink is configured.

        The signed observer response digest already binds the full tool result.
        evaluate() verifies the package from that reconciled result. If a
        capture-service receipt sink is configured, retain the normal forwarding
        behavior as an additional durable capture path.
        """
        if self._capture_action_receipt_sink is None:
            return
        await super()._emit_capture_action_receipt(package, call_id)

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
        expected_backend_policy: BackendRefundPolicy | None = None,
        trusted_backend_issuer_public_keys: Mapping[str, Mapping[str, str | bytes]] | None = None,
        trusted_backend_source_systems: Mapping[str, Any] | None = None,
        expected_stripe_policy: StripeRefundPolicy | None = None,
        expected_stripe_api_key_mode: str | None = None,
        trusted_stripe_issuer_public_keys: Mapping[str, Mapping[str, str | bytes]] | None = None,
        trusted_stripe_source_systems: Mapping[str, Any] | None = None,
        trusted_stripe_resource_bindings: Mapping[str, Mapping[str, str]] | None = None,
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

        # Backend receipts are extracted only from tool results that are also
        # bound by the signed observer response digest above. An independently
        # pinned backend policy and issuer/source trust map are required.
        receipt_packages: list[dict[str, Any]] = []
        receipt_extraction_error: str | None = None
        try:
            trace = self.to_trace()
        except Exception as exc:
            trace = []
            receipt_extraction_error = type(exc).__name__
        if receipt_extraction_error is None:
            try:
                for event in trace:
                    if type(event) is dict and event.get("kind") == "tool_result":
                        receipt_packages.extend(
                            _extract_action_receipt_packages(event.get("result"))
                        )
            except Exception as exc:
                receipt_extraction_error = type(exc).__name__

        backend_receipt_packages = [
            package for package in receipt_packages
            if package.get("evidence", {}).get("schema") == "ghostcap.backend-action-receipt.v1"
        ]
        stripe_receipt_packages = [
            package for package in receipt_packages
            if package.get("evidence", {}).get("schema") == "ghostcap.stripe-refund-execution.v1"
        ]

        declared_actions = contract.get("required_backend_actions", [])
        if type(declared_actions) is list and declared_actions:
            if (
                expected_backend_policy is None
                or trusted_backend_issuer_public_keys is None
                or trusted_backend_source_systems is None
                or receipt_extraction_error is not None
            ):
                missing_configuration = []
                if expected_backend_policy is None:
                    missing_configuration.append("expected_backend_policy")
                if trusted_backend_issuer_public_keys is None:
                    missing_configuration.append("trusted_backend_issuer_public_keys")
                if trusted_backend_source_systems is None:
                    missing_configuration.append("trusted_backend_source_systems")
                assurance = {
                    "schema": "ghostcap.action-receipt-assurance.v1",
                    "status": "invalid" if receipt_extraction_error else "not_configured",
                    "required_action_count": len(declared_actions),
                    "verified_action_count": 0,
                    "missing_actions": [],
                    "invalid_actions": [],
                    "unclaimed_receipt_count": 0,
                    "execution_assured": False,
                    "task_strict_success": report.get("strict_success") is True,
                    "affects_strict_success": False,
                    "configuration_errors": missing_configuration,
                }
                if receipt_extraction_error is not None:
                    assurance["receipt_extraction_error_type"] = receipt_extraction_error
            else:
                try:
                    required_actions = build_required_actions_from_contract(
                        contract,
                        trace,
                        expected_run_id=expected_observer_run_id,
                    )
                    assurance = verify_action_receipt_assurance(
                        verification_report=report,
                        captured_trace=trace,
                        required_actions=required_actions,
                        receipt_packages=backend_receipt_packages,
                        expected_run_id=expected_observer_run_id,
                        expected_task_id=contract.get("task_id"),
                        expected_contract_sha256=contract_sha256(contract),
                        expected_policy=expected_backend_policy,
                        trusted_issuer_public_keys=trusted_backend_issuer_public_keys,
                        trusted_source_systems=trusted_backend_source_systems,
                    )
                except Exception as exc:
                    assurance = {
                        "schema": "ghostcap.action-receipt-assurance.v1",
                        "status": "invalid",
                        "required_action_count": len(declared_actions),
                        "verified_action_count": 0,
                        "missing_actions": [],
                        "invalid_actions": [],
                        "unclaimed_receipt_count": len(backend_receipt_packages),
                        "execution_assured": False,
                        "task_strict_success": report.get("strict_success") is True,
                        "affects_strict_success": False,
                        "verification_error_type": type(exc).__name__,
                    }
            assurance["observer_evidence_verified"] = complete
            assurance["observer_bound_execution_assured"] = bool(
                complete and assurance.get("execution_assured") is True
            )
            if not complete:
                assurance["observer_binding_error"] = (
                    "backend receipt is not considered observer-bound because the signed "
                    "observer stream is incomplete or does not reconcile with the SDK trace"
                )
                assurance["execution_assured"] = False
            report["action_receipt_assurance"] = assurance
            report["observer_bound_execution_assured"] = (
                assurance["observer_bound_execution_assured"]
            )
        elif backend_receipt_packages or receipt_extraction_error is not None:
            # A returned signed action receipt without a contract-declared
            # obligation is not silently accepted as a claimed protected write.
            report["action_receipt_assurance"] = {
                "schema": "ghostcap.action-receipt-assurance.v1",
                "status": "invalid",
                "required_action_count": 0,
                "verified_action_count": 0,
                "missing_actions": [],
                "invalid_actions": [],
                "unclaimed_receipt_count": len(backend_receipt_packages),
                "execution_assured": False,
                "task_strict_success": report.get("strict_success") is True,
                "affects_strict_success": False,
                "receipt_extraction_error_type": receipt_extraction_error,
                "interpretation": (
                    "A backend action receipt was returned without a matching "
                    "contract-declared required_backend_actions obligation."
                ),
            }
            report["observer_bound_execution_assured"] = False
        declared_stripe_actions = contract.get("required_stripe_actions", [])
        if type(declared_stripe_actions) is list and declared_stripe_actions:
            missing_configuration = []
            if expected_stripe_policy is None:
                missing_configuration.append("expected_stripe_policy")
            if expected_stripe_api_key_mode not in {"test", "live"}:
                missing_configuration.append("expected_stripe_api_key_mode")
            if trusted_stripe_issuer_public_keys is None:
                missing_configuration.append("trusted_stripe_issuer_public_keys")
            if trusted_stripe_source_systems is None:
                missing_configuration.append("trusted_stripe_source_systems")
            if trusted_stripe_resource_bindings is None:
                missing_configuration.append("trusted_stripe_resource_bindings")
            if receipt_extraction_error is not None or missing_configuration:
                stripe_assurance = {
                    "schema": "ghostcap.stripe-action-receipt-assurance.v1",
                    "status": "invalid" if receipt_extraction_error else "not_configured",
                    "required_action_count": len(declared_stripe_actions),
                    "verified_action_count": 0,
                    "succeeded_action_count": 0,
                    "missing_actions": [],
                    "invalid_actions": [],
                    "unclaimed_receipt_count": len(stripe_receipt_packages),
                    "execution_assured": False,
                    "task_strict_success": report.get("strict_success") is True,
                    "affects_strict_success": False,
                    "configuration_errors": missing_configuration,
                }
                if receipt_extraction_error is not None:
                    stripe_assurance["receipt_extraction_error_type"] = receipt_extraction_error
            else:
                try:
                    required_stripe_actions = build_required_stripe_actions_from_contract(
                        contract,
                        trace,
                        expected_run_id=expected_observer_run_id,
                    )
                    stripe_assurance = verify_stripe_action_receipt_assurance(
                        verification_report=report,
                        captured_trace=trace,
                        required_actions=required_stripe_actions,
                        receipt_packages=stripe_receipt_packages,
                        expected_run_id=expected_observer_run_id,
                        expected_task_id=contract.get("task_id"),
                        expected_contract_sha256=contract_sha256(contract),
                        expected_policy=expected_stripe_policy,
                        expected_api_key_mode=expected_stripe_api_key_mode,
                        trusted_resource_bindings=trusted_stripe_resource_bindings,
                        trusted_issuer_public_keys=trusted_stripe_issuer_public_keys,
                        trusted_source_systems=trusted_stripe_source_systems,
                    )
                except Exception as exc:
                    stripe_assurance = {
                        "schema": "ghostcap.stripe-action-receipt-assurance.v1",
                        "status": "invalid",
                        "required_action_count": len(declared_stripe_actions),
                        "verified_action_count": 0,
                        "succeeded_action_count": 0,
                        "missing_actions": [],
                        "invalid_actions": [],
                        "unclaimed_receipt_count": len(stripe_receipt_packages),
                        "execution_assured": False,
                        "task_strict_success": report.get("strict_success") is True,
                        "affects_strict_success": False,
                        "verification_error_type": type(exc).__name__,
                    }
            stripe_assurance["observer_evidence_verified"] = complete
            stripe_bound = bool(
                complete and stripe_assurance.get("execution_assured") is True
            )
            stripe_assurance["observer_bound_execution_assured"] = stripe_bound
            if not complete:
                stripe_assurance["execution_assured"] = False
                stripe_assurance["observer_binding_error"] = (
                    "Stripe receipt is not considered observer-bound because the signed "
                    "observer stream is incomplete or does not reconcile with the SDK trace"
                )
            report["stripe_action_receipt_assurance"] = stripe_assurance
            report["observer_bound_stripe_execution_assured"] = stripe_bound
            if type(declared_actions) is list and declared_actions:
                report["observer_bound_execution_assured"] = bool(
                    report.get("observer_bound_execution_assured") is True and stripe_bound
                )
            else:
                report["observer_bound_execution_assured"] = stripe_bound
        elif stripe_receipt_packages:
            report["stripe_action_receipt_assurance"] = {
                "schema": "ghostcap.stripe-action-receipt-assurance.v1",
                "status": "invalid",
                "required_action_count": 0,
                "verified_action_count": 0,
                "succeeded_action_count": 0,
                "missing_actions": [],
                "invalid_actions": [],
                "unclaimed_receipt_count": len(stripe_receipt_packages),
                "execution_assured": False,
                "task_strict_success": report.get("strict_success") is True,
                "affects_strict_success": False,
                "interpretation": (
                    "A Stripe refund receipt was returned without a matching "
                    "contract-declared required_stripe_actions obligation."
                ),
            }
            report["observer_bound_stripe_execution_assured"] = False
            report["observer_bound_execution_assured"] = False
        return report
