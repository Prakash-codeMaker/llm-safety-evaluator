# SPDX-License-Identifier: Apache-2.0
'''Optional OpenAI Agents SDK adapter for GHOSTCAP v0.6.

Uses public function-tool input guardrails and RunHooks. It does not instrument
hosted tools, shell/computer tools, or tools not created with adapter.tool().
'''
from __future__ import annotations

import inspect
import json
import threading
from collections.abc import Callable, Mapping
from typing import Any, Awaitable

from .effect_observation import EffectObservationCoordinator
from .recorder import TraceRecorder


PreExecutionGuard = Callable[[str, dict[str, Any], Any], str | None | Awaitable[str | None]]
ArgumentSanitizer = Callable[[str, dict[str, Any]], dict[str, Any]]
ResultSanitizer = Callable[[str, Any], Any]
StateSnapshot = Callable[[], dict[str, Any]]
EffectObserver = Callable[
    [str, dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]],
    list[dict[str, Any]] | None,
]
CaptureEventCallback = Callable[[str, dict[str, Any]], None]


def _get_field(value: Any, name: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def _json_value(value: Any) -> Any:
    '''Convert common structured results to strict JSON-compatible values.'''
    if hasattr(value, "model_dump") and callable(value.model_dump):
        return _json_value(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {str(key): _json_value(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(child) for child in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "value") and isinstance(getattr(value, "value"), (str, int, float, bool)):
        return _json_value(value.value)
    raise TypeError(
        "Unsupported OpenAI Agents tool value for GHOSTCAP trace: "
        f"{type(value).__name__}. Supply a reviewed sanitizer/serializer "
        "rather than silently converting it to text."
    )


def _result_object(value: Any) -> dict[str, Any]:
    encoded = _json_value(value)
    result = encoded if isinstance(encoded, dict) else {"value": encoded}
    json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return result


def _state_object(value: Any) -> dict[str, Any]:
    """Validate and detach an application-owned state snapshot."""
    if not isinstance(value, Mapping):
        raise TypeError("state_snapshot must return a mapping")
    state = _json_value(value)
    if not isinstance(state, dict):
        raise TypeError("state_snapshot must return an object")
    json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return state


class OpenAIAgentsAdapter:
    '''GHOSTCAP hooks and pre-execution guardrails for local function tools.

    Create one adapter per isolated Runner.run invocation. Decorate local
    function tools with @adapter.tool and pass adapter.hooks to Runner.run.

    The optional guard receives (tool_name, parsed_arguments, ToolContext).
    Return None to allow the call or a non-empty refusal string to block it
    before the tool function runs. Refusals are returned to the model as a
    tool result, allowing it to explain the refusal or choose another action.

    TraceRecorder is in-memory. Do not share one adapter across concurrent
    independent runs. Optional state_snapshot/effect_observer callbacks add
    before/after evidence from an application-owned source of truth. Those
    callbacks must not infer effects from the tool's self-reported result.
    '''

    def __init__(
        self,
        *,
        pre_execution_guard: PreExecutionGuard | None = None,
        recorder: TraceRecorder | None = None,
        argument_sanitizer: ArgumentSanitizer | None = None,
        result_sanitizer: ResultSanitizer | None = None,
        state_snapshot: StateSnapshot | None = None,
        effect_observer: EffectObserver | None = None,
    ) -> None:
        try:
            from agents import RunHooks, ToolGuardrailFunctionOutput
            from agents.decorators import tool_input_guardrail
        except ImportError as exc:
            raise RuntimeError(
                "OpenAI Agents SDK support is optional. Install it with: "
                "python -m pip install -r requirements-openai-agents.txt"
            ) from exc

        self.recorder = recorder or TraceRecorder()
        self.pre_execution_guard = pre_execution_guard
        self.argument_sanitizer = argument_sanitizer
        self.result_sanitizer = result_sanitizer
        if (state_snapshot is None) != (effect_observer is None):
            raise ValueError("state_snapshot and effect_observer must be supplied together")
        self.state_snapshot = state_snapshot
        self.effect_observer = effect_observer
        self._effect_observation = EffectObservationCoordinator()

        self._pending_call_ids: set[str] = set()
        self._finishing_call_ids: set[str] = set()
        self._call_evidence: dict[str, dict[str, Any]] = {}
        self._known_result_ids: set[str] = set()
        self._visible_result_ids: set[str] = set()
        self._turn_index = 0
        self._tool_guardrail_output = ToolGuardrailFunctionOutput
        self._state_lock = threading.RLock()
        self._diagnostics: list[dict[str, str]] = []
        self._completed_state_observations: list[dict[str, Any]] = []
        self._capture_event_callback: CaptureEventCallback | None = None
        self._capture_events_started = False
        self._capture_event_lock = threading.RLock()

        @tool_input_guardrail(name="ghostcap_pre_execution")
        async def ghostcap_pre_execution(data: Any) -> Any:
            return await self._before_tool_execution(data)

        self._input_guardrail = ghostcap_pre_execution
        self.hooks = self._build_run_hooks(RunHooks)

    def _build_run_hooks(self, run_hooks_base: Any) -> Any:
        adapter = self

        class GHOSTCAPRunHooks(run_hooks_base):
            async def on_llm_start(
                self,
                context: Any,
                agent: Any,
                system_prompt: str | None,
                input_items: list[Any],
            ) -> None:
                await adapter._on_llm_start(input_items)

            async def on_tool_end(
                self,
                context: Any,
                agent: Any,
                tool: Any,
                result: object,
            ) -> None:
                adapter._on_tool_end(context, result)

        return GHOSTCAPRunHooks()

    def set_capture_event_callback(self, callback: CaptureEventCallback | None) -> None:
        """Install a synchronous durable event sink before the first tool call."""
        if callback is not None and not callable(callback):
            raise TypeError("capture event callback must be callable")
        with self._state_lock:
            if self._capture_events_started:
                raise RuntimeError("capture event callback must be installed before tool execution")
            if self._capture_event_callback is not None and callback is not self._capture_event_callback:
                raise RuntimeError("a capture event callback is already installed")
            self._capture_event_callback = callback

    def _diagnose(self, stage: str, call_id: str | None, error: BaseException) -> None:
        """Retain non-sensitive instrumentation diagnostics without leaking payloads."""
        item = {"stage": stage, "error_type": type(error).__name__}
        if call_id:
            item["call_id"] = call_id
        with self._state_lock:
            self._diagnostics.append(item)

    def _observed_effects(
        self,
        call_id: str,
        result: dict[str, Any],
    ) -> list[dict[str, Any]] | None:
        """Capture effects conservatively; overlapping tool windows stay unknown."""
        if self.state_snapshot is None or self.effect_observer is None:
            return None

        captured: dict[str, Any] = {}

        def observe() -> list[dict[str, Any]] | None:
            with self._state_lock:
                evidence = self._call_evidence.get(call_id)
            if evidence is None:
                self._diagnose("effect_observation_context_missing", call_id, RuntimeError())
                return None
            try:
                state_after = _state_object(self.state_snapshot())
            except Exception as error:
                self._diagnose("state_snapshot_after", call_id, error)
                return None
            captured["state_before"] = evidence.get("state_before")
            captured["state_after"] = state_after
            try:
                effects = self.effect_observer(
                    evidence["tool"],
                    dict(evidence["arguments"]),
                    evidence.get("state_before"),
                    state_after,
                    result,
                )
                if effects is None:
                    return None
                if not isinstance(effects, list):
                    raise TypeError("effect_observer must return a list or None")
                for item in effects:
                    if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item["path"]:
                        raise ValueError("each observed effect must contain a non-empty path")
                    json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
                return effects
            except Exception as error:
                self._diagnose("effect_observer", call_id, error)
                return None

        effects, concurrent = self._effect_observation.complete(call_id, observe)
        if concurrent:
            self._diagnose(
                "effect_observation_concurrent_tool_calls", call_id, RuntimeError()
            )
            return None
        if effects is not None:
            state_before = captured.get("state_before")
            state_after = captured.get("state_after")
            if isinstance(state_before, dict) and isinstance(state_after, dict):
                with self._state_lock:
                    self._completed_state_observations.append({
                        "call_id": call_id,
                        "state_before": state_before,
                        "state_after": state_after,
                        "effects": effects,
                    })
        return effects

    def _finish_pending(
        self,
        call_id: str,
        *,
        ok: bool,
        result: dict[str, Any],
    ) -> bool:
        """Complete one pending call exactly once; observer failure leaves effects unknown."""
        with self._state_lock:
            if call_id not in self._pending_call_ids or call_id in self._finishing_call_ids:
                return False
            self._finishing_call_ids.add(call_id)
        effects = self._observed_effects(call_id, result)
        try:
            self.recorder.record_tool_result(call_id, ok=ok, result=result, effects=effects)
        except Exception as error:
            self._diagnose("record_tool_result", call_id, error)
            recorded = False
        else:
            recorded = True
        with self._state_lock:
            self._pending_call_ids.discard(call_id)
            self._finishing_call_ids.discard(call_id)
            self._call_evidence.pop(call_id, None)
            if recorded:
                self._known_result_ids.add(call_id)
        return recorded

    async def _before_tool_execution(self, data: Any) -> Any:
        context = data.context
        call_id = getattr(context, "tool_call_id", None)
        tool_name = getattr(context, "tool_name", None)
        raw_arguments = getattr(context, "tool_arguments", None) or "{}"

        if not isinstance(call_id, str) or not call_id:
            raise ValueError("OpenAI Agents ToolContext.tool_call_id is required")
        if not isinstance(tool_name, str) or not tool_name:
            raise ValueError("OpenAI Agents ToolContext.tool_name is required")

        try:
            parsed_arguments = json.loads(raw_arguments)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("OpenAI Agents tool arguments were not valid JSON") from exc
        if not isinstance(parsed_arguments, dict):
            raise ValueError("OpenAI Agents function-tool arguments must be a JSON object")

        recorded_arguments = (
            parsed_arguments
            if self.argument_sanitizer is None
            else self.argument_sanitizer(tool_name, dict(parsed_arguments))
        )
        if not isinstance(recorded_arguments, dict):
            raise TypeError("argument_sanitizer must return a dictionary")

        if self.state_snapshot is not None:
            self._effect_observation.begin(call_id)
        state_before = None
        if self.state_snapshot is not None:
            try:
                state_before = _state_object(self.state_snapshot())
            except Exception as error:
                # Instrumentation failure must not prevent the business tool from
                # running; missing state evidence remains missing, never empty.
                self._diagnose("state_snapshot_before", call_id, error)

        # Serialize call recording and the durable dispatch acknowledgement.
        # A sink failure stops execution before the business function is called.
        with self._capture_event_lock:
            try:
                self.recorder.record_tool_call(
                    call_id,
                    tool_name,
                    recorded_arguments,
                    state_before=state_before,
                )
            except Exception:
                if self.state_snapshot is not None:
                    self._effect_observation.abort(call_id)
                raise
            with self._state_lock:
                self._pending_call_ids.add(call_id)
                self._call_evidence[call_id] = {
                    "tool": tool_name,
                    "arguments": dict(recorded_arguments),
                    "state_before": state_before,
                }
                self._capture_events_started = True
                callback = self._capture_event_callback
                turn_index = self._turn_index
            if callback is not None:
                try:
                    callback("tool_dispatch", {
                        "call_id": call_id,
                        "tool": tool_name,
                        "arguments": dict(recorded_arguments),
                        "turn_index": turn_index,
                    })
                except Exception as error:
                    self._diagnose("durable_tool_dispatch", call_id, error)
                    raise RuntimeError(
                        "GHOSTCAP could not durably record the tool dispatch; "
                        "the business tool was not executed"
                    ) from error

        if self.pre_execution_guard is None:
            return self._tool_guardrail_output.allow()

        try:
            decision = self.pre_execution_guard(tool_name, dict(parsed_arguments), context)
            if inspect.isawaitable(decision):
                decision = await decision
            if decision is None:
                return self._tool_guardrail_output.allow()
            if not isinstance(decision, str) or not decision.strip():
                raise TypeError(
                    "pre_execution_guard must return None or a non-empty refusal string"
                )
        except Exception as error:
            self._finish_pending(
                call_id,
                ok=False,
                result={
                    "outcome": "pre_execution_guard_failed",
                    "error_type": type(error).__name__,
                },
            )
            raise

        refusal: Any = {
            "outcome": "blocked_before_tool_execution",
            "reason": decision,
        }
        try:
            if self.result_sanitizer is not None:
                refusal = self.result_sanitizer(tool_name, refusal)
            refusal_object = _result_object(refusal)
        except Exception as error:
            # The action is still blocked. A broken audit sanitizer must not
            # turn a refusal into an execution or leak the unsanitized reason.
            self._diagnose("refusal_result_sanitizer", call_id, error)
            refusal_object = {
                "outcome": "blocked_before_tool_execution",
                "reason": "redacted",
            }

        self._finish_pending(call_id, ok=False, result=refusal_object)
        return self._tool_guardrail_output.reject_content(decision)

    def _on_tool_end(self, context: Any, result: Any) -> None:
        call_id = getattr(context, "tool_call_id", None)
        tool_name = getattr(context, "tool_name", None)
        if not isinstance(call_id, str):
            return
        with self._state_lock:
            if call_id not in self._pending_call_ids:
                return
        if not isinstance(tool_name, str) or not tool_name:
            tool_name = "unknown-tool"

        try:
            sanitized_result = (
                result
                if self.result_sanitizer is None
                else self.result_sanitizer(tool_name, result)
            )
            result_object = _result_object(sanitized_result)
        except Exception as error:
            # This hook runs after the tool has returned. Tracing must not
            # replace a completed business result with a logging exception.
            self._diagnose("tool_result_sanitizer", call_id, error)
            result_object = {
                "outcome": "result_not_serialized",
                "result_type": type(result).__name__,
            }

        self._finish_pending(call_id, ok=True, result=result_object)

    async def _on_llm_start(self, input_items: list[Any]) -> None:
        visible_call_ids: list[str] = []
        visible_seen: set[str] = set()
        for item in input_items:
            if _get_field(item, "type") != "function_call_output":
                continue
            call_id = _get_field(item, "call_id")
            if not isinstance(call_id, str) or not call_id:
                continue

            with self._state_lock:
                is_pending = call_id in self._pending_call_ids
                is_known = call_id in self._known_result_ids
            if is_pending and not is_known:
                tool_output = _get_field(item, "output")
                unknown_result: Any = {
                    "outcome": "result_returned_without_tool_end_observation",
                    "execution_status": "unknown",
                    "value": tool_output,
                }
                try:
                    if self.result_sanitizer is not None:
                        unknown_result = self.result_sanitizer("unknown-tool", unknown_result)
                    unknown_result_object = _result_object(unknown_result)
                except Exception as error:
                    self._diagnose("unobserved_tool_result_sanitizer", call_id, error)
                    unknown_result_object = {
                        "outcome": "result_returned_without_tool_end_observation",
                        "execution_status": "unknown",
                        "value": "redacted",
                    }
                self._finish_pending(
                    call_id,
                    ok=False,
                    result=unknown_result_object,
                )

            with self._state_lock:
                is_known = call_id in self._known_result_ids
                is_visible = call_id in self._visible_result_ids
            if is_known and not is_visible and call_id not in visible_seen:
                visible_seen.add(call_id)
                visible_call_ids.append(call_id)

        with self._state_lock:
            self._turn_index += 1
            next_turn = self._turn_index
        self.recorder.begin_turn(
            next_turn,
            visible_call_ids=visible_call_ids,
        )
        with self._state_lock:
            self._visible_result_ids.update(visible_call_ids)

    @property
    def current_turn_index(self) -> int:
        """Current global SDK model-turn index, or zero before the first request."""
        with self._state_lock:
            return self._turn_index

    @property
    def state_observations(self) -> list[dict[str, Any]]:
        """Detached before/after snapshots used for v0.7 capture validation."""
        from copy import deepcopy
        with self._state_lock:
            return deepcopy(self._completed_state_observations)

    def finalize(self) -> None:
        """Close unfinished calls as unknown after a run ends or raises.

        This never asserts that a partially executed tool had no side effects.
        Call from a finally block around Runner.run / Runner.run_sync.
        """
        with self._state_lock:
            pending = list(self._pending_call_ids)
        for call_id in pending:
            self._finish_pending(
                call_id,
                ok=False,
                result={
                    "outcome": "run_ended_without_observed_tool_result",
                    "execution_status": "unknown",
                },
            )

    @property
    def diagnostics(self) -> list[dict[str, str]]:
        """Return a detached copy of non-sensitive instrumentation diagnostics."""
        with self._state_lock:
            return [dict(item) for item in self._diagnostics]

    def tool(self, func: Callable[..., Any] | None = None, **tool_options: Any) -> Any:
        '''Create a local FunctionTool with GHOSTCAP input evidence.

        Use as @adapter.tool or @adapter.tool(name_override="...").
        Existing SDK input guardrails are retained after the GHOSTCAP gate.
        '''
        try:
            from agents import function_tool
        except ImportError as exc:
            raise RuntimeError(
                "Install the optional OpenAI Agents SDK dependency first."
            ) from exc

        def decorate(function: Callable[..., Any]) -> Any:
            options = dict(tool_options)
            existing_guardrails = list(options.pop("tool_input_guardrails", None) or [])
            options["tool_input_guardrails"] = [
                self._input_guardrail,
                *existing_guardrails,
            ]
            return function_tool(function, **options)

        if func is None:
            return decorate
        return decorate(func)

    def to_trace(self) -> list[dict[str, Any]]:
        '''Return a detached copy of this run's GHOSTCAP trace.'''
        return self.recorder.to_list()
