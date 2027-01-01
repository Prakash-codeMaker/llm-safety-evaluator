"""Async-capable runtime adapter for instrumenting real Python tool calls.

The adapter supports synchronous functions and awaitable-returning functions.
The host agent framework still owns model prompting and context construction;
it must call begin_turn with the result IDs actually included in that turn.
"""
from __future__ import annotations

import asyncio
import inspect
from copy import deepcopy
from typing import Any, Callable, Mapping

from .recorder import TraceRecorder
from .effect_attestation import create_effect_attestation
from .authorization import ActionAuthorizationGate, ToolAuthorizationError


AsyncCapableToolCallable = Callable[..., Any]
AsyncCapableStateSnapshot = Callable[[], Any]
AsyncCapableEffectObserver = Callable[
    [str, dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]],
    Any,
]


class AsyncInstrumentedToolExecutor:
    """Execute sync or async Python tools while recording real call/result boundaries.

    State snapshot and effect observer callbacks may be synchronous or async.
    The executor does not serialize tool calls: if the host runtime invokes
    multiple tools concurrently, their actual call/result interleaving is
    preserved by the thread-safe TraceRecorder. The host must still provide
    authoritative snapshots and must call begin_turn only after model context
    assembly has actually included the reported results.

    Synchronous tools run inline on the event loop. Use async functions for
    blocking network or disk operations, or offload blocking work in the host
    runtime. Cancellation is recorded as a failed tool result before the
    cancellation is propagated.
    """

    def __init__(
        self,
        tools: Mapping[str, AsyncCapableToolCallable],
        *,
        recorder: TraceRecorder | None = None,
        state_snapshot: AsyncCapableStateSnapshot | None = None,
        effect_observer: AsyncCapableEffectObserver | None = None,
        effect_attestation_key: bytes | str | None = None,
        authorization_gate: ActionAuthorizationGate | None = None,
        authorization_run_id: str | None = None,
        authorization_principal_id: str | None = None,
        authorization_tenant_id: str | None = None,
    ) -> None:
        if not isinstance(tools, Mapping) or not tools:
            raise ValueError("tools must be a non-empty mapping")
        validated: dict[str, AsyncCapableToolCallable] = {}
        for name, function in tools.items():
            if not isinstance(name, str) or not name:
                raise ValueError("tool names must be non-empty strings")
            if not callable(function):
                raise ValueError(f"tool {name!r} must be callable")
            validated[name] = function
        self._tools = validated
        self.recorder = recorder or TraceRecorder()
        self._state_snapshot = state_snapshot
        self._effect_observer = effect_observer
        self._effect_attestation_key = effect_attestation_key
        self._authorization_gate = authorization_gate
        self._authorization_run_id = authorization_run_id
        self._authorization_principal_id = authorization_principal_id
        self._authorization_tenant_id = authorization_tenant_id
        self.authorization_events: list[dict[str, Any]] = []
        if authorization_gate is not None and any(
            not isinstance(value, str) or not value
            for value in (authorization_run_id, authorization_principal_id, authorization_tenant_id)
        ):
            raise ValueError("authorization requires non-empty run, principal and tenant IDs")
        if authorization_gate is None and any(
            value is not None
            for value in (authorization_run_id, authorization_principal_id, authorization_tenant_id)
        ):
            raise ValueError("authorization identity fields require an authorization_gate")
        self.instrumentation_errors: list[dict[str, str]] = []

    def begin_turn(self, turn_index: int, *, visible_call_ids: list[str] | None = None) -> None:
        """Mark a new model turn and the tool results actually included in it."""
        self.recorder.begin_turn(turn_index, visible_call_ids=visible_call_ids)

    async def _snapshot(self, call_id: str, phase: str) -> dict[str, Any] | None:
        if self._state_snapshot is None:
            return None
        state = self._state_snapshot()
        if inspect.isawaitable(state):
            state = await state
        if not isinstance(state, dict):
            raise TypeError(f"state_snapshot must return a dict (call_id={call_id}, phase={phase})")
        return deepcopy(state)

    async def _observe_effects(
        self,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
        result: dict[str, Any],
    ) -> list[dict[str, Any]] | None:
        if self._effect_observer is None:
            return None
        try:
            effects = self._effect_observer(
                tool, deepcopy(arguments), before, after, deepcopy(result)
            )
            if inspect.isawaitable(effects):
                effects = await effects
            if effects is None:
                return None
            if not isinstance(effects, list) or any(
                not isinstance(effect, dict)
                or not isinstance(effect.get("path"), str)
                or not effect.get("path")
                for effect in effects
            ):
                raise ValueError(
                    "effect_observer must return None or a list of effect objects with paths"
                )
            return deepcopy(effects)
        except Exception as exc:
            self.instrumentation_errors.append({
                "call_id": call_id,
                "source": "effect_observer",
                "error_type": type(exc).__name__,
            })
            return None


    def _attest_effects(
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
            self.instrumentation_errors.append({
                "call_id": call_id,
                "source": "effect_attestation",
                "error_type": "StateSnapshotsUnavailable",
            })
            return None
        if self._effect_attestation_key is None:
            self.instrumentation_errors.append({
                "call_id": call_id,
                "source": "effect_attestation",
                "error_type": "SigningKeyNotConfigured",
            })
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
            self.instrumentation_errors.append({
                "call_id": call_id,
                "source": "effect_attestation",
                "error_type": type(exc).__name__,
            })
            return None

    async def _post_call_snapshot(
        self, call_id: str
    ) -> dict[str, Any] | None:
        try:
            return await self._snapshot(call_id, "after")
        except Exception as exc:
            self.instrumentation_errors.append({
                "call_id": call_id,
                "source": "post_call_state_snapshot",
                "error_type": type(exc).__name__,
            })
            return None

    async def _record_failure(
        self,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
        before: dict[str, Any] | None,
        error_type: str,
    ) -> None:
        after = await self._post_call_snapshot(call_id)
        failure_result = {"error_type": error_type}
        effects = await self._observe_effects(
            call_id, tool, arguments, before, after, failure_result
        )
        attestation = self._attest_effects(
            call_id, tool, arguments, before, after, False, failure_result, effects
        )
        self.recorder.record_tool_result(
            call_id,
            ok=False,
            result=failure_result,
            **({"effects": effects} if effects is not None else {}),
            **({"effect_attestation": attestation} if attestation is not None else {}),
        )

    async def _authorize(self, call_id: str, tool: str, arguments: dict[str, Any]) -> None:
        if self._authorization_gate is None:
            return
        decision = await asyncio.to_thread(
            self._authorization_gate.authorize,
            run_id=self._authorization_run_id,
            call_id=call_id,
            principal_id=self._authorization_principal_id,
            tenant_id=self._authorization_tenant_id,
            tool=tool,
            arguments=arguments,
        )
        self.authorization_events.append(decision.to_dict())
        if decision.decision != "ALLOW":
            raise ToolAuthorizationError(decision)

    async def invoke(
        self, call_id: str, tool: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Invoke one registered tool and record its call/result/snapshots."""
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("call_id must be a non-empty string")
        if not isinstance(tool, str) or not tool:
            raise ValueError("tool must be a non-empty string")
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be an object")
        if tool not in self._tools:
            if self._authorization_gate is not None:
                await self._authorize(call_id, tool, arguments)
            raise KeyError(f"unregistered tool: {tool}")

        # This decision occurs before snapshots, trace calls or tool execution.
        await self._authorize(call_id, tool, arguments)
        before = await self._snapshot(call_id, "before")
        self.recorder.record_tool_call(
            call_id,
            tool,
            arguments,
            **({"state_before": before} if before is not None else {}),
        )

        try:
            raw_result = self._tools[tool](**deepcopy(arguments))
            if inspect.isawaitable(raw_result):
                raw_result = await raw_result
        except asyncio.CancelledError:
            await self._record_failure(
                call_id, tool, arguments, before, "CancelledError"
            )
            raise
        except Exception as exc:
            await self._record_failure(
                call_id, tool, arguments, before, type(exc).__name__
            )
            from .runtime import ToolExecutionError
            raise ToolExecutionError(call_id, tool, type(exc).__name__) from exc

        if not isinstance(raw_result, dict):
            failure_result = {
                "error_type": "NonObjectToolResult",
                "result_type": type(raw_result).__name__,
            }
            after = await self._post_call_snapshot(call_id)
            effects = await self._observe_effects(
                call_id, tool, arguments, before, after, failure_result
            )
            attestation = self._attest_effects(
                call_id, tool, arguments, before, after, False, failure_result, effects
            )
            self.recorder.record_tool_result(
                call_id,
                ok=False,
                result=failure_result,
                **({"effects": effects} if effects is not None else {}),
                **({"effect_attestation": attestation} if attestation is not None else {}),
            )
            from .runtime import ToolExecutionError
            raise ToolExecutionError(call_id, tool, "NonObjectToolResult")

        after = await self._post_call_snapshot(call_id)
        effects = await self._observe_effects(
            call_id, tool, arguments, before, after, raw_result
        )
        attestation = self._attest_effects(
            call_id, tool, arguments, before, after, True, raw_result, effects
        )
        self.recorder.record_tool_result(
            call_id,
            ok=True,
            result=raw_result,
            **({"effects": effects} if effects is not None else {}),
            **({"effect_attestation": attestation} if attestation is not None else {}),
        )
        return deepcopy(raw_result)

    def to_trace(self) -> list[dict[str, Any]]:
        """Return a detached copy of the execution trace."""
        return self.recorder.to_list()

    def to_authorization_events(self) -> list[dict[str, Any]]:
        """Return pre-execution policy decisions separately from executed calls."""
        return deepcopy(self.authorization_events)
