"""Provider-independent callable interception for GHOSTCAP.

Wrap the actual callable registered with an agent framework or host tool
registry. The host supplies identity and call-ID resolvers backed by its own
authenticated request/session context (for example, ContextVars). The model
never supplies principal, tenant, run, or replay identity through tool input.

This layer is only authoritative for invocations that reach the wrapped
callable. It cannot intercept hosted provider tools, unwrapped callables,
sibling registries, direct function references, or alternate API routes.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import threading
from dataclasses import dataclass
from functools import wraps
from typing import Any, Callable, Mapping

from .authorization import ActionAuthorizationGate, AuthorizationDecision, ToolAuthorizationError
from .effect_attestation import create_effect_attestation
from .recorder import TraceRecorder


MAX_ARGUMENT_BYTES = 131072


@dataclass(frozen=True)
class AuthenticatedExecutionIdentity:
    """Host-authenticated principal and run scope for one tool invocation.

    Construct only from a verified host identity/session. Never construct this
    object from model output, tool arguments, prompt text, or an unverified
    request header.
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


IdentityResolver = Callable[[], AuthenticatedExecutionIdentity]
CallIdResolver = Callable[[], str]
ArgumentsResolver = Callable[[tuple[Any, ...], dict[str, Any]], dict[str, Any]]
StateSnapshot = Callable[[AuthenticatedExecutionIdentity, str, dict[str, Any]], Any]
EffectObserver = Callable[
    [
        AuthenticatedExecutionIdentity,
        str,
        dict[str, Any],
        dict[str, Any] | None,
        dict[str, Any] | None,
        dict[str, Any],
    ],
    Any,
]


async def _invoke_async(callback: Callable[..., Any], *args: Any) -> Any:
    """Invoke sync callbacks away from the event loop and support async ones."""
    if inspect.iscoroutinefunction(callback):
        return await callback(*args)
    result = await asyncio.to_thread(callback, *args)
    return await result if inspect.isawaitable(result) else result


