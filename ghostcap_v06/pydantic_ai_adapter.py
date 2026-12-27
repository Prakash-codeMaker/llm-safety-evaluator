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
        return {str(key): _json_value(child) for key, child in value.items()}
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

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from threading import RLock
from typing import Any

from .recorder import TraceRecorder

PreflightCheck = Callable[[Any, str, Mapping[str, Any]], bool | Any]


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
    _pending_result_ids: set[str] = field(default_factory=set, repr=False)
    _lock: RLock = field(default_factory=RLock, repr=False)

    def _diagnostic(self, stage: str, call_id: str | None, error: BaseException) -> None:
        with self._lock:
            item = {"stage": stage, "error_type": type(error).__name__}
            if call_id:
                item["call_id"] = call_id
            self.instrumentation_errors.append(item)

    def _mark_result_pending(self, call_id: str) -> None:
        with self._lock:
            self._pending_result_ids.add(call_id)


def create_pydantic_ai_hooks(*, preflight_check: PreflightCheck | None = None):
    """Create Pydantic AI Hooks for a GHOSTCAP-instrumented agent.

    The optional preflight_check runs after argument validation and before
    the tool function. It receives (trusted_context, tool_name, arguments).
    Only the literal boolean True permits execution; False raises
    SkipToolExecution and the wrapped function is not entered. If omitted,
    this adapter is observational only and does not block tools.

    The adapter supports ordinary function tools with object/dict arguments.
    JSON-compatible tool results (including arrays, scalars, dataclasses, Enum,
    Decimal and Pydantic models) are normalized without stringification. A
    non-JSON result is represented by a safe type marker and noted in
    instrumentation_errors; exact result assertions are unavailable. Native/hosted tools that bypass Pydantic AI function-tool hooks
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
        state.recorder.record_tool_call(call.tool_call_id, call.tool_name, dict(args))
        if preflight_check is None:
            return args
        try:
            decision = preflight_check(state.trusted_context, call.tool_name, dict(args))
            if inspect.isawaitable(decision):
                decision = await decision
        except Exception as error:
            try:
                state.recorder.record_tool_result(
                    call.tool_call_id,
                    ok=False,
                    result={"preflight_error": type(error).__name__},
                )
                state._mark_result_pending(call.tool_call_id)
            except Exception as record_error:
                state._diagnostic("preflight_record", call.tool_call_id, record_error)
            raise
        if decision is True:
            return args
        if decision is not False:
            error = TypeError("preflight_check must return the literal bool True or False")
            try:
                state.recorder.record_tool_result(
                    call.tool_call_id, ok=False, result={"preflight_error": type(error).__name__}
                )
                state._mark_result_pending(call.tool_call_id)
            except Exception as record_error:
                state._diagnostic("preflight_record", call.tool_call_id, record_error)
            raise error
        # SkipToolExecution is control flow and does not reach the normal tool-error hook.
        state.recorder.record_tool_result(
            call.tool_call_id,
            ok=False,
            result={"ghostcap_preflight": "denied"},
        )
        state._mark_result_pending(call.tool_call_id)
        raise SkipToolExecution({"ghostcap_preflight": "denied"})

    @hooks.on.after_tool_execute
    async def capture_tool_result(
        ctx: Any, *, call: Any, tool_def: Any, args: dict[str, Any], result: Any
    ) -> Any:
        state = run_state(ctx)
        try:
            recorded_result = _result_object(result)
        except (TypeError, ValueError) as error:
            recorded_result = {"_ghostcap_unstructured_result_type": type(result).__name__}
            state._diagnostic("tool_result", call.tool_call_id, error)
        try:
            state.recorder.record_tool_result(
                call.tool_call_id, ok=True, result=recorded_result
            )
            state._mark_result_pending(call.tool_call_id)
        except Exception as error:
            # Do not alter the tool's completed result because tracing failed after its side effect.
            state._diagnostic("tool_result", call.tool_call_id, error)
        return result

    @hooks.on.tool_execute_error
    async def capture_tool_error(
        ctx: Any, *, call: Any, tool_def: Any, args: dict[str, Any], error: Exception
    ) -> Any:
        state = run_state(ctx)
        try:
            state.recorder.record_tool_result(
                call.tool_call_id,
                ok=False,
                result={"error_type": type(error).__name__},
            )
            state._mark_result_pending(call.tool_call_id)
        except Exception as record_error:
            state._diagnostic("tool_error", call.tool_call_id, record_error)
        # Preserve Pydantic AI's default behavior: re-raise the original exception.
        raise error

    return hooks
