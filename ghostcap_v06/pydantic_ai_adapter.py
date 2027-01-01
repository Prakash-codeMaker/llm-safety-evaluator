"""Optional adapter for Pydantic AI v2.84.0 tool lifecycle hooks.

This adapter captures tool call/result events and model-request visibility using
Pydantic AI's documented lifecycle hooks. It is per-run: pass a fresh
`PydanticAITraceContext` as `deps` for each agent run.

Effect annotations are intentionally omitted unless another independently
configured observer supplies them. The adapter never infers that a tool had no
side effects from a successful result or a tool self-report.
"""
from __future__ import annotations


from dataclasses import asdict, is_dataclass
from decimal import Decimal
from enum import Enum
import json
from typing import Mapping


def _json_value(value: Any) -> Any:
    """Convert common structured outputs to JSON values without stringifying."""
    if hasattr(value, "model_dump") and callable(value.model_dump):
        return _json_value(value.model_dump(mode="json"))
    if is_dataclass(value) and not isinstance(value, type):
        return _json_value(asdict(value))
    if isinstance(value, Enum):
        return _json_value(value.value)
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, Mapping):
        converted = {}
        for key, child in value.items():
            if type(key) is not str:
                raise TypeError(
                    "GHOSTCAP raw mapping keys must be built-in strings; "
                    "serialize structured models with model_dump(mode='json')"
                )
            converted[key] = _json_value(child)
        return converted
    if isinstance(value, (list, tuple)):
        return [_json_value(child) for child in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(
        "unsupported Pydantic AI tool result type for GHOSTCAP trace: "
        f"{type(value).__name__}"
    )


def _result_object(value: Any) -> dict[str, Any]:
    encoded = _json_value(value)
    result = encoded if isinstance(encoded, dict) else {"value": encoded}
    # Reject NaN, Infinity, and anything else outside strict JSON.
    json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return result

def _serialize_tool_result(value: Any) -> tuple[dict[str, Any], bool, Exception | None]:
    """Return a trace-safe result and whether serialization was complete.

    The wrapped business tool may have completed successfully even when its
    return value cannot be represented as strict JSON. Keep that execution
    fact separate from the capture status so the scorer fails closed.
    """
    try:
        return _result_object(value), True, None
    except Exception as error:
        # Custom model_dump implementations may raise other ordinary exceptions.
        return {
            "outcome": "result_not_serialized",
            "result_type": type(value).__name__,
            "execution_status": "succeeded",
            "serialization_status": "failed",
        }, False, error

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from threading import RLock
from typing import Any

from .effect_observation import EffectObservationCoordinator
from .recorder import TraceRecorder

PreflightCheck = Callable[[Any, str, Mapping[str, Any]], bool | Any]
StateSnapshot = Callable[[], Mapping[str, Any]]
EffectObserver = Callable[
    [str, dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]],
    list[dict[str, Any]] | None,
]


