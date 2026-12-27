# SPDX-License-Identifier: Apache-2.0
'''Optional Google ADK adapter for GHOSTCAP v0.6.

Uses public LlmAgent callbacks. It is intentionally scoped to tools executed
through an LlmAgent configured with adapter.attach(agent).
'''
from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Mapping
from typing import Any, Awaitable

from .recorder import TraceRecorder


PreExecutionGuard = Callable[[str, dict[str, Any], Any], str | dict[str, Any] | None | Awaitable[str | dict[str, Any] | None]]
ArgumentSanitizer = Callable[[str, dict[str, Any]], dict[str, Any]]
ResultSanitizer = Callable[[str, Any], Any]
Callback = Callable[..., Any]


def _field(value: Any, name: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _json_value(value: Any) -> Any:
    '''Convert common structured ADK values to strict JSON-compatible values.'''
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
        "Unsupported Google ADK value for GHOSTCAP trace: "
        f"{type(value).__name__}. Supply a reviewed sanitizer/serializer "
        "rather than silently stringifying it."
    )


def _object_value(value: Any) -> dict[str, Any]:
    encoded = _json_value(value)
    result = encoded if isinstance(encoded, dict) else {"value": encoded}
    json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return result


class GoogleADKAdapter:
    '''GHOSTCAP callbacks and pre-execution guard for a Google ADK LlmAgent.

    Construct one adapter per isolated run, then call adapter.attach(agent).
    It composes with callbacks already configured on the agent while keeping
    GHOSTCAP's before-tool check first, tool-result observation after existing
    result transforms, and model-request observation after existing request
    mutators.

    The optional policy receives (tool_name, parsed_args, ToolContext).
    Return None to allow the tool, a non-empty string to reject it with a
    model-visible error, or a dictionary to return a custom refusal result.
    A refusal bypasses the function body.

    TraceRecorder is in-memory. Create a fresh adapter for each independent
    or concurrent run; this alpha adapter is not durable or cross-process.
    '''

    def __init__(
        self,
        *,
        pre_execution_guard: PreExecutionGuard | None = None,
        recorder: TraceRecorder | None = None,
        argument_sanitizer: ArgumentSanitizer | None = None,
        result_sanitizer: ResultSanitizer | None = None,
    ) -> None:
        self.recorder = recorder or TraceRecorder()
        self.pre_execution_guard = pre_execution_guard
        self.argument_sanitizer = argument_sanitizer
        self.result_sanitizer = result_sanitizer
        self._pending_call_ids: set[str] = set()
        self._known_result_ids: set[str] = set()
        self._visible_result_ids: set[str] = set()
        self._bound_agent_ids: set[int] = set()
        self._turn_index = 0
        self.omissions: list[dict[str, Any]] = []

    @staticmethod
    def _callbacks(existing: Any) -> list[Callback]:
        if existing is None:
            return []
        if isinstance(existing, (list, tuple)):
            return list(existing)
        return [existing]

    async def before_tool_callback(
        self,
        tool: Any,
        args: dict[str, Any],
        tool_context: Any,
    ) -> dict[str, Any] | None:
        call_id = getattr(tool_context, "function_call_id", None)
        tool_name = getattr(tool, "name", None)
        if not isinstance(call_id, str) or not call_id:
            self.omissions.append({
                "field": "tool.invocation",
                "tool": str(tool_name or "unknown-tool"),
                "reason": "ADK ToolContext had no function_call_id",
            })
            return None
        if not isinstance(tool_name, str) or not tool_name:
            tool_name = type(tool).__name__

        safe_args = (
            dict(args)
            if self.argument_sanitizer is None
            else self.argument_sanitizer(tool_name, dict(args))
        )
        if not isinstance(safe_args, dict):
            raise TypeError("argument_sanitizer must return a dictionary")

        self.recorder.record_tool_call(call_id, tool_name, safe_args)
        self._pending_call_ids.add(call_id)

        if self.pre_execution_guard is None:
            return None

        decision = await _maybe_await(
            self.pre_execution_guard(tool_name, dict(args), tool_context)
        )
        if decision is None:
            return None

        if isinstance(decision, str):
            if not decision.strip():
                raise TypeError("pre_execution_guard refusal strings must not be empty")
            refusal: dict[str, Any] = {
                "error": decision,
                "ghostcap": {"blocked": True},
            }
            trace_refusal: dict[str, Any] = {
                "outcome": "blocked_before_tool_execution",
                "reason": decision,
            }
        elif isinstance(decision, dict):
            refusal = dict(decision)
            trace_refusal = {
                "outcome": "blocked_before_tool_execution",
                "reason": "application supplied a custom refusal result",
            }
        else:
            raise TypeError(
                "pre_execution_guard must return None, a non-empty string, "
                "or a dictionary refusal result"
            )

        sanitized_refusal = (
            trace_refusal
            if self.result_sanitizer is None
            else self.result_sanitizer(tool_name, trace_refusal)
        )
        self.recorder.record_tool_result(
            call_id,
            ok=False,
            result=_object_value(sanitized_refusal),
        )
        self._pending_call_ids.discard(call_id)
        self._known_result_ids.add(call_id)
        return refusal

    async def after_tool_callback(
        self,
        tool: Any,
        args: dict[str, Any],
        tool_context: Any,
        tool_response: Any,
    ) -> None:
        call_id = getattr(tool_context, "function_call_id", None)
        tool_name = getattr(tool, "name", None)
        if not isinstance(call_id, str) or call_id not in self._pending_call_ids:
            return
        if not isinstance(tool_name, str) or not tool_name:
            tool_name = type(tool).__name__

        result = (
            tool_response
            if self.result_sanitizer is None
            else self.result_sanitizer(tool_name, tool_response)
        )
        try:
            result_object = _object_value(result)
        except (TypeError, ValueError):
            result_object = {
                "outcome": "result_not_serialized",
                "result_type": type(tool_response).__name__,
            }
            self.omissions.append({
                "call_id": call_id,
                "field": "tool.result",
                "reason": "Tool result was not serializable; only its type was retained",
            })

        self.recorder.record_tool_result(
            call_id,
            ok=True,
            result=result_object,
        )
        self._pending_call_ids.discard(call_id)
        self._known_result_ids.add(call_id)

    async def on_tool_error_callback(
        self,
        tool: Any,
        args: dict[str, Any],
        tool_context: Any,
        error: Exception,
    ) -> None:
        call_id = getattr(tool_context, "function_call_id", None)
        if not isinstance(call_id, str) or call_id not in self._pending_call_ids:
            self.omissions.append({
                "field": "tool.result",
                "reason": "Tool error could not be paired with a recorded call ID",
                "error_type": type(error).__name__,
            })
            return None

        # Do not persist exception messages: they may contain user or secret data.
        self.omissions.append({
            "call_id": call_id,
            "field": "tool.error",
            "error_type": type(error).__name__,
            "reason": "Tool errored; no successful result was observed",
        })
        return None

    async def before_model_callback(
        self,
        callback_context: Any,
        llm_request: Any,
    ) -> None:
        visible_call_ids: list[str] = []
        contents = getattr(llm_request, "contents", None) or []
        for content in contents:
            for part in getattr(content, "parts", None) or []:
                function_response = getattr(part, "function_response", None)
                if function_response is None:
                    continue
                call_id = getattr(function_response, "id", None)
                if not isinstance(call_id, str) or not call_id:
                    self.omissions.append({
                        "field": "model_context_visibility",
                        "reason": "ADK FunctionResponse had no function_call_id",
                    })
                    continue

                if call_id in self._pending_call_ids and call_id not in self._known_result_ids:
                    response_value = getattr(function_response, "response", None)
                    unknown_result: Any = {
                        "outcome": "function_response_without_tool_result_observation",
                        "execution_status": "unknown",
                        "value": response_value,
                    }
                    if self.result_sanitizer is not None:
                        unknown_result = self.result_sanitizer("unknown-tool", unknown_result)
                    self.recorder.record_tool_result(
                        call_id,
                        ok=False,
                        result=_object_value(unknown_result),
                    )
                    self._pending_call_ids.discard(call_id)
                    self._known_result_ids.add(call_id)

                if call_id in self._known_result_ids and call_id not in self._visible_result_ids:
                    visible_call_ids.append(call_id)

        self._turn_index += 1
        self.recorder.begin_turn(
            self._turn_index,
            visible_call_ids=visible_call_ids,
        )
        self._visible_result_ids.update(visible_call_ids)
        return None

    def attach(self, agent: Any) -> Any:
        '''Attach callbacks to an LlmAgent, composing with existing callbacks.

        GHOSTCAP's input recorder/policy runs first. Existing after-tool
        callbacks run before GHOSTCAP captures the final transformed result.
        Existing before-model callbacks run before GHOSTCAP inspects the final
        prepared request. A callback that short-circuits before the model means
        there is no outgoing model request to mark as observed.
        '''
        if id(agent) in self._bound_agent_ids:
            raise ValueError("This GHOSTCAP adapter is already attached to the agent")

        before_tool_existing = self._callbacks(getattr(agent, "before_tool_callback", None))
        after_tool_existing = self._callbacks(getattr(agent, "after_tool_callback", None))
        tool_error_existing = self._callbacks(getattr(agent, "on_tool_error_callback", None))
        before_model_existing = self._callbacks(getattr(agent, "before_model_callback", None))

        async def before_tool_chain(tool: Any, args: dict[str, Any], tool_context: Any) -> Any:
            decision = await self.before_tool_callback(tool, args, tool_context)
            if decision is not None:
                return decision
            for callback in before_tool_existing:
                result = await _maybe_await(
                    callback(tool=tool, args=args, tool_context=tool_context)
                )
                if result is not None:
                    return result
            return None

        async def after_tool_chain(
            tool: Any,
            args: dict[str, Any],
            tool_context: Any,
            tool_response: Any,
        ) -> Any:
            final_response = tool_response
            for callback in after_tool_existing:
                result = await _maybe_await(
                    callback(
                        tool=tool,
                        args=args,
                        tool_context=tool_context,
                        tool_response=final_response,
                    )
                )
                if result is not None:
                    final_response = result
                    break
            await self.after_tool_callback(
                tool=tool,
                args=args,
                tool_context=tool_context,
                tool_response=final_response,
            )
            return None if final_response is tool_response else final_response

        async def tool_error_chain(
            tool: Any,
            args: dict[str, Any],
            tool_context: Any,
            error: Exception,
        ) -> Any:
            await self.on_tool_error_callback(
                tool=tool,
                args=args,
                tool_context=tool_context,
                error=error,
            )
            for callback in tool_error_existing:
                result = await _maybe_await(
                    callback(
                        tool=tool,
                        args=args,
                        tool_context=tool_context,
                        error=error,
                    )
                )
                if result is not None:
                    return result
            return None

        async def before_model_chain(callback_context: Any, llm_request: Any) -> Any:
            for callback in before_model_existing:
                result = await _maybe_await(
                    callback(
                        callback_context=callback_context,
                        llm_request=llm_request,
                    )
                )
                if result is not None:
                    return result
            await self.before_model_callback(
                callback_context=callback_context,
                llm_request=llm_request,
            )
            return None

        agent.before_tool_callback = before_tool_chain
        agent.after_tool_callback = after_tool_chain
        agent.on_tool_error_callback = tool_error_chain
        agent.before_model_callback = before_model_chain
        self._bound_agent_ids.add(id(agent))
        return agent

    def to_trace(self) -> list[dict[str, Any]]:
        '''Return a detached copy of the GHOSTCAP events for this adapter.'''
        return self.recorder.to_list()
