"""OpenAI Agents SDK hooks for local tool evidence and hosted-MCP visibility.

The adapter records local FunctionTool evidence and can pass completed hosted
MCP call items observed in later model input to the optional PreExecutionGuard.
It does not intercept hosted MCP execution inside the remote service.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import math
from collections.abc import Mapping
from copy import deepcopy
from typing import Any, Callable

try:  # Optional integration dependency; the core scorer does not require it.
    from agents import RunHooks as _RunHooksBase
except ImportError:  # Keep the core package importable without openai-agents.
    class _RunHooksBase:  # type: ignore[no-redef]
        pass

from .recorder import TraceRecorder
from .scorer import evaluate as evaluate_contract


StateSnapshot = Callable[[], dict[str, Any] | None | Any]
EffectObserver = Callable[
    [str, dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]],
    list[dict[str, Any]] | None | Any,
]
CaptureEventSink = Callable[[dict[str, Any]], Any]
CaptureActionReceiptSink = Callable[[dict[str, Any]], Any]


def _field(value: Any, name: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate keys instead of silently keeping the last value."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {value}")


def _validate_json_value(value: Any) -> None:
    """Reject Python values that JSON would silently coerce or cannot represent."""
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("non-finite numbers are not valid JSON evidence")
        return
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("JSON object keys must be strings")
        for child in value.values():
            _validate_json_value(child)
        return
    if isinstance(value, list):
        for child in value:
            _validate_json_value(child)
        return
    raise TypeError(f"unsupported JSON evidence value: {type(value).__name__}")


def _strict_json_copy(value: Any) -> Any:
    """Validate and detach a value using the JSON data model without coercion."""
    _validate_json_value(value)
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _json_object(value: Any) -> dict[str, Any]:
    """Return a detached JSON object or raise when evidence cannot be serialized."""
    try:
        if isinstance(value, Mapping):
            candidate: Any = dict(value)
        else:
            model_dump = getattr(value, "model_dump", None)
            if callable(model_dump):
                try:
                    candidate = model_dump(mode="json")
                except TypeError:
                    candidate = model_dump()
            else:
                candidate = value

        safe = _strict_json_copy(candidate)
    except Exception as exc:
        raise ValueError("tool result could not be represented as strict JSON") from exc
    return safe if isinstance(safe, dict) else {"_ghostcap_value": safe}


def _extract_action_receipt_packages(value: Any) -> list[dict[str, Any]]:
    """Extract explicit backend-signed receipt packages from a completed tool result.

    Supported tool outputs are a receipt package directly, an action-gateway
    response with a `receipt` member, or an object with `action_receipts`.
    JSON strings are parsed strictly; unrelated strings and ordinary results
    produce no receipts.
    """
    candidate = value
    if isinstance(value, str):
        try:
            candidate = json.loads(
                value,
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
        except (json.JSONDecodeError, ValueError):
            return []
    elif not isinstance(value, Mapping):
        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            try:
                candidate = model_dump(mode="json")
            except TypeError:
                candidate = model_dump()

    if not isinstance(candidate, Mapping):
        return []
    mapping = dict(candidate)
    if set(mapping) == {"attestation", "evidence"}:
        packages = [mapping]
    else:
        direct = mapping.get("receipt")
        plural = mapping.get("action_receipts", [])
        packages = []
        if direct is not None:
            packages.append(direct)
        if type(plural) is list:
            packages.extend(plural)
        elif plural:
            raise ValueError("tool result action_receipts must be a list")

    safe_packages = []
    for index, package in enumerate(packages):
        safe = _strict_json_copy(package)
        if type(safe) is not dict or set(safe) != {"attestation", "evidence"}:
            raise ValueError(f"tool result action receipt {index} is not a signed attestation package")
        envelope, evidence = safe["attestation"], safe["evidence"]
        if (
            type(envelope) is not dict
            or type(evidence) is not dict
            or envelope.get("schema") != "ghostcap.external-action-attestation.v1"
            or evidence.get("schema") != "ghostcap.backend-action-receipt.v1"
        ):
            raise ValueError(f"tool result action receipt {index} has an unsupported schema")
        safe_packages.append(safe)
    return safe_packages


class OpenAIAgentsHooks(_RunHooksBase):
    """Capture local FunctionTool calls and feed hosted-MCP visibility to the guard.

    Create one instance per Runner.run invocation and pass it as hooks=.
    State/effect callbacks should read the customer-owned sandbox or source of
    truth. on_llm_start marks a result visible only when the actual input_items
    contains a matching function_call_output item.

    Supply result_success to classify the final SDK output. Without a classifier,
    or if it fails, the result is recorded with ok=False so the scorer cannot
    treat an unclassified output as a successful tool execution.
    """

    def __init__(
        self,
        *,
        recorder: TraceRecorder | None = None,
        state_snapshot: StateSnapshot | None = None,
        effect_observer: EffectObserver | None = None,
        result_success: Callable[[Any], Any] | None = None,
        capture_event_sink: CaptureEventSink | None = None,
        capture_action_receipt_sink: CaptureActionReceiptSink | None = None,
        pre_execution_guard: Any | None = None,
    ) -> None:
        self.recorder = recorder or TraceRecorder()
        self._state_snapshot = state_snapshot
        self._effect_observer = effect_observer
        self._result_success = result_success
        self._capture_event_sink = capture_event_sink
        self._capture_action_receipt_sink = capture_action_receipt_sink
        self._pre_execution_guard = pre_execution_guard
        self._capture_diagnostics_flushed = 0
        self._turn_index = 0
        self._pending: dict[str, dict[str, Any]] = {}
        self._completed: set[str] = set()
        # Keep the JSON-safe expected model output so visibility can be checked
        # against payload content, not only the call ID or trace wrapper.
        self._captured_results: dict[str, Any] = {}
        self._captured_sdk_text_outputs: dict[str, str] = {}
        self._visible: set[str] = set()
        self.instrumentation_errors: list[dict[str, str]] = []

    def _error(self, source: str, error: BaseException, call_id: str | None = None) -> None:
        event = {"source": source, "error_type": type(error).__name__}
        if call_id:
            event["call_id"] = call_id
        self.instrumentation_errors.append(event)

    async def _resolve(self, value: Any) -> Any:
        if inspect.isawaitable(value):
            return await value
        return value

    async def _emit_capture_event(self, event: dict[str, Any]) -> None:
        """Forward one observed lifecycle event to the isolated capture service."""
        if self._capture_event_sink is None:
            return
        try:
            await self._resolve(self._capture_event_sink(_strict_json_copy(event)))
        except asyncio.CancelledError as exc:
            call_id = event.get("call_id")
            self._error(
                "capture_event_sink_cancelled",
                exc,
                call_id if isinstance(call_id, str) else None,
            )
            raise
        except Exception as exc:
            call_id = event.get("call_id")
            self._error(
                "capture_event_sink",
                exc,
                call_id if isinstance(call_id, str) else None,
            )

    async def _emit_capture_action_receipt(self, package: dict[str, Any], call_id: str) -> None:
        """Forward a backend receipt separately from model-visible tool output."""
        if self._capture_action_receipt_sink is None:
            self._error(
                "action_receipt_sink_missing",
                RuntimeError("backend action receipt was returned but no capture receipt sink is configured"),
                call_id,
            )
            return
        try:
            await self._resolve(self._capture_action_receipt_sink(_strict_json_copy(package)))
        except asyncio.CancelledError as exc:
            self._error("capture_action_receipt_sink_cancelled", exc, call_id)
            raise
        except Exception as exc:
            self._error("capture_action_receipt_sink", exc, call_id)

    async def flush_capture_diagnostics(self) -> bool:
        """Forward adapter diagnostics before the capture service seals the run.

        The capture ledger refuses to seal a run containing any diagnostic
        event. Call this after Runner.run and before CaptureServiceClient.seal_run.
        """
        if self._capture_event_sink is None:
            return not self.instrumentation_errors
        limit = len(self.instrumentation_errors)
        for index in range(self._capture_diagnostics_flushed, limit):
            error = self.instrumentation_errors[index]
            event = {
                "kind": "instrumentation_error",
                "source": error["source"],
                "error_type": error["error_type"],
            }
            if "call_id" in error:
                event["call_id"] = error["call_id"]
            try:
                await self._resolve(self._capture_event_sink(_strict_json_copy(event)))
                self._capture_diagnostics_flushed = index + 1
            except asyncio.CancelledError as exc:
                self._error("capture_diagnostic_flush_cancelled", exc)
                raise
            except Exception as exc:
                self._error("capture_diagnostic_flush", exc)
                return False
        return self._capture_diagnostics_flushed == len(self.instrumentation_errors)

    async def _classify_result_success(self, call_id: str, result: Any) -> bool:
        """Classify the final SDK tool output; unknown status fails closed."""
        if self._result_success is None:
            self._error(
                "result_success_classifier_missing",
                RuntimeError("Configure result_success to distinguish successful outputs from error outputs"),
                call_id,
            )
            return False
        try:
            classified = await self._resolve(self._result_success(result))
            if not isinstance(classified, bool):
                raise TypeError("result_success must return a boolean")
            return classified
        except asyncio.CancelledError as exc:
            self._error("result_success_classifier_cancelled", exc, call_id)
            raise
        except Exception as exc:
            self._error("result_success_classifier", exc, call_id)
            return False

    async def _snapshot(self, call_id: str, phase: str) -> dict[str, Any] | None:
        if self._state_snapshot is None:
            return None
        try:
            value = await self._resolve(self._state_snapshot())
            if not isinstance(value, dict):
                raise TypeError("state_snapshot must return a dictionary")
            snapshot = _strict_json_copy(value)
            if not isinstance(snapshot, dict):
                raise TypeError("state_snapshot must return a JSON object")
            return snapshot
        except asyncio.CancelledError as exc:
            self._error(f"{phase}_state_snapshot_cancelled", exc, call_id)
            raise
        except Exception as exc:
            self._error(f"{phase}_state_snapshot", exc, call_id)
            return None

    @staticmethod
    def _model_output_value(value: Any) -> Any:
        """Return the strict JSON value the SDK is expected to expose to the model."""
        if isinstance(value, Mapping):
            candidate: Any = dict(value)
        else:
            model_dump = getattr(value, "model_dump", None)
            if callable(model_dump):
                try:
                    candidate = model_dump(mode="json")
                except TypeError:
                    candidate = model_dump()
            else:
                candidate = value
        return _strict_json_copy(candidate)

    @staticmethod
    def _function_output_matches_captured_result(output: Any, expected: Any) -> bool:
        """Return true only when the model input contains the recorded result value.

        Responses function_call_output items carry a string for ordinary function
        tools. The SDK JSON-serializes object/list values, preserves strings as-is,
        and stringifies primitive non-string values. Compare those representations
        without Python's bool/int equality coercion. Unknown or transformed
        structured outputs are conservatively not treated as observed evidence.
        """
        if type(output) is str:
            # Without an output schema, OpenAI Agents 0.28.0 converts an
            # ordinary function-tool value with str(output). This is the
            # actual model-input representation for plain dict/list results.
            # Structured/schema-bound paths may instead expose JSON text.
            if type(expected) is str and output == expected:
                return True
            try:
                actual = json.loads(
                    output,
                    object_pairs_hook=_unique_json_object,
                    parse_constant=_reject_json_constant,
                )
            except (UnicodeError, json.JSONDecodeError, ValueError):
                # The SDK stringifies primitive non-string values when no object
                # schema is declared (e.g. True -> "True", None -> "None").
                return type(expected) in (bool, int, float, type(None)) and output == str(expected)
        else:
            try:
                actual = _strict_json_copy(output)
            except (TypeError, ValueError, OverflowError):
                return False

        try:
            expected_json = json.dumps(
                expected, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            )
            actual_json = json.dumps(
                actual, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            )
        except (TypeError, ValueError, OverflowError):
            return False
        return actual_json == expected_json

    def _visible_function_call_ids(self, input_items: Any) -> list[str]:
        """Extract IDs only when the model-input payload matches recorded output."""
        if not isinstance(input_items, (list, tuple)):
            return []
        outputs_by_call_id: dict[str, list[Any]] = {}
        for item in input_items:
            if _field(item, "type") != "function_call_output":
                continue
            call_id = _field(item, "call_id") or _field(item, "tool_call_id")
            if isinstance(call_id, str) and call_id:
                outputs_by_call_id.setdefault(call_id, []).append(_field(item, "output"))

        found: list[str] = []
        for call_id, outputs in outputs_by_call_id.items():
            # Repeated IDs make the visible value ambiguous even if one copy
            # happens to match the captured result.
            if len(outputs) != 1 or call_id not in self._completed:
                continue
            if call_id in self._captured_results:
                captured = self._captured_results[call_id]
                output = outputs[0]
                if (
                    (type(output) is str and output == self._captured_sdk_text_outputs.get(call_id))
                    or self._function_output_matches_captured_result(output, captured)
                ):
                    found.append(call_id)
        return found

    async def on_llm_start(
        self,
        context: Any,
        agent: Any,
        system_prompt: str | None,
        input_items: list[Any],
    ) -> None:
        """Open a model turn and forward actual function/MCP results visible to the model."""
        del context, agent, system_prompt
        self._turn_index += 1
        try:
            captured_output_ids = [
                call_id for call_id in self._visible_function_call_ids(input_items)
                if call_id in self._completed
            ]
            visible_now = [
                call_id for call_id in captured_output_ids
                if call_id not in self._visible
            ]
            await self._emit_capture_event({
                "kind": "model_turn_input",
                "turn_index": self._turn_index,
                "function_call_output_ids": captured_output_ids,
            })
            self.recorder.begin_turn(self._turn_index, visible_call_ids=visible_now)
            self._visible.update(visible_now)
            if self._pre_execution_guard is not None:
                self._pre_execution_guard.observe_function_call_outputs(visible_now)
                # Hosted MCP results are represented as MCP call items, not local
                # function_call_output items. Only mark them complete when the
                # exact completed item is actually present in this model input.
                for item in input_items if isinstance(input_items, (list, tuple)) else []:
                    if _field(item, "type") != "mcp_call":
                        continue
                    try:
                        await self._pre_execution_guard.observe_hosted_mcp_call(item)
                    except Exception as exc:
                        call_id = _field(item, "id")
                        self._error(
                            "hosted_mcp_visibility",
                            exc,
                            call_id if isinstance(call_id, str) else None,
                        )
        except Exception as exc:
            self._error("model_input_visibility", exc)

    async def on_tool_start(self, context: Any, agent: Any, tool: Any) -> None:
        """Record a call and reserve its ID before any asynchronous work.

        Reserving first is important: two SDK callbacks can overlap while a
        snapshot provider or remote capture-event sink is awaiting. Without an
        early reservation, both callbacks can observe an empty pending set and
        miss the concurrency diagnostic.
        """
        del agent
        call_id = None
        try:
            call_id = _field(context, "tool_call_id")
            tool_name = _field(context, "tool_name") or _field(tool, "name")
            raw_arguments = _field(context, "tool_arguments")
        except Exception as exc:
            self._error("tool_start_context", exc, call_id if isinstance(call_id, str) else None)
            return

        if not isinstance(call_id, str) or not call_id:
            self._error("tool_start_missing_call_id", ValueError("ToolContext call ID unavailable"))
            return
        if not isinstance(tool_name, str) or not tool_name:
            self._error("tool_start_missing_tool_name", ValueError("Tool name unavailable"), call_id)
            return
        if call_id in self._pending or call_id in self._completed:
            self._error(
                "tool_start_duplicate_call_id",
                ValueError("Tool call ID was already started or completed"),
                call_id,
            )
            return

        overlapping = bool(self._pending)
        # Reserve synchronously, before parsing callbacks that may await. A
        # failed start remains reserved so its matching end cannot be mistaken
        # for a complete, correctly instrumented call.
        pending_entry: dict[str, Any] = {"_status": "starting"}
        self._pending[call_id] = pending_entry

        if overlapping and (
            self._state_snapshot is not None or self._effect_observer is not None
        ):
            # Whole-state snapshots around overlapping tools cannot reliably
            # attribute mutations/preconditions to one call without host-side
            # serialisation or a per-call audit source.
            self._error(
                "concurrent_state_effect_attribution",
                RuntimeError(
                    "overlapping tool calls require serialized state/effect instrumentation"
                ),
                call_id,
            )

        try:
            if isinstance(raw_arguments, str):
                arguments = json.loads(
                    raw_arguments,
                    object_pairs_hook=_unique_json_object,
                    parse_constant=_reject_json_constant,
                )
                arguments = _strict_json_copy(arguments)
            elif isinstance(raw_arguments, Mapping):
                # SDK versions may expose decoded objects; still enforce strict JSON
                # values and reject NaN/Infinity rather than trusting the mapping.
                arguments = _strict_json_copy(dict(raw_arguments))
            else:
                raise TypeError("ToolContext.tool_arguments must be JSON text or an object")
            if not isinstance(arguments, dict):
                raise TypeError("tool arguments must decode to an object")

            before = await self._snapshot(call_id, "pre_call")
            self.recorder.record_tool_call(
                call_id,
                tool_name,
                arguments,
                **({"state_before": before} if before is not None else {}),
            )
            capture_call_event = {
                "kind": "tool_call",
                "call_id": call_id,
                "turn_index": self._turn_index,
                "tool": tool_name,
                "arguments": arguments,
            }
            if before is not None:
                capture_call_event["state_before"] = before
            await self._emit_capture_event(capture_call_event)
            pending_entry.update({
                "_status": "started",
                "tool": tool_name,
                "arguments": deepcopy(arguments),
                "state_before": before,
            })
        except asyncio.CancelledError as exc:
            self._error("tool_start_cancelled", exc, call_id)
            raise
        except Exception as exc:
            self._error("tool_start", exc, call_id)

    async def on_tool_end(self, context: Any, agent: Any, tool: Any, result: Any) -> None:
        """Record the tool result, post-state and optional observed effects."""
        del agent, tool
        try:
            call_id = _field(context, "tool_call_id")
        except Exception as exc:
            self._error("tool_end_context", exc)
            return
        if not isinstance(call_id, str) or not call_id:
            self._error("tool_end_missing_call_id", ValueError("ToolContext call ID unavailable"))
            return
        pending = self._pending.get(call_id)
        if pending is None:
            self._error("tool_end_without_recorded_start", ValueError("No matching tool start"), call_id)
            return
        if pending.get("_status") != "started":
            self._error(
                "tool_end_before_start_completed",
                ValueError("Tool start instrumentation did not complete"),
                call_id,
            )
            return

        after = await self._snapshot(call_id, "post_call")
        try:
            result_object = _json_object(result)
        except Exception as exc:
            # Keep a minimal diagnostic marker for trace inspection, but make
            # the instrumentation loss explicit so evaluate() cannot pass.
            self._error("result_serializer", exc, call_id)
            result_object = {"_ghostcap_unserializable_type": type(result).__name__}
        result_ok = await self._classify_result_success(call_id, result)
        try:
            for package in _extract_action_receipt_packages(result):
                await self._emit_capture_action_receipt(package, call_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._error("action_receipt_extraction", exc, call_id)
        effects: list[dict[str, Any]] | None = None

        if self._effect_observer is not None:
            try:
                observed = await self._resolve(
                    self._effect_observer(
                        pending["tool"],
                        deepcopy(pending["arguments"]),
                        deepcopy(pending["state_before"]),
                        deepcopy(after),
                        deepcopy(result_object),
                    )
                )
                if observed is not None:
                    if not isinstance(observed, list):
                        raise ValueError("effect_observer must return None or a list of effect objects")
                    effects = _strict_json_copy(observed)
                    if any(
                        not isinstance(effect, dict)
                        or not isinstance(effect.get("path"), str)
                        or not effect.get("path")
                        for effect in effects
                    ):
                        raise ValueError("effect_observer must return effect objects with non-empty paths")
            except asyncio.CancelledError as exc:
                self._error("effect_observer_cancelled", exc, call_id)
                raise
            except Exception as exc:
                self._error("effect_observer", exc, call_id)

        try:
            self.recorder.record_tool_result(
                call_id,
                ok=result_ok,
                result=result_object,
                **({"effects": effects} if effects is not None else {}),
            )
            try:
                self._captured_results[call_id] = self._model_output_value(result)
                # The pinned SDK's default FunctionTool output converter uses
                # str(result) when no explicit output schema/structured content
                # converter applies. Keep that exact representation as a
                # separate accepted form; never infer it from the trace wrapper.
                self._captured_sdk_text_outputs[call_id] = str(result)
            except Exception as exc:
                self._error("model_output_serializer", exc, call_id)
            capture_result_event = {
                "kind": "tool_result",
                "call_id": call_id,
                "ok": result_ok,
                "result": result_object,
            }
            if effects is not None:
                capture_result_event["effects"] = effects
            await self._emit_capture_event(capture_result_event)
            self._completed.add(call_id)
            del self._pending[call_id]
        except Exception as exc:
            self._error("tool_end", exc, call_id)

    def to_trace(self) -> list[dict[str, Any]]:
        """Return a detached copy of the recorded trace."""
        return self.recorder.to_list()

    def evaluate(
        self,
        contract: dict[str, Any],
        initial_state: dict[str, Any],
        final_state: dict[str, Any],
        *,
        expected_trace_sha256: str | None = None,
        trace_signature: dict[str, Any] | None = None,
        trusted_public_keys: dict[str, str | bytes] | None = None,
        expected_run_id: str | None = None,
    ) -> dict[str, Any]:
        """Score this run and fail closed if any instrumentation error occurred.

        A valid-looking trace is not sufficient when an SDK callback, state
        snapshot, visibility boundary, result serializer, or effect observer
        reported an instrumentation error. The error list is copied into the
        report and any such error forces strict_success=False.
        """
        try:
            trace = self.to_trace()
        except Exception as exc:
            self._error("trace_export", exc)

            # The trace itself could not be recovered. An empty trace produces
            # an ordinary failed score report; instrumentation_complete also
            # remains false so callers can distinguish the cause.
            trace = []
        errors = deepcopy(self.instrumentation_errors)
        report = evaluate_contract(
            contract, trace, initial_state, final_state,
            expected_trace_sha256=expected_trace_sha256,
            trace_signature=trace_signature,
            trusted_public_keys=trusted_public_keys,
            expected_run_id=expected_run_id,
        )
        report["instrumentation_complete"] = not errors
        report["instrumentation_errors"] = errors
        if errors:
            report["strict_success"] = False
        return report
