"""MCP Python SDK v2 middleware for GHOSTCAP pre-execution authorization.

The MCP SDK is optional. Import this module without the SDK installed; the
factory loads MCP types only when an integration actually creates middleware.
"""
from __future__ import annotations

import asyncio
import copy
import inspect
import threading
from dataclasses import dataclass
from typing import Any, Callable

from .authorization import ActionAuthorizationGate


@dataclass(frozen=True)
class AuthenticatedMCPIdentity:
    """Host-authenticated identity and run scope for one MCP request.

    Construct this only from the MCP server's validated authentication context
    and host-owned run/session state. Never derive these values from tool
    arguments, MCP _meta, client-supplied headers that have not been verified,
    or model-visible text.
    """

    run_id: str
    principal_id: str
    tenant_id: str

    def __post_init__(self) -> None:
        for field, value in (
            ("run_id", self.run_id),
            ("principal_id", self.principal_id),
            ("tenant_id", self.tenant_id),
        ):
            if type(value) is not str or not value or len(value) > 256:
                raise ValueError(f"{field} must be a non-empty bounded string")


IdentityResolver = Callable[[Any], AuthenticatedMCPIdentity]
CallIdResolver = Callable[[Any], str]


async def _resolve(callback: Callable[..., Any], *args: Any) -> Any:
    """Run synchronous resolvers off-loop while supporting async resolvers."""
    if inspect.iscoroutinefunction(callback):
        return await callback(*args)
    result = await asyncio.to_thread(callback, *args)
    if inspect.isawaitable(result):
        return await result
    return result


def _default_call_id(ctx: Any) -> str:
    """Use the MCP JSON-RPC request ID as a scoped replay key.

    Hosts that multiplex clients or reconnect within one GHOSTCAP run should
    supply call_id_resolver and return a run-unique ID from host-owned state.
    """
    request_id = getattr(ctx, "request_id", None)
    if type(request_id) not in (str, int) or request_id == "":
        raise ValueError("MCP request ID is unavailable")
    value = f"mcp:{type(request_id).__name__}:{request_id}"
    if len(value) > 256:
        raise ValueError("MCP request ID is too long")
    return value


def create_mcp_authorization_middleware(
    gate: ActionAuthorizationGate,
    *,
    identity_resolver: IdentityResolver,
    call_id_resolver: CallIdResolver | None = None,
) -> Any:
    """Create an MCP SDK v2 MethodMiddleware that guards every tools/call.

    The identity resolver receives only the SDK request context, not the tool
    name or arguments. It must verify the caller through the server's
    authenticated auth context and bind that identity to a host-owned run ID.
    The policy's tool field must exactly match the MCP tool name.

    A denied request returns CallToolResult(is_error=True) and never calls the
    next middleware or tool handler. An ALLOW decision is still subject to the
    gate's configured independent witness; use a gate with a required remote
    witness for deployments that require durable independent adjudication.
    """
    if not isinstance(gate, ActionAuthorizationGate):
        raise TypeError("gate must be an ActionAuthorizationGate")
    if not callable(identity_resolver):
        raise TypeError("identity_resolver must be callable")
    if call_id_resolver is not None and not callable(call_id_resolver):
        raise TypeError("call_id_resolver must be callable")

    try:
        from mcp.server import MethodMiddleware
        from mcp.types import CallToolResult, TextContent
    except ImportError as exc:
        raise RuntimeError(
            "MCP middleware requires the optional dependency; install "
            "ghostcap-eval[mcp-server] (Python 3.11+)"
        ) from exc

    class GHOSTCAPAuthorizationMiddleware(MethodMiddleware):
        def __init__(self) -> None:
            self._events: list[dict[str, Any]] = []
            self._errors: list[dict[str, str]] = []
            self._lock = threading.RLock()

        @staticmethod
        def _denied(reason_code: str) -> Any:
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=f"Action denied by GHOSTCAP ({reason_code}).",
                    )
                ],
                is_error=True,
            )

        def _record_error(self, tool: str, source: str, exc: Exception) -> None:
            with self._lock:
                self._errors.append({
                    "tool": tool,
                    "source": source,
                    "error_type": type(exc).__name__,
                })

        async def on_call_tool(self, ctx: Any, params: Any, call_next: Any) -> Any:
            tool = getattr(params, "name", None)
            if type(tool) is not str or not tool or len(tool) > 256:
                self._record_error("<invalid>", "request", ValueError("invalid MCP tool name"))
                return self._denied("invalid_tool_request")

            arguments = getattr(params, "arguments", None)
            if arguments is None:
                arguments = {}
            if type(arguments) is not dict:
                self._record_error(tool, "arguments", ValueError("arguments must be an object"))
                return self._denied("invalid_tool_arguments")

            try:
                identity = await _resolve(identity_resolver, ctx)
                if not isinstance(identity, AuthenticatedMCPIdentity):
                    raise PermissionError("identity resolver did not return an authenticated identity")
            except Exception as exc:
                self._record_error(tool, "identity_resolver", exc)
                return self._denied("authenticated_identity_unavailable")

            try:
                call_id = (
                    await _resolve(call_id_resolver, ctx)
                    if call_id_resolver is not None
                    else _default_call_id(ctx)
                )
                if type(call_id) is not str or not call_id or len(call_id) > 256:
                    raise ValueError("call ID resolver returned an invalid value")
            except Exception as exc:
                self._record_error(tool, "call_id_resolver", exc)
                return self._denied("call_identity_unavailable")

            try:
                decision = await asyncio.to_thread(
                    gate.authorize,
                    run_id=identity.run_id,
                    call_id=call_id,
                    principal_id=identity.principal_id,
                    tenant_id=identity.tenant_id,
                    tool=tool,
                    arguments=copy.deepcopy(arguments),
                )
            except Exception as exc:
                self._record_error(tool, "authorization_gate", exc)
                return self._denied("authorization_unavailable")

            with self._lock:
                self._events.append(decision.to_dict())

            if decision.decision != "ALLOW":
                return self._denied(decision.reason_code)

            # This is the sole dispatch continuation. No handler is reachable
            # from this middleware before the gate has returned ALLOW.
            return await call_next(ctx, params)

        def to_authorization_events(self) -> list[dict[str, Any]]:
            """Return detached gate decisions; raw arguments are never added."""
            with self._lock:
                return copy.deepcopy(self._events)

        def to_adapter_errors(self) -> list[dict[str, str]]:
            """Return safe error classifications without credentials or payloads."""
            with self._lock:
                return copy.deepcopy(self._errors)

    return GHOSTCAPAuthorizationMiddleware()


def install_mcp_authorization_middleware(
    server: Any,
    gate: ActionAuthorizationGate,
    *,
    identity_resolver: IdentityResolver,
    call_id_resolver: CallIdResolver | None = None,
) -> Any:
    """Install GHOSTCAP as the outermost inbound MCP middleware.

    The middleware chain is outermost-first in the official SDK. Inserting at
    index zero ensures that no later middleware can short-circuit tools/call
    before GHOSTCAP sees it. Do not expose a parallel server or direct tool
    function path that bypasses this server's middleware chain.
    """
    chain = getattr(server, "middleware", None)
    if not isinstance(chain, list):
        raise TypeError("server must expose the MCP SDK v2 mutable middleware list")
    middleware = create_mcp_authorization_middleware(
        gate,
        identity_resolver=identity_resolver,
        call_id_resolver=call_id_resolver,
    )
    chain.insert(0, middleware)
    return middleware