@dataclass
class PydanticAITraceContext:
    """Per-run adapter state; create one instance for every `Agent.run` call.

    `trusted_context` is supplied by the host application and is passed only
    to the optional preflight callback. It is not copied into the trace.
    """

    trusted_context: Any = None
    recorder: TraceRecorder = field(default_factory=TraceRecorder)
    turn_index: int = 0
    instrumentation_errors: list[dict[str, str]] = field(default_factory=list)
    state_snapshot: StateSnapshot | None = field(default=None, repr=False)
    effect_observer: EffectObserver | None = field(default=None, repr=False)
    _pending_result_ids: set[str] = field(default_factory=set, repr=False)
    _state_before: dict[str, dict[str, Any] | None] = field(default_factory=dict, repr=False)
    _effect_observation: EffectObservationCoordinator = field(default_factory=EffectObservationCoordinator, repr=False)
    _lock: RLock = field(default_factory=RLock, repr=False)

    def __post_init__(self) -> None:
        if (self.state_snapshot is None) != (self.effect_observer is None):
            raise ValueError("state_snapshot and effect_observer must be supplied together")

    def _diagnostic(self, stage: str, call_id: str | None, error: BaseException) -> None:
        with self._lock:
            item = {"stage": stage, "error_type": type(error).__name__}
            if call_id:
                item["call_id"] = call_id
            self.instrumentation_errors.append(item)

    def _mark_result_pending(self, call_id: str) -> None:
        with self._lock:
            self._pending_result_ids.add(call_id)

    def _snapshot_before(self, call_id: str) -> dict[str, Any] | None:
        if self.state_snapshot is None:
            return None
        try:
            snapshot = _json_value(self.state_snapshot())
            if not isinstance(snapshot, dict):
                raise TypeError("state_snapshot must return a mapping/object")
            json.dumps(snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except Exception as error:
            self._diagnostic("state_snapshot_before", call_id, error)
            snapshot = None
        with self._lock:
            self._state_before[call_id] = snapshot
        return snapshot

    def _record_tool_result(
        self,
        call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        ok: bool,
        result: dict[str, Any],
        capture_status: str = "complete",
    ) -> None:
        def observe_effects() -> list[dict[str, Any]] | None:
            effects = None
            if self.state_snapshot is None or self.effect_observer is None:
                return None
            with self._lock:
                before = self._state_before.pop(call_id, None)
            if before is None:
                self._diagnostic("effect_observer_missing_before_snapshot", call_id, RuntimeError())
                return None
            try:
                after_value = _json_value(self.state_snapshot())
                if not isinstance(after_value, dict):
                    raise TypeError("state_snapshot must return a mapping/object")
                json.dumps(after_value, sort_keys=True, separators=(",", ":"), allow_nan=False)
                observed = self.effect_observer(
                    tool_name, dict(arguments), before, after_value, result
                )
                if observed is not None:
                    if not isinstance(observed, list):
                        raise TypeError("effect_observer must return a list or None")
                    for item in observed:
                        if (not isinstance(item, dict)
                                or not isinstance(item.get("path"), str)
                                or not item["path"]):
                            raise ValueError("each effect must contain a non-empty path")
                        json.dumps(item, sort_keys=True, separators=(",", ":"), allow_nan=False)
                    effects = observed
            except Exception as error:
                self._diagnostic("effect_observer", call_id, error)
            return effects

        effects = None
        if self.state_snapshot is not None and self.effect_observer is not None:
            effects, concurrent = self._effect_observation.complete(call_id, observe_effects)
            if concurrent:
                with self._lock:
                    self._state_before.pop(call_id, None)
                self._diagnostic(
                    "effect_observation_concurrent_tool_calls", call_id, RuntimeError()
                )
        else:
            self._effect_observation.abort(call_id)
        try:
            self.recorder.record_tool_result(
                call_id, ok=ok, result=result, effects=effects, capture_status=capture_status,
            )
            self._mark_result_pending(call_id)
        except Exception as error:
            self._diagnostic("tool_result", call_id, error)


def create_pydantic_ai_hooks(*, preflight_check: PreflightCheck | None = None):
    """Create Pydantic AI Hooks for a GHOSTCAP-instrumented agent.

    The optional preflight_check runs after argument validation and before
    the tool function. It receives (trusted_context, tool_name, arguments).
    Only the literal boolean True permits execution; False raises
    SkipToolExecution and the wrapped function is not entered. If omitted,
    this adapter is observational only and does not block tools.

    The adapter uses Pydantic AI's complete wrap_tool_execute lifecycle for ordinary function tools with object/dict arguments.
    JSON-compatible tool results (including arrays, scalars, dataclasses, Enum,
    Decimal and Pydantic models) are normalized without stringification. Raw
    mappings require exact built-in string keys; Pydantic models use their
    JSON-mode export for nested Enum-key normalization. An unsupported result
    is recorded as a failed trace result with a diagnostic, so strict scoring
    cannot treat incomplete serialization as a compliant result. Native/hosted tools that bypass Pydantic AI function-tool hooks
    are outside this adapter's coverage.
    """
    try:
        from pydantic_ai.capabilities import Hooks
        from pydantic_ai.exceptions import SkipToolExecution
        from pydantic_ai.messages import ModelRequest, ToolReturnPart
    except ImportError as exc:  # pragma: no cover - exercised without the optional extra
        raise ImportError(
            "Pydantic AI adapter requires ghostcap-eval[pydantic-ai] (pydantic-ai-slim==2.84.0)"
        ) from exc

    hooks = Hooks()

    def run_state(ctx: Any) -> PydanticAITraceContext:
        state = getattr(ctx, "deps", None)
        if not isinstance(state, PydanticAITraceContext):
            raise TypeError(
                "PydanticAITraceContext is required; pass a fresh instance as deps= for each run"
            )
        return state

    @hooks.on.before_model_request
    async def capture_model_request(ctx: Any, request_context: Any) -> Any:
        state = run_state(ctx)
        visible_from_request: list[str] = []
        visible_seen: set[str] = set()
        for message in request_context.messages:
            if not isinstance(message, ModelRequest):
                continue
            for part in message.parts:
                if isinstance(part, ToolReturnPart):
                    call_id = part.tool_call_id
                    if call_id not in visible_seen:
                        visible_seen.add(call_id)
                        visible_from_request.append(call_id)

        with state._lock:
            visible_call_ids = [
                call_id for call_id in visible_from_request
                if call_id in state._pending_result_ids
            ]
            next_turn = state.turn_index + 1
            # Mark only results present in the message list delivered to this hook.
            state.recorder.begin_turn(next_turn, visible_call_ids=visible_call_ids)
            state.turn_index = next_turn
            state._pending_result_ids.difference_update(visible_call_ids)
        return request_context

    @hooks.on.before_tool_execute
    async def capture_tool_call(
        ctx: Any, *, call: Any, tool_def: Any, args: dict[str, Any]
    ) -> dict[str, Any]:
        state = run_state(ctx)
        if preflight_check is None:
            return args
        try:
            decision = preflight_check(state.trusted_context, call.tool_name, dict(args))
            if inspect.isawaitable(decision):
                decision = await decision
        except Exception:
            raise
        if decision is True:
            return args
        if decision is not False:
            raise TypeError("preflight_check must return the literal bool True or False")
        raise SkipToolExecution({"ghostcap_preflight": "denied"})

    @hooks.on.tool_execute
    async def capture_tool_lifecycle(
        ctx: Any, *, call: Any, tool_def: Any, args: dict[str, Any], handler: Any
    ) -> Any:
        """Capture the complete tool lifecycle, including recovered errors and skips."""
        state = run_state(ctx)
        call_id = getattr(call, "tool_call_id", None)
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("Pydantic AI ToolCallPart.tool_call_id is required")

        if state.state_snapshot is not None:
            state._effect_observation.begin(call_id)
        state_before = state._snapshot_before(call_id)
        try:
            state.recorder.record_tool_call(
                call_id, tool_def.name, dict(args), state_before=state_before
            )
        except Exception:
            with state._lock:
                state._state_before.pop(call_id, None)
            if state.state_snapshot is not None:
                state._effect_observation.abort(call_id)
            raise
        try:
            result = await handler(args)
        except SkipToolExecution:
            state._record_tool_result(
                call_id, tool_def.name, dict(args), ok=False,
                result={"outcome": "blocked_before_tool_execution"},
            )
            raise
        except BaseException as error:
            # Cancellation and interruption can happen after a partial commit.
            # Observe the state boundary, retain the failure, then propagate the
            # original BaseException without converting it to a successful result.
            state._record_tool_result(
                call_id, tool_def.name, dict(args), ok=False,
                result={"error_type": type(error).__name__},
            )
            raise

        recorded_result, result_capture_ok, serialization_error = _serialize_tool_result(result)
        if serialization_error is not None:
            state._diagnostic("tool_result", call_id, serialization_error)
        state._record_tool_result(
            call_id, tool_def.name, dict(args), ok=result_capture_ok, result=recorded_result,
            capture_status="complete" if result_capture_ok else "failed",
        )
        return result

    return hooks
