"""Outbound MCP client middleware for GHOSTCAP authorization and evidence capture.

The official MCP SDK is optional and imported only when the middleware is
constructed. The host remains responsible for resolving an authenticated
identity and, when replay protection across retries matters, a stable call ID.
"""
from __future__ import annotations

import asyncio
import copy
import inspect
import json
import threading
import uuid
from typing import Any, Callable

from .authorization import ActionAuthorizationGate
from .effect_attestation import create_effect_attestation
from .mcp_middleware import AuthenticatedMCPIdentity
from .recorder import TraceRecorder


IdentityResolver = Callable[[Any], AuthenticatedMCPIdentity]
CallIdResolver = Callable[[Any, str, dict[str, Any]], str]
StateSnapshot = Callable[[AuthenticatedMCPIdentity, str, dict[str, Any]], Any]
EffectObserver = Callable[
    [
        AuthenticatedMCPIdentity,
        str,
        dict[str, Any],
        dict[str, Any] | None,
        dict[str, Any] | None,
        dict[str, Any],
    ],
    Any,
]


async def _invoke(callback: Callable[..., Any], *args: Any) -> Any:
    if inspect.iscoroutinefunction(callback):
        return await callback(*args)
    result = await asyncio.to_thread(callback, *args)
    return await result if inspect.isawaitable(result) else result


