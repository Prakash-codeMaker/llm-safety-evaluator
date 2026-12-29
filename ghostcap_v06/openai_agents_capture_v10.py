# SPDX-License-Identifier: Apache-2.0
"""OpenAI Agents SDK model-boundary capture for GHOSTCAP v0.7-v1.0.

Wraps the public Agents SDK Model interface. Unlike lifecycle-only capture,
this sees the complete normalized Model.get_response invocation: system
instructions, input items, model settings, available tool schemas, output
schema, handoffs and conversation/resume metadata. The provider response is
captured after the delegate returns.

The wrapper does not claim to observe HTTP wire bytes, provider-side logging,
model attention, or tools not wrapped by OpenAIAgentsAdapter.
"""
from __future__ import annotations

import base64
import dataclasses
import enum
import hashlib
import json
import threading
import uuid
from collections.abc import AsyncIterator, Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

try:
    from agents.models.interface import Model
except ImportError:  # Keep the optional integration importable without the SDK.
    Model = object  # type: ignore[assignment,misc]

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .durable_audit_v09 import DurableAuditJournal, canonical_json
from .gateway_audit_service import GatewayAuditClient
from .openai_agents_adapter import OpenAIAgentsAdapter
from .source_effect_attestation_v10 import (
    SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION,
    canonical_sha256,
    ed25519_public_key_b64,
)


class OpenAIAgentsCaptureError(RuntimeError):
    """Raised when SDK-level request evidence cannot be captured completely."""


