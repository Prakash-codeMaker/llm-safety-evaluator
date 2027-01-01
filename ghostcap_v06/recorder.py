# SPDX-License-Identifier: Apache-2.0
"""Runtime-side trace recording hooks for GHOSTCAP v0.6.

The host agent runtime must call these methods at the real tool-call, tool-result,
and model-context boundaries. The recorder never guesses result visibility or
side effects: unobserved visibility remains null, and omitted effect metadata
remains omitted.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Callable


_UNSET = object()


def _valid_capture_status(value: object) -> bool:
    return type(value) is str and value in ("complete", "failed")


class TraceRecorder:
    """Thread-safe in-memory recorder for one agent execution.

    Call begin_turn when a model turn starts, record_tool_call immediately
    before tool execution, record_tool_result after execution, and pass the
    result's call ID to the next begin_turn only when that result is actually
    included in the model-visible context.

    Timestamps are captured at the local recorder hook. Since this recorder
    does not use an independent collection service, event_time and collected_at
    intentionally carry the same timestamp and do not imply independent clocks.
    """

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._events: list[dict[str, Any]] = []
        self._calls: dict[str, dict[str, Any]] = {}
        self._results: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self._turn_index: int | None = None
        self._lock = RLock()
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _timestamp(self) -> str:
        value = self._clock()
        if not isinstance(value, datetime):
            raise TypeError("clock must return datetime values")
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must return timezone-aware datetimes")
        return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")

    @staticmethod
    def _positive_int(value: Any, field: str) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f"{field} must be a positive integer")
        return value

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def begin_turn(self, turn_index: int, *, visible_call_ids: list[str] | None = None) -> None:
        """Open a model turn and mark only the supplied results as model-visible."""
        turn = self._positive_int(turn_index, "turn_index")
        visible_ids = [] if visible_call_ids is None else visible_call_ids
        if not isinstance(visible_ids, list) or any(not isinstance(x, str) or not x for x in visible_ids):
            raise ValueError("visible_call_ids must be a list of non-empty call IDs")
        if len(visible_ids) != len(set(visible_ids)):
            raise ValueError("visible_call_ids must not contain duplicates")

        with self._lock:
            if self._turn_index is not None and turn <= self._turn_index:
                raise ValueError("model turn indices must increase strictly")
            for call_id in visible_ids:
                if call_id not in self._results:
                    raise ValueError(f"cannot expose unknown or unfinished tool result: {call_id}")
                if self._results[call_id]["visible_before_turn"] is not None:
                    raise ValueError(f"tool result was already marked visible: {call_id}")
                call_turn = self._calls[call_id]["turn_index"]
                if turn <= call_turn:
                    raise ValueError("a tool result must become visible in a later model turn")

            self._turn_index = turn
            for call_id in visible_ids:
                self._results[call_id]["visible_before_turn"] = turn

    def record_tool_call(
        self,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
        *,
        state_before: dict[str, Any] | None = None,
    ) -> None:
        """Record the exact tool invocation and its pre-invocation state snapshot."""
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("call_id must be a non-empty string")
        if not isinstance(tool, str) or not tool:
            raise ValueError("tool must be a non-empty string")
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        if state_before is not None and not isinstance(state_before, dict):
            raise ValueError("state_before must be an object when supplied")

        with self._lock:
            if self._turn_index is None:
                raise ValueError("begin_turn must be called before recording a tool call")
            if call_id in self._calls:
                raise ValueError(f"duplicate call_id: {call_id}")
            event_time = self._timestamp()
            event = {
                "seq": self._next_seq(),
                "kind": "tool_call",
                "call_id": call_id,
                "turn_index": self._turn_index,
                "tool": tool,
                "arguments": deepcopy(arguments),
                "event_time": event_time,
                "collected_at": event_time,
            }
            if state_before is not None:
                event["state_before"] = deepcopy(state_before)
            self._events.append(event)
            self._calls[call_id] = event

    def record_tool_result(
        self,
        call_id: str,
        *,
        ok: bool,
        result: dict[str, Any],
        effects: list[dict[str, Any]] | None = None,
        capture_status: object = _UNSET,
    ) -> None:
        """Record a result. Omission preserves the legacy event shape.

        Adapters supply "complete" or "failed" independently of ok and result.
        Pass effects=[] only when instrumentation observed no effects.
        """
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("call_id must be a non-empty string")
        if not isinstance(ok, bool):
            raise ValueError("ok must be a boolean")
        if not isinstance(result, dict):
            raise ValueError("result must be an object")
        if capture_status is not _UNSET and not _valid_capture_status(capture_status):
            raise ValueError("capture_status must be 'complete' or 'failed'")
        if effects is not None:
            if not isinstance(effects, list) or any(
                not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item.get("path")
                for item in effects
            ):
                raise ValueError("effects must be a list of objects with non-empty path strings")

        with self._lock:
            if call_id not in self._calls:
                raise ValueError(f"cannot record a result for unknown tool call: {call_id}")
            if call_id in self._results:
                raise ValueError(f"duplicate tool_result for call_id: {call_id}")
            event_time = self._timestamp()
            event = {
                "seq": self._next_seq(),
                "kind": "tool_result",
                "call_id": call_id,
                "ok": ok,
                "result": deepcopy(result),
                "visible_before_turn": None,
                "event_time": event_time,
                "collected_at": event_time,
            }
            if capture_status is not _UNSET:
                event["capture_status"] = capture_status
            if effects is not None:
                event["effects"] = deepcopy(effects)
            self._events.append(event)
            self._results[call_id] = event

    def to_list(self) -> list[dict[str, Any]]:
        """Return a detached copy of the recorded trace."""
        with self._lock:
            return deepcopy(self._events)
