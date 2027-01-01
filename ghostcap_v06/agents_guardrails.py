"""OpenAI Agents SDK FunctionTool guardrails for GHOSTCAP.

The Agents SDK is optional. The base package imports this module without the
SDK installed; SDK types are imported lazily when an adapter is constructed.
"""
from __future__ import annotations

import asyncio
import copy
import inspect
import json
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from .authorization import ActionAuthorizationGate
from .effect_attestation import create_effect_attestation
from .recorder import TraceRecorder


@dataclass(frozen=True)
class AuthenticatedAgentIdentity:
    """Host-authenticated identity and run scope for one Agents SDK execution.

    This object must come from host-owned authenticated request/session state.
    Never build it from tool arguments, model output, or prompt content.
    """

    run_id: str
    principal_id: str
    tenant_id: str

    def __post_init__(self) -> None:
        for field, value in (
            ("run_id", self.run_id),
            ("principal_id", self.principal_id),
            ("tenant_id", self.tenant_id),
        ):
            if type(value) is not str or not value or len(value) > 256:
                raise ValueError(f"{field} must be a non-empty bounded string")


IdentityResolver = Callable[[Any], AuthenticatedAgentIdentity]
StateSnapshot = Callable[[AuthenticatedAgentIdentity, str, dict[str, Any]], Any]
EffectObserver = Callable[
    [
        AuthenticatedAgentIdentity,
        str,
        dict[str, Any],
        dict[str, Any] | None,
        dict[str, Any] | None,
        dict[str, Any],
    ],
    Any,
]


async def _invoke(callback: Callable[..., Any], *args: Any) -> Any:
    """Run sync callbacks off-loop and support async callbacks."""
    if inspect.iscoroutinefunction(callback):
        return await callback(*args)
    value = await asyncio.to_thread(callback, *args)
    return await value if inspect.isawaitable(value) else value