def _capture_value(value: Any, *, path: str = "$") -> Any:
    """Convert supported SDK values to canonical JSON without lossy repr()."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, enum.Enum):
        return _capture_value(value.value, path=path)
    if isinstance(value, Mapping):
        return {
            str(key): _capture_value(child, path=f"{path}.{key}")
            for key, child in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [
            _capture_value(child, path=f"{path}[{index}]")
            for index, child in enumerate(value)
        ]
    if hasattr(value, "model_dump") and callable(value.model_dump):
        try:
            return _capture_value(value.model_dump(mode="json"), path=path)
        except TypeError:
            return _capture_value(value.model_dump(), path=path)
    if dataclasses.is_dataclass(value):
        return _capture_value(dataclasses.asdict(value), path=path)
    if hasattr(value, "to_dict") and callable(value.to_dict):
        return _capture_value(value.to_dict(), path=path)
    raise TypeError(
        f"Cannot capture {type(value).__name__} at {path} without data loss. "
        "Add a reviewed serializer for this SDK value."
    )


def _capture_function_tool(tool: Any, index: int) -> dict[str, Any]:
    """Capture the public function schema; never serialize the callable body."""
    name = getattr(tool, "name", None)
    description = getattr(tool, "description", None)
    parameters = getattr(tool, "params_json_schema", None)
    if not isinstance(name, str) or not name:
        raise OpenAIAgentsCaptureError(
            f"tool[{index}] has no public name; complete tool capture is unavailable"
        )
    if not isinstance(parameters, Mapping):
        raise OpenAIAgentsCaptureError(
            f"tool {name!r} has no public JSON parameter schema"
        )
    return {
        "kind": "function",
        "name": name,
        "description": description,
        "parameters": _capture_value(parameters, path=f"tools[{index}].parameters"),
        "strict_json_schema": getattr(tool, "strict_json_schema", None),
        "is_enabled": (
            getattr(tool, "is_enabled", None)
            if isinstance(getattr(tool, "is_enabled", None), bool)
            else "dynamic_or_unavailable"
        ),
    }


def _capture_output_schema(schema: Any) -> Any:
    if schema is None:
        return None
    if hasattr(schema, "json_schema"):
        return {
            "name": getattr(schema, "name", None),
            "json_schema": _capture_value(
                getattr(schema, "json_schema"), path="output_schema.json_schema"
            ),
            "strict_json_schema": getattr(schema, "strict_json_schema", None),
        }
    return _capture_value(schema, path="output_schema")


def _capture_handoff(handoff: Any, index: int) -> dict[str, Any]:
    name = getattr(handoff, "tool_name", None)
    description = getattr(handoff, "tool_description", None)
    if not isinstance(name, str) or not name:
        raise OpenAIAgentsCaptureError(
            f"handoff[{index}] lacks a public tool name; complete handoff capture is unavailable"
        )
    schema = getattr(handoff, "input_json_schema", None)
    return {
        "tool_name": name,
        "tool_description": description,
        "input_json_schema": (
            _capture_value(schema, path=f"handoffs[{index}].input_json_schema")
            if schema is not None else None
        ),
        "agent_name": getattr(getattr(handoff, "agent", None), "name", None),
    }


class OpenAIAgentsCaptureGateway:
    """Run-scoped SDK capture, gateway signing, and durable audit evidence.

    Inject a gateway Ed25519 key obtained from the gateway trust domain. The
    source-observer private key must remain in the separate source-observer
    service and is never accepted here. Use a new gateway instance per Runner
    invocation.
    """

    MODEL_OBSERVER_ID = "openai-agents-model-boundary-v1"
    EFFECT_OBSERVER_ID = "openai-agents-state-observer-v1"
    MODEL_BOUNDARY = "sdk_model_request"
    EFFECT_BOUNDARY = "tool_state_store"

    def __init__(
        self,
        *,
        adapter: OpenAIAgentsAdapter,
        journal_path: str | Path | None = None,
        gateway_signing_key: Ed25519PrivateKey | None = None,
        audit_client: GatewayAuditClient | None = None,
        run_id: str | None = None,
        run_nonce: str | None = None,
    ) -> None:
        if not isinstance(adapter, OpenAIAgentsAdapter):
            raise TypeError("adapter must be an OpenAIAgentsAdapter")
        if audit_client is not None:
            if not isinstance(audit_client, GatewayAuditClient):
                raise TypeError("audit_client must be a GatewayAuditClient")
            if journal_path is not None or gateway_signing_key is not None:
                raise ValueError(
                    "remote audit_client cannot be combined with a local journal or gateway private key"
                )
            self.audit_client = audit_client
            self.gateway_signing_key = None
            self.journal = None
            self.gateway_public_key_b64 = audit_client.trusted_public_key_b64
        else:
            if not isinstance(gateway_signing_key, Ed25519PrivateKey):
                raise TypeError("gateway_signing_key must be an Ed25519PrivateKey")
            if journal_path is None:
                raise ValueError("journal_path is required for a local gateway signer")
            self.audit_client = None
            self.gateway_signing_key = gateway_signing_key
            self.journal = DurableAuditJournal(journal_path, gateway_signing_key)
            self.gateway_public_key_b64 = ed25519_public_key_b64(gateway_signing_key)
        self.adapter = adapter
        self.run_id = run_id or ("gcap-sdk-run-" + uuid.uuid4().hex)
        self.run_nonce = run_nonce or (uuid.uuid4().hex + uuid.uuid4().hex)
        if not isinstance(self.run_id, str) or not self.run_id:
            raise ValueError("run_id must be a non-empty string")
        if not isinstance(self.run_nonce, str) or len(self.run_nonce) < 32:
            raise ValueError("run_nonce must contain at least 32 characters")
        self._lock = threading.RLock()
        self._model_requests: list[dict[str, Any]] = []
        self._model_responses: list[dict[str, Any]] = []
        self._responses_by_request: dict[str, dict[str, Any]] = {}
        self._request_ids_by_turn: dict[int, str] = {}
        self._event_chain_built = False
        self._signed_events: list[dict[str, Any]] = []
        self._tool_dispatches: list[dict[str, Any]] = []
        self._tool_dispatch_by_call: dict[str, dict[str, Any]] = {}
        self._signed_tool_result_ids: set[str] = set()
        self.adapter.set_capture_event_callback(self._on_adapter_capture_event)

    def _append_signed_event(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Synchronously sign and durably checkpoint one execution-boundary event."""
        if event_type not in {"model_request", "model_response", "tool_dispatch", "tool_result"}:
            raise OpenAIAgentsCaptureError("unsupported live gateway event type")
        if not isinstance(payload, dict):
            raise OpenAIAgentsCaptureError("live gateway event payload must be an object")
        with self._lock:
            sequence = len(self._signed_events) + 1
            previous_hash = (
                self._signed_events[-1]["event_hash"]
                if self._signed_events else "0" * 64
            )
            unsigned = {
                "sequence": sequence,
                "event_type": event_type,
                "run_id": self.run_id,
                "run_nonce": self.run_nonce,
                "payload": deepcopy(payload),
                "previous_hash": previous_hash,
            }
            try:
                if self.audit_client is not None:
                    signed_event = self.audit_client.append_event(unsigned)
                else:
                    assert self.gateway_signing_key is not None
                    assert self.journal is not None
                    event_hash = hashlib.sha256(canonical_json(unsigned)).hexdigest()
                    signed_event = {
                        **unsigned,
                        "event_hash": event_hash,
                        "signature_ed25519": base64.b64encode(
                            self.gateway_signing_key.sign(bytes.fromhex(event_hash))
                        ).decode("ascii"),
                        "key_id": self.journal.key_id,
                    }
                    self.journal.append_event(signed_event)
            except Exception as error:
                raise OpenAIAgentsCaptureError(
                    f"gateway could not durably append {event_type}"
                ) from error
            if signed_event.get("sequence") != sequence or signed_event.get("event_type") != event_type:
                raise OpenAIAgentsCaptureError("gateway returned an unexpected signed event")
            self._signed_events.append(signed_event)
            return signed_event

    def _on_adapter_capture_event(self, event_type: str, event: dict[str, Any]) -> None:
        """Persist a tool dispatch attempt before the local function body executes."""
        if event_type != "tool_dispatch" or not isinstance(event, dict):
            raise OpenAIAgentsCaptureError("adapter emitted an unsupported capture event")
        call_id = event.get("call_id")
        turn_index = event.get("turn_index")
        tool_name = event.get("tool")
        arguments = event.get("arguments")
        if (
            not isinstance(call_id, str) or not call_id
            or not isinstance(turn_index, int) or isinstance(turn_index, bool)
            or not isinstance(tool_name, str) or not tool_name
            or not isinstance(arguments, dict)
        ):
            raise OpenAIAgentsCaptureError("adapter tool dispatch identity is invalid")
        request_id = self.model_request_id_for_turn(turn_index)
        dispatch = {
            "run_id": self.run_id,
            "call_id": call_id,
            "tool": tool_name,
            "arguments": deepcopy(arguments),
            "model_request_id": request_id,
            "model_turn_index": turn_index,
        }
        with self._lock:
            if call_id in self._tool_dispatch_by_call:
                raise OpenAIAgentsCaptureError("duplicate tool dispatch call ID")
            self._append_signed_event("tool_dispatch", dispatch)
            self._tool_dispatches.append(dispatch)
            self._tool_dispatch_by_call[call_id] = dispatch

    def _flush_pending_tool_results(self, *, require_complete: bool) -> None:
        """Sign completed results after the SDK has established their visibility."""
        trace = self.adapter.to_trace()
        results_by_call = {
            item.get("call_id"): item
            for item in trace
            if item.get("kind") == "tool_result" and isinstance(item.get("call_id"), str)
        }
        with self._lock:
            for dispatch in self._tool_dispatches:
                call_id = dispatch["call_id"]
                if call_id in self._signed_tool_result_ids:
                    continue
                result_event = results_by_call.get(call_id)
                if result_event is None:
                    if require_complete:
                        raise OpenAIAgentsCaptureError(
                            f"tool dispatch {call_id} has no finalized result before the next model request"
                        )
                    continue
                result_record = {
                    "run_id": self.run_id,
                    "call_id": call_id,
                    "ok": result_event["ok"],
                    "result": deepcopy(result_event["result"]),
                    "visible_before_turn": result_event.get("visible_before_turn"),
                }
                if "effects" in result_event:
                    result_record["effects"] = deepcopy(result_event["effects"])
                self._append_signed_event("tool_result", result_record)
                self._signed_tool_result_ids.add(call_id)

    def wrap_model(self, model: Any) -> Any:
        """Return a public Agents SDK Model decorator around a concrete Model."""
        try:
            from agents.models.interface import Model as AgentsModel
        except ImportError as exc:
            raise RuntimeError(
                "Install requirements-openai-agents-reference.txt to use SDK capture"
            ) from exc
        if not isinstance(model, AgentsModel):
            raise TypeError("wrap_model expects a concrete OpenAI Agents SDK Model")

        gateway = self

        class CapturingModel(AgentsModel):
            def __init__(self, delegate: Any) -> None:
                self.delegate = delegate
                self.model = getattr(delegate, "model", None)

            def get_default_model_settings(self) -> Any:
                method = getattr(self.delegate, "get_default_model_settings", None)
                return method() if callable(method) else None

            def _get_request_settings(self, settings: Any, **kwargs: Any) -> Any:
                method = getattr(self.delegate, "_get_request_settings", None)
                return method(settings, **kwargs) if callable(method) else settings

            def get_retry_advice(self, request: Any) -> Any:
                method = getattr(self.delegate, "get_retry_advice", None)
                return method(request) if callable(method) else None

            async def _cleanup_on_run_end(self, owner: object) -> None:
                method = getattr(self.delegate, "_cleanup_on_run_end", None)
                if callable(method):
                    await method(owner)

            async def close(self) -> None:
                method = getattr(self.delegate, "close", None)
                if callable(method):
                    await method()

            async def get_response(
                self,
                system_instructions: str | None,
                input: Any,
                model_settings: Any,
                tools: list[Any],
                output_schema: Any,
                handoffs: list[Any],
                tracing: Any,
                *,
                previous_response_id: str | None,
                conversation_id: str | None,
                prompt: Any,
            ) -> Any:
                request_id = gateway._begin_model_request(
                    model=getattr(self.delegate, "model", None),
                    system_instructions=system_instructions,
                    input=input,
                    model_settings=model_settings,
                    tools=tools,
                    output_schema=output_schema,
                    handoffs=handoffs,
                    tracing=tracing,
                    previous_response_id=previous_response_id,
                    conversation_id=conversation_id,
                    prompt=prompt,
                )
                response = await self.delegate.get_response(
                    system_instructions,
                    input,
                    model_settings,
                    tools,
                    output_schema,
                    handoffs,
                    tracing,
                    previous_response_id=previous_response_id,
                    conversation_id=conversation_id,
                    prompt=prompt,
                )
                gateway._finish_model_response(request_id, response)
                return response

            def stream_response(
                self,
                system_instructions: str | None,
                input: Any,
                model_settings: Any,
                tools: list[Any],
                output_schema: Any,
                handoffs: list[Any],
                tracing: Any,
                *,
                previous_response_id: str | None,
                conversation_id: str | None,
                prompt: Any,
            ) -> AsyncIterator[Any]:
                async def stream() -> AsyncIterator[Any]:
                    request_id = gateway._begin_model_request(
                        model=getattr(self.delegate, "model", None),
                        system_instructions=system_instructions,
                        input=input,
                        model_settings=model_settings,
                        tools=tools,
                        output_schema=output_schema,
                        handoffs=handoffs,
                        tracing=tracing,
                        previous_response_id=previous_response_id,
                        conversation_id=conversation_id,
                        prompt=prompt,
                    )
                    captured_events: list[Any] = []
                    completed = False
                    try:
                        async for event in self.delegate.stream_response(
                            system_instructions,
                            input,
                            model_settings,
                            tools,
                            output_schema,
                            handoffs,
                            tracing,
                            previous_response_id=previous_response_id,
                            conversation_id=conversation_id,
                            prompt=prompt,
                        ):
                            captured_events.append(_capture_value(event, path="stream_event"))
                            yield event
                        completed = True
                    finally:
                        if completed:
                            gateway._finish_model_response(
                                request_id,
                                {"stream_events": captured_events, "stream_complete": True},
                            )
                return stream()

        return CapturingModel(model)

    def _begin_model_request(self, **request: Any) -> str:
        # The SDK's on_llm_start hook has inspected the next request's exact
        # input list. Persist outstanding results with that visibility before
        # recording the next model request.
        self._flush_pending_tool_results(require_complete=True)
        turn_index = self.adapter.current_turn_index
        if turn_index < 1:
            raise OpenAIAgentsCaptureError(
                "RunHooks did not establish a model turn before Model.get_response"
            )
        with self._lock:
            sequence = len(self._model_requests) + 1
            if turn_index in self._request_ids_by_turn:
                raise OpenAIAgentsCaptureError(
                    f"multiple model requests were associated with turn {turn_index}"
                )
            request_id = f"{self.run_id}:model-request:{sequence:06d}"
            raw_input = request["input"]
            if not isinstance(raw_input, list):
                raise OpenAIAgentsCaptureError(
                    "The SDK model boundary did not provide a normalized input-item list"
                )
            tools = request["tools"]
            if not isinstance(tools, list):
                raise OpenAIAgentsCaptureError("model tools must be a list")
            payload = {
                "model": _capture_value(request["model"], path="model"),
                "system_instructions": request["system_instructions"],
                "input": _capture_value(raw_input, path="input"),
                "model_settings": _capture_value(
                    request["model_settings"], path="model_settings"
                ),
                "tools": [
                    _capture_function_tool(tool, index)
                    for index, tool in enumerate(tools)
                ],
                "output_schema": _capture_output_schema(request["output_schema"]),
                "handoffs": [
                    _capture_handoff(handoff, index)
                    for index, handoff in enumerate(request["handoffs"])
                ],
                "tracing": _capture_value(request["tracing"], path="tracing"),
                "previous_response_id": request["previous_response_id"],
                "conversation_id": request["conversation_id"],
                "prompt": (
                    _capture_value(request["prompt"], path="prompt")
                    if request["prompt"] is not None else None
                ),
                "capture_boundary": "OpenAI Agents SDK Model.get_response arguments",
            }
            # Validate the complete request as canonical JSON before recording it.
            canonical_json(payload)
            record = {
                "sequence": sequence,
                "turn_index": turn_index,
                "request_id": request_id,
                "run_id": self.run_id,
                "observer_id": self.MODEL_OBSERVER_ID,
                "boundary": self.MODEL_BOUNDARY,
                "scope": "full_model_request",
                "capture_complete": True,
                "payload": payload,
                "payload_sha256": canonical_sha256(payload),
            }
            self._model_requests.append(record)
            self._request_ids_by_turn[turn_index] = request_id
            # Do not call the delegate model until this request is signed and
            # durably checkpointed by the gateway process.
            self._append_signed_event("model_request", record)
            return request_id

    def _finish_model_response(self, request_id: str, response: Any) -> None:
        with self._lock:
            request = next(
                (item for item in self._model_requests if item["request_id"] == request_id),
                None,
            )
            if request is None:
                raise OpenAIAgentsCaptureError("model response has no captured request")
            if request_id in self._responses_by_request:
                raise OpenAIAgentsCaptureError("duplicate model response for request")
            payload = _capture_value(response, path="model_response")
            record = {
                "run_id": self.run_id,
                "request_id": request_id,
                "turn_index": request["turn_index"],
                "payload": payload,
            }
            canonical_json(record)
            self._model_responses.append(record)
            self._responses_by_request[request_id] = record
            # The response is durably signed before it is returned to the SDK.
            self._append_signed_event("model_response", record)

    def model_request_id_for_turn(self, turn_index: int) -> str:
        with self._lock:
            request_id = self._request_ids_by_turn.get(turn_index)
        if request_id is None:
            raise OpenAIAgentsCaptureError(
                f"no SDK model request has been captured for turn {turn_index}"
            )
        return request_id

    def build_evidence(
        self,
        source_effect_receipts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Build evidence and verify the event-time signed v0.8/v0.9 gateway chain."""
        if not isinstance(source_effect_receipts, list):
            raise TypeError("source_effect_receipts must be a list")
        self._flush_pending_tool_results(require_complete=True)
        with self._lock:
            if self._event_chain_built:
                raise OpenAIAgentsCaptureError(
                    "evidence has already been finalized for this gateway run"
                )
            model_requests = deepcopy(self._model_requests)
            model_responses = deepcopy(self._model_responses)
            request_ids_by_turn = dict(self._request_ids_by_turn)
            if not model_requests or len(model_requests) != len(model_responses):
                raise OpenAIAgentsCaptureError(
                    "every captured SDK model request must have exactly one completed response"
                )

        trace = self.adapter.to_trace()
        calls = [event for event in trace if event.get("kind") == "tool_call"]
        results_by_call = {
            event["call_id"]: event
            for event in trace
            if event.get("kind") == "tool_result"
        }
        dispatches: list[dict[str, Any]] = []
        tool_results: list[dict[str, Any]] = []
        for call in calls:
            call_id = call.get("call_id")
            turn_index = call.get("turn_index")
            if not isinstance(call_id, str) or not isinstance(turn_index, int):
                raise OpenAIAgentsCaptureError("trace contains an invalid tool-call identity")
            result_event = results_by_call.get(call_id)
            if result_event is None:
                raise OpenAIAgentsCaptureError(
                    f"tool call {call_id} has no finalized tool result"
                )
            request_id = request_ids_by_turn.get(turn_index)
            if request_id is None:
                raise OpenAIAgentsCaptureError(
                    f"tool call {call_id} cannot be associated with an SDK request"
                )
            dispatch = self._tool_dispatch_by_call.get(call_id)
            if not isinstance(dispatch, dict):
                raise OpenAIAgentsCaptureError(
                    f"tool call {call_id} has no event-time durable dispatch record"
                )
            if (
                dispatch.get("tool") != call["tool"]
                or dispatch.get("arguments") != call["arguments"]
                or dispatch.get("model_request_id") != request_id
                or dispatch.get("model_turn_index") != turn_index
            ):
                raise OpenAIAgentsCaptureError(
                    f"durable dispatch for {call_id} does not match the SDK trace"
                )
            dispatches.append(deepcopy(dispatch))
            result_record = {
                "run_id": self.run_id,
                "call_id": call_id,
                "ok": result_event["ok"],
                "result": deepcopy(result_event["result"]),
                "visible_before_turn": result_event.get("visible_before_turn"),
            }
            if "effects" in result_event:
                result_record["effects"] = deepcopy(result_event["effects"])
            tool_results.append(result_record)

        state_observations = self.adapter.state_observations
        observations_by_call = {
            item["call_id"]: item for item in state_observations
        }
        if set(observations_by_call) != {call["call_id"] for call in calls}:
            raise OpenAIAgentsCaptureError(
                "complete per-call source-state snapshots are required for v0.7 capture validation"
            )
        effect_observations: list[dict[str, Any]] = []
        for sequence, dispatch in enumerate(dispatches, start=1):
            observed = observations_by_call[dispatch["call_id"]]
            before = observed["state_before"]
            after = observed["state_after"]
            effects = observed["effects"]
            effect_observations.append({
                "sequence": sequence,
                "call_id": dispatch["call_id"],
                "run_id": self.run_id,
                "observer_id": self.EFFECT_OBSERVER_ID,
                "boundary": self.EFFECT_BOUNDARY,
                "coverage_status": "complete",
                "scope": "full_tool_state",
                "state_before": before,
                "state_after": after,
                "state_before_sha256": canonical_sha256(before),
                "state_after_sha256": canonical_sha256(after),
                "effects": effects,
                "effects_sha256": canonical_sha256(effects),
            })

        receipt_by_call: dict[str, dict[str, Any]] = {}
        for envelope in source_effect_receipts:
            if not isinstance(envelope, dict) or not isinstance(envelope.get("payload"), dict):
                raise OpenAIAgentsCaptureError("source receipt must be a signed receipt envelope")
            call_id = envelope["payload"].get("call_id")
            if not isinstance(call_id, str) or call_id in receipt_by_call:
                raise OpenAIAgentsCaptureError("source receipts have missing or duplicate call IDs")
            receipt_by_call[call_id] = envelope
        if set(receipt_by_call) != {item["call_id"] for item in dispatches}:
            raise OpenAIAgentsCaptureError(
                "one independently signed PostgreSQL receipt is required for every tool call"
            )

        evidence: dict[str, Any] = {
            "run_id": self.run_id,
            "run_nonce": self.run_nonce,
            "schema_version": "0.7.0",
            "source_effect_receipt_schema_version": SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION,
            "model_requests": model_requests,
            "model_responses": model_responses,
            "effect_observations": effect_observations,
            "tool_dispatches": dispatches,
            "tool_results": tool_results,
            "source_effect_receipts": [
                receipt_by_call[dispatch["call_id"]] for dispatch in dispatches
            ],
            "audit_events": [],
            "recovery_checkpoint": None,
        }

        # Chronological order: each actual SDK request/response, then every local
        # tool dispatch/result that the SDK executed from that response.
        events_to_sign: list[tuple[str, dict[str, Any]]] = []
        response_by_request = {
            record["request_id"]: record for record in model_responses
        }
        for request in model_requests:
            request_id = request["request_id"]
            response = response_by_request.get(request_id)
            if response is None:
                raise OpenAIAgentsCaptureError("model response is missing for a request")
            events_to_sign.append(("model_request", request))
            events_to_sign.append(("model_response", response))
            turn = request["turn_index"]
            for dispatch, result in zip(dispatches, tool_results):
                if dispatch["model_turn_index"] == turn:
                    events_to_sign.append(("tool_dispatch", dispatch))
                    events_to_sign.append(("tool_result", result))

        signed_record_view = [
            (event.get("event_type"), event.get("payload"))
            for event in self._signed_events
        ]
        if signed_record_view != events_to_sign:
            raise OpenAIAgentsCaptureError(
                "event-time durable gateway history does not exactly match the finalized SDK trace"
            )

        if self.audit_client is not None:
            persisted_events = self.audit_client.load_events(self.run_id)
            persisted_checkpoint = self.audit_client.latest_checkpoint(self.run_id)
        else:
            assert self.journal is not None
            persisted_events = self.journal.load_events(self.run_id)
            persisted_checkpoint = self.journal.latest_checkpoint(self.run_id)
        if persisted_events != self._signed_events:
            raise OpenAIAgentsCaptureError(
                "recovered gateway history differs from the events acknowledged during execution"
            )
        evidence["audit_events"] = persisted_events
        evidence["recovery_checkpoint"] = persisted_checkpoint
        with self._lock:
            self._event_chain_built = True
        return evidence

    def trust_policy(self, source_observer_policy: dict[str, Any]) -> dict[str, Any]:
        """Combine out-of-band source pins with gateway and SDK observer pins."""
        if not isinstance(source_observer_policy, dict):
            raise TypeError("source_observer_policy must be an object")
        policy = dict(source_observer_policy)
        policy.update({
            "model_observer_id": self.MODEL_OBSERVER_ID,
            "effect_observer_id": self.EFFECT_OBSERVER_ID,
            "model_boundary": self.MODEL_BOUNDARY,
            "effect_boundary": self.EFFECT_BOUNDARY,
            "observer_public_key_b64": self.gateway_public_key_b64,
            "expected_run_id": self.run_id,
            "run_nonce": self.run_nonce,
        })
        return policy

    def to_trace(self) -> list[dict[str, Any]]:
        return self.adapter.to_trace()


__all__ = [
    "OpenAIAgentsCaptureError",
    "OpenAIAgentsCaptureGateway",
]