def _json_object(value: Any, label: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise ValueError(f"{label} must be a JSON object")
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    if len(encoded) > MAX_ARGUMENT_BYTES:
        raise ValueError(f"{label} exceeds the 128 KiB GHOSTCAP limit")
    # Round-trip so mutable/opaque nested values cannot mutate after decision.
    return json.loads(encoded)


def _safe_result(value: Any) -> dict[str, Any]:
    """Serialize bounded JSON result data without retaining arbitrary objects."""
    try:
        encoded = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        if len(encoded) > MAX_ARGUMENT_BYTES:
            raise ValueError("tool result exceeds the trace limit")
        detached = json.loads(encoded)
        return detached if type(detached) is dict else {"value": detached}
    except (TypeError, ValueError, RecursionError):
        return {
            "output_type": type(value).__name__,
            "serialization": "unavailable",
        }


def _default_arguments(
    signature: inspect.Signature,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> dict[str, Any]:
    """Bind a callable's real arguments without including host identity state."""
    bound = signature.bind(*args, **kwargs)
    bound.apply_defaults()
    output: dict[str, Any] = {}
    for name, parameter in signature.parameters.items():
        if name not in bound.arguments:
            continue
        value = bound.arguments[name]
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            if type(value) is not dict:
                raise ValueError("**kwargs tool arguments must be an object")
            output.update(value)
        elif parameter.kind is inspect.Parameter.VAR_POSITIONAL:
            output[name] = list(value)
        else:
            output[name] = value
    return _json_object(output, "tool arguments")


def _is_async_callable(function: Callable[..., Any]) -> bool:
    if inspect.iscoroutinefunction(function):
        return True
    call = getattr(function, "__call__", None)
    return inspect.iscoroutinefunction(call)


class ProviderIndependentExecutionBoundary:
    """Default-deny callable wrapper backed by the separately configured witness.

    Every wrapped call is authorized before snapshots, trace creation, or
    handler execution. Construction requires a decision witness and requires
    the gate to fail closed when that witness is unavailable. Configure the
    witness as a separately operated remote service for independent operation;
    this wrapper does not turn an in-process callback into an independent
    security boundary.

    For each framework, wrap the exact callable placed in its tool registry.
    Identity and call-ID resolvers should read host-owned request/session state.
    A ContextVar is a typical integration mechanism where frameworks do not
    pass their run context into user callables.
    """

    def __init__(
        self,
        gate: ActionAuthorizationGate,
        *,
        identity_resolver: IdentityResolver,
        call_id_resolver: CallIdResolver,
        recorder: TraceRecorder | None = None,
        arguments_resolver: ArgumentsResolver | None = None,
        state_snapshot: StateSnapshot | None = None,
        effect_observer: EffectObserver | None = None,
        effect_attestation_key: bytes | str | None = None,
        require_independent_witness: bool = True,
    ) -> None:
        if not isinstance(gate, ActionAuthorizationGate):
            raise TypeError("gate must be an ActionAuthorizationGate")
        if not callable(identity_resolver):
            raise TypeError("identity_resolver must be callable")
        if not callable(call_id_resolver):
            raise TypeError("call_id_resolver must be callable")
        if arguments_resolver is not None and not callable(arguments_resolver):
            raise TypeError("arguments_resolver must be callable")
        for field, callback in (
            ("state_snapshot", state_snapshot),
            ("effect_observer", effect_observer),
        ):
            if callback is not None and not callable(callback):
                raise TypeError(f"{field} must be callable")
        if not isinstance(require_independent_witness, bool):
            raise TypeError("require_independent_witness must be a boolean")
        if require_independent_witness and (
            not gate.has_decision_witness or not gate.requires_decision_witness
        ):
            raise ValueError(
                "provider-independent execution requires a configured decision witness "
                "and require_decision_witness=True"
            )

        self._gate = gate
        self._identity_resolver = identity_resolver
        self._call_id_resolver = call_id_resolver
        self._arguments_resolver = arguments_resolver
        self._state_snapshot = state_snapshot
        self._effect_observer = effect_observer
        self._effect_attestation_key = effect_attestation_key
        self.recorder = recorder or TraceRecorder()
        self._owns_recorder = recorder is None
        if self._owns_recorder:
            self.recorder.begin_turn(1)
        self._authorization_events: list[dict[str, Any]] = []
        self._errors: list[dict[str, str]] = []
        self._lock = threading.RLock()

    @staticmethod
    def _sync_value(value: Any, label: str) -> Any:
        if inspect.isawaitable(value):
            close = getattr(value, "close", None)
            if callable(close):
                close()
            raise TypeError(f"{label} returned an awaitable for a synchronous tool")
        return value

    def _resolve_sync(
        self, args: tuple[Any, ...], kwargs: dict[str, Any], signature: inspect.Signature
    ) -> tuple[AuthenticatedExecutionIdentity, str, dict[str, Any]]:
        identity = self._sync_value(self._identity_resolver(), "identity_resolver")
        call_id = self._sync_value(self._call_id_resolver(), "call_id_resolver")
        if not isinstance(identity, AuthenticatedExecutionIdentity):
            raise PermissionError("identity_resolver did not return an authenticated identity")
        if type(call_id) is not str or not call_id or len(call_id) > 256:
            raise ValueError("call_id_resolver must return a non-empty string of at most 256 characters")
        if self._arguments_resolver is None:
            arguments = _default_arguments(signature, args, kwargs)
        else:
            arguments = self._sync_value(
                self._arguments_resolver(args, copy.deepcopy(kwargs)),
                "arguments_resolver",
            )
            arguments = _json_object(arguments, "tool arguments")
        return identity, call_id, arguments

    async def _resolve_async(
        self, args: tuple[Any, ...], kwargs: dict[str, Any], signature: inspect.Signature
    ) -> tuple[AuthenticatedExecutionIdentity, str, dict[str, Any]]:
        identity = await _invoke_async(self._identity_resolver)
        call_id = await _invoke_async(self._call_id_resolver)
        if not isinstance(identity, AuthenticatedExecutionIdentity):
            raise PermissionError("identity_resolver did not return an authenticated identity")
        if type(call_id) is not str or not call_id or len(call_id) > 256:
            raise ValueError("call_id_resolver must return a non-empty string of at most 256 characters")
        if self._arguments_resolver is None:
            arguments = _default_arguments(signature, args, kwargs)
        else:
            arguments = await _invoke_async(
                self._arguments_resolver, args, copy.deepcopy(kwargs)
            )
            arguments = _json_object(arguments, "tool arguments")
        return identity, call_id, arguments

    @staticmethod
    def _trace_call_id(identity: AuthenticatedExecutionIdentity, call_id: str) -> str:
        material = f"{identity.run_id}\0{call_id}".encode("utf-8")
        return "boundary:" + hashlib.sha256(material).hexdigest()[:40]

    def _record_error(self, tool: str, source: str, exc: BaseException) -> None:
        with self._lock:
            self._errors.append({
                "tool": tool,
                "source": source,
                "error_type": type(exc).__name__,
            })

    def _authorize(
        self,
        identity: AuthenticatedExecutionIdentity,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> AuthorizationDecision:
        decision = self._gate.authorize(
            run_id=identity.run_id,
            call_id=call_id,
            principal_id=identity.principal_id,
            tenant_id=identity.tenant_id,
            tool=tool,
            arguments=copy.deepcopy(arguments),
        )
        with self._lock:
            self._authorization_events.append(decision.to_dict())
        if decision.decision != "ALLOW":
            raise ToolAuthorizationError(decision)
        if not decision.witness_receipt:
            # This is a second guard in case the gate contract is changed later.
            raise ToolAuthorizationError(decision)
        return decision

    def _snapshot_sync(
        self,
        identity: AuthenticatedExecutionIdentity,
        tool: str,
        arguments: dict[str, Any],
        phase: str,
    ) -> dict[str, Any] | None:
        if self._state_snapshot is None:
            return None
        try:
            value = self._sync_value(
                self._state_snapshot(identity, tool, copy.deepcopy(arguments)),
                "state_snapshot",
            )
            return _json_object(value, f"{phase} state snapshot")
        except Exception as exc:
            self._record_error(tool, f"{phase}_state_snapshot", exc)
            return None

    async def _snapshot_async(
        self,
        identity: AuthenticatedExecutionIdentity,
        tool: str,
        arguments: dict[str, Any],
        phase: str,
    ) -> dict[str, Any] | None:
        if self._state_snapshot is None:
            return None
        try:
            value = await _invoke_async(
                self._state_snapshot, identity, tool, copy.deepcopy(arguments)
            )
            return _json_object(value, f"{phase} state snapshot")
        except Exception as exc:
            self._record_error(tool, f"{phase}_state_snapshot", exc)
            return None

    def _observe_sync(
        self,
        identity: AuthenticatedExecutionIdentity,
        tool: str,
        arguments: dict[str, Any],
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
        result: dict[str, Any],
    ) -> list[dict[str, Any]] | None:
        if self._effect_observer is None:
            return None
        try:
            observed = self._sync_value(
                self._effect_observer(
                    identity, tool, copy.deepcopy(arguments),
                    copy.deepcopy(before), copy.deepcopy(after), copy.deepcopy(result),
                ),
                "effect_observer",
            )
            return self._validate_effects(observed)
        except Exception as exc:
            self._record_error(tool, "effect_observer", exc)
            return None

    async def _observe_async(
        self,
        identity: AuthenticatedExecutionIdentity,
        tool: str,
        arguments: dict[str, Any],
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
        result: dict[str, Any],
    ) -> list[dict[str, Any]] | None:
        if self._effect_observer is None:
            return None
        try:
            observed = await _invoke_async(
                self._effect_observer,
                identity, tool, copy.deepcopy(arguments),
                copy.deepcopy(before), copy.deepcopy(after), copy.deepcopy(result),
            )
            return self._validate_effects(observed)
        except Exception as exc:
            self._record_error(tool, "effect_observer", exc)
            return None

    @staticmethod
    def _validate_effects(observed: Any) -> list[dict[str, Any]] | None:
        if observed is None:
            return None
        if not isinstance(observed, list) or any(
            not isinstance(item, dict)
            or type(item.get("path")) is not str
            or not item["path"]
            for item in observed
        ):
            raise ValueError("effect_observer must return None or effect objects with paths")
        return _json_object({"items": observed}, "effect observations")["items"]

    def _attest(
        self,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
        ok: bool,
        result: dict[str, Any],
        effects: list[dict[str, Any]] | None,
    ) -> dict[str, Any] | None:
        if effects is None:
            return None
        if before is None or after is None:
            self._record_error(tool, "effect_attestation", ValueError("state snapshots unavailable"))
            return None
        if self._effect_attestation_key is None:
            self._record_error(tool, "effect_attestation", ValueError("signing key not configured"))
            return None
        try:
            return create_effect_attestation(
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
            self._record_error(tool, "effect_attestation", exc)
            return None

    def _record_call(
        self,
        trace_call_id: str,
        tool: str,
        arguments: dict[str, Any],
        before: dict[str, Any] | None,
    ) -> None:
        # Trace persistence failure is pre-dispatch and therefore blocks execution.
        self.recorder.record_tool_call(
            trace_call_id,
            tool,
            copy.deepcopy(arguments),
            **({"state_before": before} if before is not None else {}),
        )

    def _record_result(
        self,
        trace_call_id: str,
        tool: str,
        ok: bool,
        result: dict[str, Any],
        effects: list[dict[str, Any]] | None,
        receipt: dict[str, Any] | None,
    ) -> None:
        try:
            self.recorder.record_tool_result(
                trace_call_id,
                ok=ok,
                result=result,
                **({"effects": effects} if effects is not None else {}),
                **({"effect_attestation": receipt} if receipt is not None else {}),
            )
        except Exception as exc:
            # The actual handler has already returned/raised. Do not mask it.
            self._record_error(tool, "trace_result_recording", exc)

    def _finalize_sync(
        self,
        *,
        identity: AuthenticatedExecutionIdentity,
        call_id: str,
        trace_call_id: str,
        tool: str,
        arguments: dict[str, Any],
        before: dict[str, Any] | None,
        raw_result: Any = None,
        error: BaseException | None = None,
    ) -> None:
        after = self._snapshot_sync(identity, tool, arguments, "after")
        ok = error is None
        result = _safe_result(raw_result) if ok else {
            "outcome": "exception",
            "error_type": type(error).__name__,
        }
        effects = self._observe_sync(identity, tool, arguments, before, after, result)
        receipt = self._attest(trace_call_id, tool, arguments, before, after, ok, result, effects)
        self._record_result(trace_call_id, tool, ok, result, effects, receipt)

    async def _finalize_async(
        self,
        *,
        identity: AuthenticatedExecutionIdentity,
        trace_call_id: str,
        tool: str,
        arguments: dict[str, Any],
        before: dict[str, Any] | None,
        raw_result: Any = None,
        error: BaseException | None = None,
    ) -> None:
        after = await self._snapshot_async(identity, tool, arguments, "after")
        ok = error is None
        result = _safe_result(raw_result) if ok else {
            "outcome": "exception",
            "error_type": type(error).__name__,
        }
        effects = await self._observe_async(identity, tool, arguments, before, after, result)
        receipt = self._attest(trace_call_id, tool, arguments, before, after, ok, result, effects)
        self._record_result(trace_call_id, tool, ok, result, effects, receipt)

    def wrap(self, tool: str, handler: Callable[..., Any]) -> Callable[..., Any]:
        """Return a signature-preserving callable wrapper for an agent tool.

        Register the returned callable—not the original handler—with the
        framework. Resolvers should use host-owned request/session state, never
        the tool's JSON arguments. Async handlers support async resolvers,
        snapshots, observers, and independent witnesses.
        """
        if type(tool) is not str or not tool or len(tool) > 256:
            raise ValueError("tool must be a non-empty bounded string")
        if not callable(handler):
            raise TypeError("handler must be callable")
        try:
            signature = inspect.signature(handler)
        except (TypeError, ValueError) as exc:
            raise TypeError("handler must expose an inspectable signature") from exc
        trace_id_limit = 256

        if _is_async_callable(handler):
            @wraps(handler)
            async def async_wrapped(*args: Any, **kwargs: Any) -> Any:
                identity, call_id, arguments = await self._resolve_async(args, kwargs, signature)
                decision = await asyncio.to_thread(self._authorize, identity, call_id, tool, arguments)
                trace_call_id = self._trace_call_id(identity, call_id)
                before = await self._snapshot_async(identity, tool, arguments, "before")
                self._record_call(trace_call_id, tool, arguments, before)
                try:
                    raw_result = await handler(*args, **kwargs)
                except BaseException as exc:
                    await self._finalize_async(
                        identity=identity,
                        trace_call_id=trace_call_id,
                        tool=tool,
                        arguments=arguments,
                        before=before,
                        error=exc,
                    )
                    raise
                await self._finalize_async(
                    identity=identity,
                    trace_call_id=trace_call_id,
                    tool=tool,
                    arguments=arguments,
                    before=before,
                    raw_result=raw_result,
                )
                return raw_result

            setattr(async_wrapped, "__ghostcap_execution_boundary__", self)
            setattr(async_wrapped, "__ghostcap_tool_name__", tool)
            return async_wrapped

        @wraps(handler)
        def sync_wrapped(*args: Any, **kwargs: Any) -> Any:
            identity, call_id, arguments = self._resolve_sync(args, kwargs, signature)
            self._authorize(identity, call_id, tool, arguments)
            trace_call_id = self._trace_call_id(identity, call_id)
            before = self._snapshot_sync(identity, tool, arguments, "before")
            self._record_call(trace_call_id, tool, arguments, before)
            try:
                raw_result = handler(*args, **kwargs)
            except BaseException as exc:
                self._finalize_sync(
                    identity=identity,
                    call_id=call_id,
                    trace_call_id=trace_call_id,
                    tool=tool,
                    arguments=arguments,
                    before=before,
                    error=exc,
                )
                raise
            self._finalize_sync(
                identity=identity,
                call_id=call_id,
                trace_call_id=trace_call_id,
                tool=tool,
                arguments=arguments,
                before=before,
                raw_result=raw_result,
            )
            return raw_result

        setattr(sync_wrapped, "__ghostcap_execution_boundary__", self)
        setattr(sync_wrapped, "__ghostcap_tool_name__", tool)
        return sync_wrapped

    def wrap_registry(
        self, tools: Mapping[str, Callable[..., Any]]
    ) -> dict[str, Callable[..., Any]]:
        """Wrap every entry in a tool registry and return a detached mapping."""
        if not isinstance(tools, Mapping) or not tools:
            raise ValueError("tools must be a non-empty mapping")
        return {name: self.wrap(name, handler) for name, handler in tools.items()}

    def begin_turn(self, turn_index: int, *, visible_call_ids: list[str] | None = None) -> None:
        """Open a model turn and mark only results the host actually exposed."""
        self.recorder.begin_turn(turn_index, visible_call_ids=visible_call_ids)

    def to_trace(self) -> list[dict[str, Any]]:
        return self.recorder.to_list()

    def to_authorization_events(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._authorization_events)

    def to_adapter_errors(self) -> list[dict[str, str]]:
        with self._lock:
            return copy.deepcopy(self._errors)


def create_provider_independent_execution_boundary(
    gate: ActionAuthorizationGate,
    *,
    identity_resolver: IdentityResolver,
    call_id_resolver: CallIdResolver,
    recorder: TraceRecorder | None = None,
    arguments_resolver: ArgumentsResolver | None = None,
    state_snapshot: StateSnapshot | None = None,
    effect_observer: EffectObserver | None = None,
    effect_attestation_key: bytes | str | None = None,
    require_independent_witness: bool = True,
) -> ProviderIndependentExecutionBoundary:
    """Create a callable wrapper around a host's registered tools.

    A separate witness is mandatory by default. Set up the gate with the
    independently operated remote witness client's record-decision method and
    `require_decision_witness=True`.
    """
    return ProviderIndependentExecutionBoundary(
        gate,
        identity_resolver=identity_resolver,
        call_id_resolver=call_id_resolver,
        recorder=recorder,
        arguments_resolver=arguments_resolver,
        state_snapshot=state_snapshot,
        effect_observer=effect_observer,
        effect_attestation_key=effect_attestation_key,
        require_independent_witness=require_independent_witness,
    )
