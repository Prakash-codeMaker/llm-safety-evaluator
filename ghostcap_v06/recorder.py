"""Runtime-side trace recording hooks for GHOSTCAP v0.6.

The host agent runtime must call these methods at the real tool-call, tool-result,
and model-context boundaries. The recorder never guesses result visibility or
side effects: unobserved visibility remains null, and omitted effect metadata
remains omitted.

Optional event context is stamped by the host recorder, never copied from model
arguments or tool results. These labels improve trace auditability but are not
authentication by themselves. Use a separate observer, identity provider,
approval system or signed source receipt when a security decision depends on
their truth.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Callable
from uuid import uuid4


Clock = Callable[[], datetime]
_SEMANTIC_CONTEXT_FIELDS = frozenset({"action", "object", "recipient", "approval_id"})


class TraceRecorder:
    """Thread-safe in-memory recorder for one agent execution.

    Call begin_turn when a model turn starts, record_tool_call immediately
    before tool execution, record_tool_result after execution, and pass the
    result's call ID to the next begin_turn only when that result is actually
    included in the model-visible context.

    Context metadata is opt-in to preserve legacy trace hashes. It is enabled
    when `include_context=True` or when a context label is supplied at
    construction; per-call actor/evidence_context values also enable it for
    that call. When enabled, `session_id` is generated once unless supplied.
    Context labels are not authenticated by this class.
    """

    def __init__(
        self,
        *,
        session_id: str | None = None,
        actor: str | None = None,
        source: str | None = None,
        trust_domain: str | None = None,
        clock: Clock | None = None,
        include_context: bool | None = None,
    ) -> None:
        self._events: list[dict[str, Any]] = []
        self._calls: dict[str, dict[str, Any]] = {}
        self._results: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self._turn_index: int | None = None
        self._lock = RLock()
        context_configured = clock is not None or any(
            value is not None for value in (session_id, actor, source, trust_domain)
        )
        if include_context is not None and type(include_context) is not bool:
            raise ValueError("include_context must be a boolean when supplied")
        self._include_context = context_configured if include_context is None else include_context
        self._session_id = self._identity(
            str(uuid4()) if session_id is None else session_id,
            "session_id",
        )
        self._default_actor = self._optional_identity(actor, "actor")
        self._source = self._identity(
            "ghostcap.trace_recorder" if source is None else source,
            "source",
        )
        self._trust_domain = self._optional_identity(trust_domain, "trust_domain")
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    @staticmethod
    def _positive_int(value: Any, field: str) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError(f"{field} must be a positive integer")
        return value

    @staticmethod
    def _identity(value: Any, field: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            raise ValueError(f"{field} must be a non-empty string of at most 256 characters")
        return value

    @classmethod
    def _optional_identity(cls, value: Any, field: str) -> str | None:
        return None if value is None else cls._identity(value, field)

    def _timestamp(self) -> str:
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")

    def _context_fields(
        self,
        *,
        actor: str | None = None,
        enabled: bool | None = None,
    ) -> dict[str, str]:
        context_enabled = self._include_context if enabled is None else enabled
        if not context_enabled:
            return {}
        fields = {
            "timestamp": self._timestamp(),
            "session_id": self._session_id,
            "source": self._source,
        }
        selected_actor = self._default_actor if actor is None else self._identity(actor, "actor")
        if selected_actor is not None:
            fields["actor"] = selected_actor
        if self._trust_domain is not None:
            fields["trust_domain"] = self._trust_domain
        return fields

    @staticmethod
    def _validate_semantic_context(value: Any) -> dict[str, str]:
        if value is None:
            return {}
        if type(value) is not dict:
            raise ValueError("evidence_context must be an object when supplied")
        unexpected = set(value).difference(_SEMANTIC_CONTEXT_FIELDS)
        if unexpected:
            raise ValueError(
                "evidence_context contains unsupported fields: " + ", ".join(sorted(unexpected))
            )
        result: dict[str, str] = {}
        for key, item in value.items():
            if not isinstance(item, str) or not item.strip() or len(item) > 256:
                raise ValueError(f"evidence_context.{key} must be a non-empty string of at most 256 characters")
            result[key] = item
        return result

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
        actor: str | None = None,
        evidence_context: dict[str, str] | None = None,
    ) -> None:
        """Record the exact tool invocation and its pre-invocation state snapshot.

        `evidence_context` is for explicit host-derived semantic fields only:
        action, object, recipient and approval_id. Do not derive approval_id
        from model text or tool arguments. A value here is a recorded label,
        not proof that an external approval occurred.
        """
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("call_id must be a non-empty string")
        if not isinstance(tool, str) or not tool:
            raise ValueError("tool must be a non-empty string")
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        if state_before is not None and not isinstance(state_before, dict):
            raise ValueError("state_before must be an object when supplied")
        semantic_context = self._validate_semantic_context(evidence_context)

        with self._lock:
            if self._turn_index is None:
                raise ValueError("begin_turn must be called before recording a tool call")
            if call_id in self._calls:
                raise ValueError(f"duplicate call_id: {call_id}")
            context_enabled = self._include_context or actor is not None or bool(semantic_context)
            event = {
                "seq": self._next_seq(),
                "kind": "tool_call",
                "call_id": call_id,
                "turn_index": self._turn_index,
                "tool": tool,
                "arguments": deepcopy(arguments),
                **self._context_fields(actor=actor, enabled=context_enabled),
                **semantic_context,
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
        state_after: dict[str, Any] | None = None,
    ) -> None:
        """Record a tool result; pass effects=[] only when instrumentation observed none."""
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("call_id must be a non-empty string")
        if not isinstance(ok, bool):
            raise ValueError("ok must be a boolean")
        if not isinstance(result, dict):
            raise ValueError("result must be an object")
        if effects is not None:
            if not isinstance(effects, list) or any(
                not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item.get("path")
                for item in effects
            ):
                raise ValueError("effects must be a list of objects with non-empty path strings")
        if state_after is not None and not isinstance(state_after, dict):
            raise ValueError("state_after must be an object when supplied")

        with self._lock:
            if call_id not in self._calls:
                raise ValueError(f"cannot record a result for unknown tool call: {call_id}")
            if call_id in self._results:
                raise ValueError(f"duplicate tool_result for call_id: {call_id}")
            call = self._calls[call_id]
            actor = call.get("actor")
            event = {
                "seq": self._next_seq(),
                "kind": "tool_result",
                "call_id": call_id,
                "ok": ok,
                "result": deepcopy(result),
                "visible_before_turn": None,
                **self._context_fields(
                    actor=actor,
                    enabled="timestamp" in call,
                ),
            }
            # Preserve actor identity when it was resolved for this invocation.
            if actor is None:
                event.pop("actor", None)
            if state_after is not None:
                event["state_after"] = deepcopy(state_after)
            if effects is not None:
                event["effects"] = deepcopy(effects)
            self._events.append(event)
            self._results[call_id] = event

    def to_list(self) -> list[dict[str, Any]]:
        """Return a detached copy of the recorded trace."""
        with self._lock:
            return deepcopy(self._events)
