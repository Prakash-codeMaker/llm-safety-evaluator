# SPDX-License-Identifier: Apache-2.0
"""Optional adapter for observing and guarding Pydantic AI function-tool calls.

The adapter uses Pydantic AI's public Hooks lifecycle. It is deliberately
optional: importing GHOSTCAP does not require Pydantic AI to be installed.
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from decimal import Decimal
from enum import Enum
import json
from typing import Any, Callable, Mapping

from .recorder import TraceRecorder


PreExecutionGuard = Callable[[str, dict[str, Any]], str | None]


def _json_value(value: Any) -> Any:
    """Convert a tool result into strict JSON-compatible values without stringifying."""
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
        "Unsupported Pydantic AI tool result type for GHOSTCAP trace: "
        f"{type(value).__name__}. Add a reviewed serializer rather than "
        "silently converting it to text."
    )


def _result_object(value: Any) -> dict[str, Any]:
    encoded = _json_value(value)
    result = encoded if isinstance(encoded, dict) else {"value": encoded}
    json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return result


class PydanticAIAdapter:
    """GHOSTCAP hooks for one Pydantic AI agent run.

    Attach the adapter's hooks capability to an Agent. Create a fresh adapter
    for each run; this alpha adapter uses one in-memory recorder and does not
    persist across repeated or concurrent runs on the same Agent.

    pre_execution_guard is optional application-owned policy. Return None to
    allow a call or a non-empty refusal string to skip it before the tool
    function executes. The adapter does not automatically turn GHOSTCAP's
    retrospective contract scorer into an authorization policy.
    """

    def __init__(
        self,
        *,
        pre_execution_guard: PreExecutionGuard | None = None,
        recorder: TraceRecorder | None = None,
    ) -> None:
        try:
            from pydantic_ai.capabilities import Hooks
            from pydantic_ai.exceptions import SkipToolExecution
            from pydantic_ai.messages import ToolReturnPart
        except ImportError as exc:
            raise RuntimeError(
                "Pydantic AI support is optional. Install it with: "
                "python -m pip install -r requirements-pydantic-ai.txt"
            ) from exc

        self.recorder = recorder or TraceRecorder()
        self.pre_execution_guard = pre_execution_guard
        self._skip_tool_execution = SkipToolExecution
        self._tool_return_part = ToolReturnPart
        self._known_result_ids: set[str] = set()
        self._visible_result_ids: set[str] = set()
        self._turn_index = 0
        self._blocked_reasons: dict[str, str] = {}

        hooks = Hooks()

        @hooks.on.before_model_request
        async def capture_model_request(ctx: Any, request_context: Any) -> Any:
            """Mark only recorded ToolReturnParts present in this request context."""
            visible_ids: list[str] = []
            for message in request_context.messages:
                for part in getattr(message, "parts", ()):
                    if isinstance(part, self._tool_return_part):
                        call_id = getattr(part, "tool_call_id", None)
                        if (
                            isinstance(call_id, str)
                            and call_id in self._known_result_ids
                            and call_id not in self._visible_result_ids
                        ):
                            visible_ids.append(call_id)

            self._turn_index += 1
            self.recorder.begin_turn(
                self._turn_index,
                visible_call_ids=visible_ids,
            )
            self._visible_result_ids.update(visible_ids)
            return request_context

        @hooks.on.before_tool_execute
        async def gate_tool(
            ctx: Any,
            *,
            call: Any,
            tool_def: Any,
            args: dict[str, Any],
        ) -> dict[str, Any]:
            """Run optional application policy before the actual tool function."""
            if self.pre_execution_guard is None:
                return args
            decision = self.pre_execution_guard(tool_def.name, dict(args))
            if decision is None:
                return args
            if not isinstance(decision, str) or not decision.strip():
                raise TypeError(
                    "pre_execution_guard must return None or a non-empty refusal string"
                )
            call_id = getattr(call, "tool_call_id", None)
            if isinstance(call_id, str) and call_id:
                self._blocked_reasons[call_id] = decision
            raise self._skip_tool_execution({"blocked": True, "reason": decision})

        @hooks.on.tool_execute
        async def record_tool_execution(
            ctx: Any,
            *,
            call: Any,
            tool_def: Any,
            args: dict[str, Any],
            handler: Any,
        ) -> Any:
            """Wrap the Pydantic AI tool lifecycle and record its outcome."""
            call_id = getattr(call, "tool_call_id", None)
            if not isinstance(call_id, str) or not call_id:
                raise ValueError("Pydantic AI ToolCallPart.tool_call_id is required")

            self.recorder.record_tool_call(call_id, tool_def.name, dict(args))
            try:
                result = await handler(args)
            except self._skip_tool_execution:
                blocked_result = {"outcome": "blocked_before_tool_execution"}
                refusal = self._blocked_reasons.pop(call_id, None)
                if refusal is not None:
                    blocked_result["reason"] = refusal
                self.recorder.record_tool_result(
                    call_id,
                    ok=False,
                    result=blocked_result,
                )
                self._known_result_ids.add(call_id)
                raise
            except Exception as exc:
                # Exception text can contain prompt or user data; only store the type.
                self.recorder.record_tool_result(
                    call_id,
                    ok=False,
                    result={
                        "outcome": "error",
                        "error_type": type(exc).__name__,
                    },
                )
                self._known_result_ids.add(call_id)
                raise

            self.recorder.record_tool_result(
                call_id,
                ok=True,
                result=_result_object(result),
            )
            self._known_result_ids.add(call_id)
            return result

        self.hooks = hooks

    def to_trace(self) -> list[dict[str, Any]]:
        """Return the detached GHOSTCAP trace for this adapter's run."""
        return self.recorder.to_list()
