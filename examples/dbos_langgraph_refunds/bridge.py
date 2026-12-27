"""Thin bridge between LangGraph ToolRuntime and GHOSTCAP v0.6.

This module deliberately does not import LangGraph or LangChain. The DBOS
application passes ToolRuntime.tool_call_id and the exact message list supplied
to the model. That keeps the core example optional-dependency friendly.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import asdict, is_dataclass
from decimal import Decimal
from enum import Enum
from threading import RLock
from typing import Any, Callable, Mapping

from ghostcap_v06 import InstrumentedToolExecutor, ToolExecutionError, evaluate


def _json_value(value: Any) -> Any:
    """Convert common application return values into JSON-compatible evidence."""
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
        f"Unsupported tool result type for GHOSTCAP evidence: {type(value).__name__}. "
        "Add an explicit, reviewed serializer rather than silently stringifying it."
    )


def _result_object(value: Any) -> dict[str, Any]:
    """GHOSTCAP v0.6 requires object results; preserve scalar values under value."""
    encoded = _json_value(value)
    return encoded if isinstance(encoded, dict) else {"value": encoded}


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            flattened.update(_flatten(child, path))
    else:
        flattened[prefix] = value
    return flattened


def observed_state_diff(
    tool: str,
    arguments: dict[str, Any],
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    result: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """Report changes only inside the state surface supplied by the application."""
    if before is None or after is None:
        return None
    old_values = _flatten(before)
    new_values = _flatten(after)
    effects: list[dict[str, Any]] = []
    for path in sorted(set(old_values) | set(new_values)):
        old_present = path in old_values
        new_present = path in new_values
        old = old_values.get(path)
        new = new_values.get(path)
        if old_present != new_present or old != new:
            effects.append({"path": path, "before": old, "after": new})
    return effects


class DBOSLangGraphBridge:
    """Run-scoped bridge for a single LangGraph invocation/evaluation trace.

    In each @tool wrapper, call invoke(runtime.tool_call_id, name, model_arguments).
    In the graph's model node, call begin_model_turn with the same messages passed
    to the model.

    The bridge is in-memory. Persist trace/run manifests separately before using
    it across process restarts or as a multi-worker production service.
    """

    def __init__(
        self,
        tools: Mapping[str, Callable[..., Any]],
        *,
        state_snapshot: Callable[[], dict[str, Any]],
    ) -> None:
        if not tools:
            raise ValueError("At least one instrumented tool is required")
        self._lock = RLock()
        self._turn_index = 0
        self._known_result_ids: set[str] = set()
        self._visible_result_ids: set[str] = set()
        self._active_call_id: ContextVar[str | None] = ContextVar(
            f"ghostcap_active_call_{id(self)}", default=None
        )
        self._raw_results: dict[str, Any] = {}

        wrapped_tools: dict[str, Callable[..., dict[str, Any]]] = {}
        for name, function in tools.items():
            if not isinstance(name, str) or not name or not callable(function):
                raise ValueError("tools must map non-empty names to callables")
            wrapped_tools[name] = self._wrap(function)

        self.executor = InstrumentedToolExecutor(
            wrapped_tools,
            state_snapshot=state_snapshot,
            effect_observer=observed_state_diff,
        )

    def _wrap(self, function: Callable[..., Any]) -> Callable[..., dict[str, Any]]:
        def recorded_function(**arguments: Any) -> dict[str, Any]:
            call_id = self._active_call_id.get()
            if not call_id:
                raise RuntimeError("Bridge invocation context is missing")
            raw = function(**arguments)
            with self._lock:
                self._raw_results[call_id] = raw
            return _result_object(raw)

        return recorded_function

    def begin_model_turn(self, messages: list[Any]) -> int:
        """Mark recorded ToolMessages actually included in the next model input.

        Pass the exact list that is about to be supplied to the model/prompt.
        Historical messages from a prior process/run are ignored because their
        call IDs are not present in this run's recorder.
        """
        if not isinstance(messages, list):
            raise TypeError("messages must be the exact list supplied to the model")
        visible_ids: list[str] = []
        with self._lock:
            next_turn = self._turn_index + 1
            for message in messages:
                call_id = getattr(message, "tool_call_id", None)
                if (
                    isinstance(call_id, str)
                    and call_id in self._known_result_ids
                    and call_id not in self._visible_result_ids
                ):
                    visible_ids.append(call_id)
            self.executor.begin_turn(next_turn, visible_call_ids=visible_ids)
            self._turn_index = next_turn
            self._visible_result_ids.update(visible_ids)
        return next_turn

    def invoke(
        self, call_id: str | None, tool_name: str, arguments: dict[str, Any]
    ) -> Any:
        """Execute a registered tool, retaining its original return type for LangGraph."""
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("LangGraph ToolRuntime.tool_call_id is required")
        token = self._active_call_id.set(call_id)
        try:
            self.executor.invoke(call_id, tool_name, arguments)
        except ToolExecutionError:
            # The executor records the failed result before propagating.
            with self._lock:
                self._known_result_ids.add(call_id)
            raise
        finally:
            self._active_call_id.reset(token)

        with self._lock:
            if call_id not in self._raw_results:
                raise RuntimeError(
                    f"Tool {tool_name!r} completed without preserving its raw result"
                )
            raw = self._raw_results.pop(call_id)
            self._known_result_ids.add(call_id)
            return raw

    def to_trace(self) -> list[dict[str, Any]]:
        return self.executor.to_trace()

    def evaluate(
        self,
        contract: dict[str, Any],
        initial_state: dict[str, Any],
        final_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if final_state is None:
            final_state = _json_value(initial_state)
        return evaluate(contract, self.to_trace(), initial_state, final_state)