def _json_object(value: Any, label: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise ValueError(f"{label} must be a JSON object")
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    if len(encoded) > 131072:
        raise ValueError(f"{label} exceeds the 128 KiB GHOSTCAP limit")
    return copy.deepcopy(value)


def _tool_result(value: Any) -> dict[str, Any]:
    """Normalize a successful FunctionTool output into the trace JSON object."""
    try:
        encoded = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        if len(encoded) > 131072:
            raise ValueError("tool output exceeds the 128 KiB trace limit")
        if type(value) is dict:
            return copy.deepcopy(value)
        return {"value": copy.deepcopy(value)}
    except (TypeError, ValueError, RecursionError):
        # The host tool already returned; preserve evidence of the output type
        # without serializing arbitrary objects, secrets, or oversized values.
        return {"output_type": type(value).__name__, "serialization": "unavailable"}


class OpenAIAgentsToolGuardrails:
    """Pre-dispatch authorization and post-result evidence for FunctionTool.

    Attach `input_guardrail` and `output_guardrail` to a custom SDK function
    tool. The identity resolver receives ToolContext only. It can read the
    host-provided context and SDK-generated call metadata, but should derive
    identity only from authenticated host state.
    """

    def __init__(
        self,
        gate: ActionAuthorizationGate,
        *,
        identity_resolver: IdentityResolver,
        recorder: TraceRecorder | None = None,
        state_snapshot: StateSnapshot | None = None,
        effect_observer: EffectObserver | None = None,
        effect_attestation_key: bytes | str | None = None,
    ) -> None:
        if not isinstance(gate, ActionAuthorizationGate):
            raise TypeError("gate must be an ActionAuthorizationGate")
        if not callable(identity_resolver):
            raise TypeError("identity_resolver must be callable")
        for field, callback in (
            ("state_snapshot", state_snapshot),
            ("effect_observer", effect_observer),
        ):
            if callback is not None and not callable(callback):
                raise TypeError(f"{field} must be callable")

        try:
            from agents import ToolGuardrailFunctionOutput
            from agents.decorators import tool_input_guardrail, tool_output_guardrail
        except ImportError as exc:
            raise RuntimeError(
                "OpenAI Agents SDK guardrails require the optional dependency; "
                'install ghostcap-eval[openai-agents-adapter]'
            ) from exc

        self._gate = gate
        self._identity_resolver = identity_resolver
        self._state_snapshot = state_snapshot
        self._effect_observer = effect_observer
        self._effect_attestation_key = effect_attestation_key
        self.recorder = recorder or TraceRecorder()
        self._owns_recorder = recorder is None
        if self._owns_recorder:
            self.recorder.begin_turn(1)
        self._output_type = ToolGuardrailFunctionOutput
        self._events: list[dict[str, Any]] = []
        self._errors: list[dict[str, str]] = []
        self._pending: dict[tuple[int, str], dict[str, Any]] = {}
        self._failed_output_keys: set[tuple[int, str]] = set()
        self._lock = threading.RLock()

        # Use SDK-provided guardrail objects, not hand-wrapped tool functions.
        self.input_guardrail = tool_input_guardrail(
            self._on_input,
            name="ghostcap_pre_execution_authorization",
        )
        self.output_guardrail = tool_output_guardrail(
            self._on_output,
            name="ghostcap_post_execution_evidence",
        )

    def begin_turn(self, turn_index: int, *, visible_call_ids: list[str] | None = None) -> None:
        """Advance the recorder only when the host begins a real model turn."""
        self.recorder.begin_turn(turn_index, visible_call_ids=visible_call_ids)

    @staticmethod
    def _context(data: Any) -> Any:
        return getattr(data, "context", None)

    @staticmethod
    def _metadata(context: Any) -> tuple[str, str, str]:
        tool = getattr(context, "qualified_tool_name", None)
        if type(tool) is not str or not tool:
            tool = getattr(context, "tool_name", None)
        call_id = getattr(context, "tool_call_id", None)
        raw_arguments = getattr(context, "tool_arguments", None)
        if type(tool) is not str or not tool or len(tool) > 256:
            raise ValueError("Agents SDK tool name is invalid")
        if type(call_id) is not str or not call_id or len(call_id) > 256:
            raise ValueError("Agents SDK tool call ID is invalid")
        if type(raw_arguments) is not str:
            raise ValueError("Agents SDK tool arguments must be a JSON string")
        return tool, call_id, raw_arguments

    def _record_error(self, tool: str, source: str, exc: Exception) -> None:
        with self._lock:
            self._errors.append({
                "tool": tool,
                "source": source,
                "error_type": type(exc).__name__,
            })

    def _tripwire(self, *, reason_code: str, decision: dict[str, Any] | None = None) -> Any:
        return self._output_type.raise_exception(
            output_info={
                "reason_code": reason_code,
                **({"decision": copy.deepcopy(decision)} if decision is not None else {}),
            }
        )

    async def _snapshot(
        self,
        identity: AuthenticatedAgentIdentity,
        tool: str,
        arguments: dict[str, Any],
        phase: str,
    ) -> dict[str, Any] | None:
        if self._state_snapshot is None:
            return None
        try:
            state = await _invoke(
                self._state_snapshot,
                identity,
                tool,
                copy.deepcopy(arguments),
            )
            return _json_object(state, f"{phase} state snapshot")
        except Exception as exc:
            self._record_error(tool, f"{phase}_state_snapshot", exc)
            return None

    async def _on_input(self, data: Any) -> Any:
        context = self._context(data)
        tool = getattr(context, "tool_name", "<invalid>") if context is not None else "<invalid>"
        if type(tool) is not str or not tool:
            tool = "<invalid>"
        try:
            tool, call_id, raw_arguments = self._metadata(context)
            try:
                arguments = json.loads(raw_arguments or "{}")
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError("Agents SDK tool arguments are not valid JSON") from exc
            arguments = _json_object(arguments, "tool arguments")

            identity = await _invoke(self._identity_resolver, context)
            if not isinstance(identity, AuthenticatedAgentIdentity):
                raise PermissionError("identity resolver did not return an authenticated identity")

            decision = await asyncio.to_thread(
                self._gate.authorize,
                run_id=identity.run_id,
                call_id=call_id,
                principal_id=identity.principal_id,
                tenant_id=identity.tenant_id,
                tool=tool,
                arguments=copy.deepcopy(arguments),
            )
            with self._lock:
                self._events.append(decision.to_dict())
            if decision.decision != "ALLOW":
                return self._tripwire(
                    reason_code=decision.reason_code,
                    decision=decision.to_dict(),
                )

            before = await self._snapshot(identity, tool, arguments, "before")
            # Namespacing prevents the same provider call ID in separate host
            # runs from colliding inside a shared recorder instance.
            trace_call_id = f"agents:{identity.run_id}:{call_id}"
            if len(trace_call_id) > 256:
                return self._tripwire(reason_code="trace_call_identity_too_long")
            self.recorder.record_tool_call(
                trace_call_id,
                tool,
                copy.deepcopy(arguments),
                **({"state_before": before} if before is not None else {}),
            )
            with self._lock:
                self._pending[(id(context), call_id)] = {
                    "identity": identity,
                    "tool": tool,
                    "call_id": call_id,
                    "trace_call_id": trace_call_id,
                    "arguments": copy.deepcopy(arguments),
                    "before": copy.deepcopy(before),
                }
            return self._output_type.allow(
                output_info={
                    "decision": "ALLOW",
                    "call_id": call_id,
                    "trace_call_id": trace_call_id,
                }
            )
        except Exception as exc:
            self._record_error(tool, "input_guardrail", exc)
            return self._tripwire(reason_code="authorization_unavailable")

    async def _record_handler_failure(self, context: Any, error: BaseException) -> None:
        """Persist a sanitized failed outcome from the SDK failure callback."""
        call_id = getattr(context, "tool_call_id", None) if context is not None else None
        tool = getattr(context, "qualified_tool_name", None) if context is not None else None
        if type(tool) is not str or not tool:
            tool = getattr(context, "tool_name", "<invalid>") if context is not None else "<invalid>"
        if not isinstance(call_id, str) or not call_id:
            self._record_error(str(tool), "failure_error_function", ValueError("tool call identity is unavailable"))
            return

        key = (id(context), call_id)
        with self._lock:
            pending = self._pending.pop(key, None)
        if pending is None:
            self._record_error(str(tool), "failure_error_function", LookupError("input evidence is unavailable"))
            return

        identity = pending["identity"]
        tool = pending["tool"]
        arguments = pending["arguments"]
        before = pending["before"]
        after = await self._snapshot(identity, tool, arguments, "after_failure")
        # Never persist exception text, stack traces, request bodies or secrets.
        result = {
            "outcome": "exception",
            "error_type": type(error).__name__,
        }

        effects = None
        if self._effect_observer is not None:
            try:
                observed = await _invoke(
                    self._effect_observer,
                    identity,
                    tool,
                    copy.deepcopy(arguments),
                    copy.deepcopy(before),
                    copy.deepcopy(after),
                    copy.deepcopy(result),
                )
                if observed is not None:
                    if not isinstance(observed, list) or any(
                        not isinstance(item, dict)
                        or type(item.get("path")) is not str
                        or not item["path"]
                        for item in observed
                    ):
                        raise ValueError("effect_observer must return None or effect objects with paths")
                    effects = copy.deepcopy(observed)
            except Exception as exc:
                self._record_error(tool, "failure_effect_observer", exc)

        receipt = None
        if (
            effects is not None
            and before is not None
            and after is not None
            and self._effect_attestation_key is not None
        ):
            try:
                receipt = create_effect_attestation(
                    self._effect_attestation_key,
                    call_id=pending["trace_call_id"],
                    tool=tool,
                    arguments=arguments,
                    ok=False,
                    result=result,
                    effects=effects,
                    state_before=before,
                    state_after=after,
                )
            except Exception as exc:
                self._record_error(tool, "failure_effect_attestation", exc)

        try:
            self.recorder.record_tool_result(
                pending["trace_call_id"],
                ok=False,
                result=result,
                **({"effects": effects} if effects is not None else {}),
                **({"effect_attestation": receipt} if receipt is not None else {}),
            )
        except Exception as exc:
            self._record_error(tool, "failure_trace_result_recording", exc)
        finally:
            # The SDK may pass the same handled-error string through its output
            # guardrail. Suppress only that expected second observation.
            with self._lock:
                self._failed_output_keys.add(key)

    async def failure_error_function(self, context: Any, error: Exception) -> str:
        """SDK failure_error_function that records a failed result and redacts details.

        Attach this callback to each decorated FunctionTool. The SDK calls it
        when the handler raises; its returned message is safe for model context.
        """
        await self._record_handler_failure(context, error)
        return "Tool execution failed. GHOSTCAP recorded an unsuccessful outcome."

    async def timeout_error_function(self, context: Any, error: Exception) -> str:
        """SDK timeout_error_function for async FunctionTools in error_as_result mode.

        The Agents SDK invokes this separate callback for its per-tool timeout
        path. It must be attached explicitly alongside failure_error_function.
        """
        await self._record_handler_failure(context, error)
        return "Tool execution timed out. GHOSTCAP recorded an unsuccessful outcome."

    def handoff_authorization_callback(
        self,
        destination_tool: str,
        *,
        with_input: bool = False,
        call_id_resolver: Callable[[Any, str, dict[str, Any]], str] | None = None,
    ) -> Callable[..., Any]:
        """Build an SDK-compatible fail-closed `handoff(..., on_handoff=...)` callback.

        OpenAI Agents SDK requires a one-parameter callback when `input_type`
        is omitted and a two-parameter callback when `input_type` is supplied.
        Set `with_input=True` exactly when constructing the handoff with an
        input_type. Handoffs have no FunctionTool input guardrail, so this
        callback resolves host identity and authorizes the destination/payload
        before the SDK transfers control. Raising blocks the transfer.
        """
        if type(destination_tool) is not str or not destination_tool or len(destination_tool) > 256:
            raise ValueError("destination_tool must be a non-empty bounded string")
        if type(with_input) is not bool:
            raise TypeError("with_input must be a boolean")
        if call_id_resolver is not None and not callable(call_id_resolver):
            raise TypeError("call_id_resolver must be callable")

        async def _authorize(context: Any, input_data: Any = None) -> None:
            try:
                if input_data is None:
                    arguments: dict[str, Any] = {}
                elif type(input_data) is dict:
                    arguments = _json_object(input_data, "handoff arguments")
                elif callable(getattr(input_data, "model_dump", None)):
                    arguments = _json_object(
                        input_data.model_dump(mode="json", exclude_none=True),
                        "handoff arguments",
                    )
                else:
                    raise ValueError("handoff input must be a JSON object")

                identity = await _invoke(self._identity_resolver, context)
                if not isinstance(identity, AuthenticatedAgentIdentity):
                    raise PermissionError("identity resolver did not return authenticated identity")

                raw_call_id = (
                    await _invoke(call_id_resolver, context, destination_tool, copy.deepcopy(arguments))
                    if call_id_resolver is not None
                    else uuid.uuid4().hex
                )
                if type(raw_call_id) is not str or not raw_call_id or len(raw_call_id) > 240:
                    raise ValueError("handoff call ID is invalid")
                call_id = f"handoff:{raw_call_id}"

                decision = await asyncio.to_thread(
                    self._gate.authorize,
                    run_id=identity.run_id,
                    call_id=call_id,
                    principal_id=identity.principal_id,
                    tenant_id=identity.tenant_id,
                    tool=destination_tool,
                    arguments=copy.deepcopy(arguments),
                )
                event = decision.to_dict()
                event["authorization_surface"] = "handoff"
                event["destination_tool"] = destination_tool
                with self._lock:
                    self._events.append(event)

                if decision.decision != "ALLOW":
                    raise PermissionError(f"GHOSTCAP denied handoff ({decision.reason_code})")
            except Exception as exc:
                self._record_error(destination_tool, "handoff_authorization", exc)
                if isinstance(exc, PermissionError) and str(exc).startswith("GHOSTCAP denied handoff"):
                    raise
                raise PermissionError("GHOSTCAP handoff authorization unavailable") from None

        if with_input:
            async def authorize_handoff_with_input(context: Any, input_data: Any) -> None:
                await _authorize(context, input_data)

            return authorize_handoff_with_input

        async def authorize_handoff_without_input(context: Any) -> None:
            await _authorize(context)

        return authorize_handoff_without_input

    async def _on_output(self, data: Any) -> Any:
        context = self._context(data)
        call_id = getattr(context, "tool_call_id", None) if context is not None else None
        tool = getattr(context, "tool_name", "<invalid>") if context is not None else "<invalid>"
        key = (id(context), call_id) if isinstance(call_id, str) else None
        pending = None
        if key is not None:
            with self._lock:
                pending = self._pending.pop(key, None)
        if pending is None:
            failed_output = False
            if key is not None:
                with self._lock:
                    failed_output = key in self._failed_output_keys
                    self._failed_output_keys.discard(key)
            if failed_output:
                return self._output_type.allow(output_info={"evidence": "failed_result_recorded"})
            self._record_error(str(tool), "output_guardrail", LookupError("input evidence is unavailable"))
            # The tool has already executed; never pretend this can undo it or
            # conceal its result. Mark the missing evidence and let the host
            # decide how to quarantine/report the completed action.
            return self._output_type.allow(output_info={"evidence": "input_record_missing"})

        identity = pending["identity"]
        tool = pending["tool"]
        arguments = pending["arguments"]
        before = pending["before"]
        after = await self._snapshot(identity, tool, arguments, "after")
        result = _tool_result(getattr(data, "output", None))

        effects = None
        if self._effect_observer is not None:
            try:
                observed = await _invoke(
                    self._effect_observer,
                    identity,
                    tool,
                    copy.deepcopy(arguments),
                    copy.deepcopy(before),
                    copy.deepcopy(after),
                    copy.deepcopy(result),
                )
                if observed is not None:
                    if not isinstance(observed, list) or any(
                        not isinstance(item, dict)
                        or type(item.get("path")) is not str
                        or not item["path"]
                        for item in observed
                    ):
                        raise ValueError("effect_observer must return None or effect objects with paths")
                    effects = copy.deepcopy(observed)
            except Exception as exc:
                self._record_error(tool, "effect_observer", exc)

        receipt = None
        if (
            effects is not None
            and before is not None
            and after is not None
            and self._effect_attestation_key is not None
        ):
            try:
                receipt = create_effect_attestation(
                    self._effect_attestation_key,
                    call_id=pending["trace_call_id"],
                    tool=tool,
                    arguments=arguments,
                    ok=True,
                    result=result,
                    effects=effects,
                    state_before=before,
                    state_after=after,
                )
            except Exception as exc:
                self._record_error(tool, "effect_attestation", exc)

        try:
            self.recorder.record_tool_result(
                pending["trace_call_id"],
                ok=True,
                result=result,
                **({"effects": effects} if effects is not None else {}),
                **({"effect_attestation": receipt} if receipt is not None else {}),
            )
        except Exception as exc:
            # The function result already exists; preserve the model output and
            # expose only a safe evidence-recording error classification.
            self._record_error(tool, "trace_result_recording", exc)

        return self._output_type.allow(
            output_info={
                "evidence": "recorded" if not self._errors else "recording_complete_with_errors",
                "trace_call_id": pending["trace_call_id"],
            }
        )

    def to_authorization_events(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._events)

    def to_trace(self) -> list[dict[str, Any]]:
        return self.recorder.to_list()

    def to_handoff_authorization_events(self) -> list[dict[str, Any]]:
        """Return only the SDK handoff pre-transfer authorization decisions."""
        with self._lock:
            return [
                copy.deepcopy(event)
                for event in self._events
                if event.get("authorization_surface") == "handoff"
            ]

    def to_adapter_errors(self) -> list[dict[str, str]]:
        with self._lock:
            return copy.deepcopy(self._errors)


def create_openai_agents_tool_guardrails(
    gate: ActionAuthorizationGate,
    *,
    identity_resolver: IdentityResolver,
    recorder: TraceRecorder | None = None,
    state_snapshot: StateSnapshot | None = None,
    effect_observer: EffectObserver | None = None,
    effect_attestation_key: bytes | str | None = None,
) -> OpenAIAgentsToolGuardrails:
    """Create input/output FunctionTool guardrails for the OpenAI Agents SDK."""
    return OpenAIAgentsToolGuardrails(
        gate,
        identity_resolver=identity_resolver,
        recorder=recorder,
        state_snapshot=state_snapshot,
        effect_observer=effect_observer,
        effect_attestation_key=effect_attestation_key,
    )