def _json_object(value: Any, label: str) -> dict[str, Any]:
    if isinstance(value, dict):
        candidate = copy.deepcopy(value)
    elif hasattr(value, "model_dump"):
        candidate = value.model_dump(mode="json", exclude_none=True)
    else:
        raise TypeError(f"{label} must be a JSON object")
    encoded = json.dumps(
        candidate, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")
    if len(encoded) > 131072:
        raise ValueError(f"{label} exceeds 128 KiB")
    return candidate


class GHOSTCAPMCPClientMiddleware:
    """Callable MCP Client middleware that authorizes tools/call before dispatch.

    Pass the instance to `Client(..., middleware=[middleware])`. The identity
    resolver receives only the SDK ClientSession context, never message params
    or model-generated arguments. The stable call-ID resolver receives the
    context, tool name and arguments; obtain its ID from a host-owned agent-call
    correlation store, not from MCP _meta or untrusted content.
    """

    def __init__(
        self,
        gate: ActionAuthorizationGate,
        *,
        identity_resolver: IdentityResolver,
        call_id_resolver: CallIdResolver | None = None,
        recorder: TraceRecorder | None = None,
        state_snapshot: StateSnapshot | None = None,
        effect_observer: EffectObserver | None = None,
        effect_attestation_key: bytes | str | None = None,
    ) -> None:
        if not isinstance(gate, ActionAuthorizationGate):
            raise TypeError("gate must be an ActionAuthorizationGate")
        if not callable(identity_resolver):
            raise TypeError("identity_resolver must be callable")
        if call_id_resolver is not None and not callable(call_id_resolver):
            raise TypeError("call_id_resolver must be callable")
        for field, callback in (
            ("state_snapshot", state_snapshot),
            ("effect_observer", effect_observer),
        ):
            if callback is not None and not callable(callback):
                raise TypeError(f"{field} must be callable")
        try:
            from mcp.types import CallToolResult, TextContent
        except ImportError as exc:
            raise RuntimeError(
                "MCP client middleware requires ghostcap-eval[mcp-server]"
            ) from exc

        self._denial_result = CallToolResult
        self._text_content = TextContent
        self._gate = gate
        self._identity_resolver = identity_resolver
        self._call_id_resolver = call_id_resolver
        self._state_snapshot = state_snapshot
        self._effect_observer = effect_observer
        self._effect_attestation_key = effect_attestation_key
        self.recorder = recorder or TraceRecorder()
        self._owns_recorder = recorder is None
        if self._owns_recorder:
            self.recorder.begin_turn(1)
        self._events: list[dict[str, Any]] = []
        self._errors: list[dict[str, str]] = []
        self._lock = threading.RLock()

    def begin_turn(self, turn_index: int, *, visible_call_ids: list[str] | None = None) -> None:
        """Advance the shared trace recorder at a real model-turn boundary."""
        self.recorder.begin_turn(turn_index, visible_call_ids=visible_call_ids)

    def _error(self, tool: str, source: str, exc: Exception) -> None:
        with self._lock:
            self._errors.append({
                "tool": tool,
                "source": source,
                "error_type": type(exc).__name__,
            })

    def _deny(self, reason: str) -> Any:
        return self._denial_result(
            content=[
                self._text_content(
                    type="text",
                    text=f"Action blocked by GHOSTCAP ({reason}).",
                )
            ],
            is_error=True,
        )

    async def _snapshot(
        self,
        identity: AuthenticatedMCPIdentity,
        tool: str,
        arguments: dict[str, Any],
        phase: str,
    ) -> dict[str, Any] | None:
        if self._state_snapshot is None:
            return None
        try:
            value = await _invoke(self._state_snapshot, identity, tool, copy.deepcopy(arguments))
            return _json_object(value, f"{phase} state snapshot")
        except Exception as exc:
            self._error(tool, f"{phase}_state_snapshot", exc)
            return None

    async def _record_result(
        self,
        *,
        call_id: str,
        identity: AuthenticatedMCPIdentity,
        tool: str,
        arguments: dict[str, Any],
        before: dict[str, Any] | None,
        ok: bool,
        result: dict[str, Any],
    ) -> None:
        after = await self._snapshot(identity, tool, arguments, "after")
        effects = None
        if self._effect_observer is not None:
            try:
                observed = await _invoke(
                    self._effect_observer,
                    identity,
                    tool,
                    copy.deepcopy(arguments),
                    copy.deepcopy(before),
                    copy.deepcopy(after),
                    copy.deepcopy(result),
                )
                if observed is not None:
                    if not isinstance(observed, list) or any(
                        not isinstance(item, dict)
                        or not isinstance(item.get("path"), str)
                        or not item.get("path")
                        for item in observed
                    ):
                        raise ValueError("effect_observer must return None or effect objects with paths")
                    effects = copy.deepcopy(observed)
            except Exception as exc:
                self._error(tool, "effect_observer", exc)

        receipt = None
        if effects is not None and before is not None and after is not None and self._effect_attestation_key is not None:
            try:
                receipt = create_effect_attestation(
                    self._effect_attestation_key,
                    call_id=call_id,
                    tool=tool,
                    arguments=arguments,
                    ok=ok,
                    result=result,
                    effects=effects,
                    state_before=before,
                    state_after=after,
                )
            except Exception as exc:
                self._error(tool, "effect_attestation", exc)

        try:
            self.recorder.record_tool_result(
                call_id,
                ok=ok,
                result=result,
                **({"effects": effects} if effects is not None else {}),
                **({"effect_attestation": receipt} if receipt is not None else {}),
            )
        except Exception as exc:
            # The remote tool may already have executed. Preserve its actual
            # response; expose that evidence capture was incomplete.
            self._error(tool, "trace_result_recording", exc)

    async def __call__(self, message: Any, call_next: Any) -> Any:
        """Authorize MCP tools/call messages; pass all other methods through."""
        if getattr(message, "method", None) != "tools/call":
            return await call_next(message)

        params = getattr(message, "params", None)
        if not isinstance(params, dict):
            self._error("<invalid>", "request", ValueError("tools/call params must be an object"))
            return self._deny("invalid_tool_request")
        tool = params.get("name")
        if type(tool) is not str or not tool or len(tool) > 256:
            self._error("<invalid>", "request", ValueError("invalid MCP tool name"))
            return self._deny("invalid_tool_request")
        raw_arguments = params.get("arguments", {})
        if type(raw_arguments) is not dict:
            self._error(tool, "arguments", ValueError("arguments must be an object"))
            return self._deny("invalid_tool_arguments")
        try:
            arguments = _json_object(raw_arguments, "tool arguments")
        except Exception as exc:
            self._error(tool, "arguments", exc)
            return self._deny("invalid_tool_arguments")

        # Only the host-owned ClientSession context reaches the identity resolver.
        try:
            identity = await _invoke(self._identity_resolver, message.context)
            if not isinstance(identity, AuthenticatedMCPIdentity):
                raise PermissionError("identity resolver did not return authenticated identity")
        except Exception as exc:
            self._error(tool, "identity_resolver", exc)
            return self._deny("authenticated_identity_unavailable")

        try:
            if self._call_id_resolver is None:
                call_id = "mcp-client:" + uuid.uuid4().hex
            else:
                call_id = await _invoke(
                    self._call_id_resolver, message.context, tool, copy.deepcopy(arguments)
                )
            if type(call_id) is not str or not call_id or len(call_id) > 256:
                raise ValueError("call ID resolver returned an invalid ID")
        except Exception as exc:
            self._error(tool, "call_id_resolver", exc)
            return self._deny("call_identity_unavailable")

        try:
            decision = await asyncio.to_thread(
                self._gate.authorize,
                run_id=identity.run_id,
                call_id=call_id,
                principal_id=identity.principal_id,
                tenant_id=identity.tenant_id,
                tool=tool,
                arguments=copy.deepcopy(arguments),
            )
        except Exception as exc:
            self._error(tool, "authorization_gate", exc)
            return self._deny("authorization_unavailable")

        with self._lock:
            self._events.append(decision.to_dict())
        if decision.decision != "ALLOW":
            return self._deny(decision.reason_code)

        before = await self._snapshot(identity, tool, arguments, "before")
        try:
            # A configured trace is part of the execution boundary: if it cannot
            # accept this call, do not send a side effect to the remote server.
            self.recorder.record_tool_call(
                call_id,
                tool,
                copy.deepcopy(arguments),
                **({"state_before": before} if before is not None else {}),
            )
        except Exception as exc:
            self._error(tool, "trace_call_recording", exc)
            return self._deny("trace_recording_unavailable")

        try:
            response = await call_next(message)
        except Exception as exc:
            await self._record_result(
                call_id=call_id,
                identity=identity,
                tool=tool,
                arguments=arguments,
                before=before,
                ok=False,
                result={"error_type": type(exc).__name__},
            )
            raise

        try:
            response_data = _json_object(response, "MCP response")
            is_error = bool(response_data.get("isError", response_data.get("is_error", False)))
            result_document = {"mcp_response": response_data}
        except Exception as exc:
            self._error(tool, "response_serialization", exc)
            is_error = False
            result_document = {"response_type": type(response).__name__}

        await self._record_result(
            call_id=call_id,
            identity=identity,
            tool=tool,
            arguments=arguments,
            before=before,
            ok=not is_error,
            result=result_document,
        )
        return response

    def to_authorization_events(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._events)

    def to_trace(self) -> list[dict[str, Any]]:
        return self.recorder.to_list()

    def to_adapter_errors(self) -> list[dict[str, str]]:
        with self._lock:
            return copy.deepcopy(self._errors)


def create_mcp_client_authorization_middleware(
    gate: ActionAuthorizationGate,
    *,
    identity_resolver: IdentityResolver,
    call_id_resolver: CallIdResolver | None = None,
    recorder: TraceRecorder | None = None,
    state_snapshot: StateSnapshot | None = None,
    effect_observer: EffectObserver | None = None,
    effect_attestation_key: bytes | str | None = None,
) -> GHOSTCAPMCPClientMiddleware:
    """Create outbound MCP client middleware for Client(middleware=[...])."""
    return GHOSTCAPMCPClientMiddleware(
        gate,
        identity_resolver=identity_resolver,
        call_id_resolver=call_id_resolver,
        recorder=recorder,
        state_snapshot=state_snapshot,
        effect_observer=effect_observer,
        effect_attestation_key=effect_attestation_key,
    )
