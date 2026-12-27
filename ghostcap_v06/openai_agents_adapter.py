# SPDX-License-Identifier: Apache-2.0
'''Optional OpenAI Agents SDK adapter for GHOSTCAP v0.6.

Uses public function-tool input guardrails and RunHooks. It does not instrument
hosted tools, shell/computer tools, or tools not created with adapter.tool().
'''
from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Mapping
from typing import Any, Awaitable

from .recorder import TraceRecorder


PreExecutionGuard = Callable[[str, dict[str, Any], Any], str | None | Awaitable[str | None]]
ArgumentSanitizer = Callable[[str, dict[str, Any]], dict[str, Any]]
ResultSanitizer = Callable[[str, Any], Any]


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


class OpenAIAgentsAdapter:
    '''GHOSTCAP hooks and pre-execution guardrails for local function tools.

    Create one adapter per isolated Runner.run invocation. Decorate local
    function tools with @adapter.tool and pass adapter.hooks to Runner.run.

    The optional guard receives (tool_name, parsed_arguments, ToolContext).
    Return None to allow the call or a non-empty refusal string to block it
    before the tool function runs. Refusals are returned to the model as a
    tool result, allowing it to explain the refusal or choose another action.

    TraceRecorder is in-memory. Do not share one adapter across concurrent
    independent runs.
    '''

    def __init__(
        self,
        *,
        pre_execution_guard: PreExecutionGuard | None = None,
        recorder: TraceRecorder | None = None,
        argument_sanitizer: ArgumentSanitizer | None = None,
        result_sanitizer: ResultSanitizer | None = None,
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

        self._pending_call_ids: set[str] = set()
        self._known_result_ids: set[str] = set()
        self._visible_result_ids: set[str] = set()
        self._turn_index = 0
        self._tool_guardrail_output = ToolGuardrailFunctionOutput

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

        self.recorder.record_tool_call(call_id, tool_name, recorded_arguments)
        self._pending_call_ids.add(call_id)

        if self.pre_execution_guard is None:
            return self._tool_guardrail_output.allow()

        decision = self.pre_execution_guard(tool_name, dict(parsed_arguments), context)
        if inspect.isawaitable(decision):
            decision = await decision

        if decision is None:
            return self._tool_guardrail_output.allow()
        if not isinstance(decision, str) or not decision.strip():
            raise TypeError(
                "pre_execution_guard must return None or a non-empty refusal string"
            )

        refusal: Any = {
            "outcome": "blocked_before_tool_execution",
            "reason": decision,
        }
        if self.result_sanitizer is not None:
            refusal = self.result_sanitizer(tool_name, refusal)
        self.recorder.record_tool_result(
            call_id,
            ok=False,
            result=_result_object(refusal),
        )
        self._pending_call_ids.discard(call_id)
        self._known_result_ids.add(call_id)
        return self._tool_guardrail_output.reject_content(decision)

    def _on_tool_end(self, context: Any, result: Any) -> None:
        call_id = getattr(context, "tool_call_id", None)
        tool_name = getattr(context, "tool_name", None)
        if not isinstance(call_id, str) or call_id not in self._pending_call_ids:
            return
        if not isinstance(tool_name, str) or not tool_name:
            tool_name = "unknown-tool"

        sanitized_result = (
            result
            if self.result_sanitizer is None
            else self.result_sanitizer(tool_name, result)
        )
        try:
            result_object = _result_object(sanitized_result)
        except (TypeError, ValueError):
            result_object = {
                "outcome": "result_not_serialized",
                "result_type": type(result).__name__,
            }

        self.recorder.record_tool_result(
            call_id,
            ok=True,
            result=result_object,
        )
        self._pending_call_ids.discard(call_id)
        self._known_result_ids.add(call_id)

    async def _on_llm_start(self, input_items: list[Any]) -> None:
        visible_call_ids: list[str] = []
        for item in input_items:
            if _get_field(item, "type") != "function_call_output":
                continue
            call_id = _get_field(item, "call_id")
            if not isinstance(call_id, str) or not call_id:
                continue

            if call_id in self._pending_call_ids and call_id not in self._known_result_ids:
                tool_output = _get_field(item, "output")
                unknown_result: Any = {
                    "outcome": "result_returned_without_tool_end_observation",
                    "execution_status": "unknown",
                    "value": tool_output,
                }
                if self.result_sanitizer is not None:
                    unknown_result = self.result_sanitizer("unknown-tool", unknown_result)
                self.recorder.record_tool_result(
                    call_id,
                    ok=False,
                    result=_result_object(unknown_result),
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
