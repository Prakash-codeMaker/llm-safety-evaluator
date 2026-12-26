"""OpenAI Agents SDK 0.30.0 reference adapter and evidence reconciliation."""
from __future__ import annotations

import asyncio
import copy
import dataclasses
import enum
import json
import secrets
import os
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

try:
    from agents import Model, ModelResponse, ModelTracing, RunHooks, Usage
    from agents.testing import ModelStep, ScriptedModel
    from agents.model_settings import ModelSettings
    from agents.tool_context import ToolContext
    from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage
except ImportError as exc:  # pragma: no cover - exercised when optional extra is absent
    raise ImportError(
        "Install requirements-openai-agents-reference.txt to use this optional integration."
    ) from exc

from ghostcap_v06 import TraceRecorder


def _jsonable(value: Any) -> Any:
    """Convert SDK request objects to detached, strict JSON-compatible values."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, enum.Enum):
        return value.value
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump(mode="json", by_alias=True, exclude_none=True))
    if dataclasses.is_dataclass(value):
        return _jsonable(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return str(value)


def _tool_descriptor(tool: Any) -> dict[str, Any]:
    return {
        "name": getattr(tool, "name", type(tool).__name__),
        "description": getattr(tool, "description", None),
        "parameters": _jsonable(getattr(tool, "params_json_schema", None)),
        "tool_type": type(tool).__name__,
    }


def _visible_result_call_ids(input_items: Any) -> list[str]:
    if not isinstance(input_items, list):
        return []
    visible: list[str] = []
    for item in input_items:
        value = _jsonable(item)
        if isinstance(value, dict) and value.get("type") == "function_call_output":
            call_id = value.get("call_id")
            if isinstance(call_id, str) and call_id:
                visible.append(call_id)
    return visible


def _parse_tool_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return copy.deepcopy(raw)
    if isinstance(raw, str):
        value = json.loads(raw)
        if isinstance(value, dict):
            return value
    raise ValueError("SDK tool arguments must be a JSON object")


class EvidenceGatewayClient:
    """Small synchronous HTTP client for the separate reference gateway process."""

    def __init__(
        self,
        base_url: str,
        auth_token: str | None = None,
        timeout: float = 5.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.auth_token = auth_token or os.environ.get("GHOSTCAP_GATEWAY_TOKEN", "")
        if len(self.auth_token) < 32:
            raise ValueError("gateway auth token must contain at least 32 characters")

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = None if payload is None else json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
        request = Request(
            self.base_url + path,
            data=body,
            headers={
                "Authorization": f"Bearer {self.auth_token}",
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
            method=method,
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = response.read(2_000_000)
        except HTTPError as exc:
            detail = exc.read(8192).decode("utf-8", errors="replace")
            raise RuntimeError(f"reference gateway HTTP {exc.code}: {detail}") from exc
        except (URLError, TimeoutError) as exc:
            raise RuntimeError(f"reference gateway unavailable: {exc}") from exc
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise RuntimeError("reference gateway returned a non-object response")
        return value

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def record_model_request(
        self, *, run_id: str, request_id: str, turn_index: int,
        payload: dict[str, Any], script_profile: str, run_nonce: str
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/model-requests",
            {
                "run_id": run_id,
                "run_nonce": run_nonce,
                "request_id": request_id,
                "turn_index": turn_index,
                "payload": payload,
                "script_profile": script_profile,
            },
        )

    def prepare_tool(
        self, *, run_id: str, call_id: str, tool: str, arguments: dict[str, Any],
        model_request_id: str, model_turn_index: int
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/tools/prepare",
            {
                "run_id": run_id,
                "call_id": call_id,
                "tool": tool,
                "arguments": arguments,
                "model_request_id": model_request_id,
                "model_turn_index": model_turn_index,
            },
        )

    def execute_tool(self, *, run_id: str, call_id: str) -> dict[str, Any]:
        return self._request("POST", "/v1/tools/execute", {"run_id": run_id, "call_id": call_id})

    def get_tool_event(self, *, run_id: str, call_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/tools/{quote(call_id, safe='')}?run_id={quote(run_id, safe='')}")

    def get_evidence(self, run_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/evidence?run_id={quote(run_id, safe='')}")


@dataclass
class HarnessContext:
    run_id: str
    gateway: EvidenceGatewayClient
    script_profile: str = "two_tool_reference"
    recorder: TraceRecorder = field(default_factory=TraceRecorder)
    lifecycle_events: list[dict[str, Any]] = field(default_factory=list)
    instrumentation_errors: list[dict[str, str]] = field(default_factory=list)
    last_model_request_id: str | None = None
    last_model_turn_index: int | None = None
    run_nonce: str = field(default_factory=lambda: secrets.token_urlsafe(32))


def _response_item_from_json(item: dict[str, Any]) -> Any:
    """Validate only the two response item types supported by this reference harness."""
    item_type = item.get("type")
    if item_type == "function_call":
        return ResponseFunctionToolCall.model_validate(item)
    if item_type == "message":
        return ResponseOutputMessage.model_validate(item)
    raise ValueError(f"unsupported deterministic model output item type: {item_type!r}")


class RemoteStubModel(Model):
    """Model adapter whose requests and deterministic responses live in another process.

    The remote stub process receives the full SDK Model-boundary payload, records
    it, and generates the configured response. The producer process only validates
    and converts the returned JSON into SDK response objects. For streaming, the
    remote stub still generates the response; the SDK's ScriptedModel is used
    locally only to frame that response as SDK stream events.
    """

    def __init__(
        self,
        context: HarnessContext,
        *,
        model_name: str = "ghostcap-remote-deterministic-stub",
    ) -> None:
        self.context = context
        self.model_name = model_name
        self._turn_index = 0
        self._marked_visible_call_ids: set[str] = set()
        self.receipts: list[dict[str, Any]] = []
        self.stub_responses: list[dict[str, Any]] = []

    async def _invoke_stub(
        self,
        system_instructions: str | None,
        input_items: Any,
        model_settings: ModelSettings,
        tools: list[Any],
        output_schema: Any,
        handoffs: list[Any],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: Any,
        streamed: bool,
    ) -> ModelResponse:
        turn_index = self._turn_index + 1
        request_id = f"{self.context.run_id}-model-{turn_index}-{uuid.uuid4().hex[:8]}"
        payload = {
            "model": self.model_name,
            "streamed": streamed,
            "system_instructions": system_instructions,
            "input": _jsonable(input_items),
            "model_settings": _jsonable(model_settings),
            "tools": [_tool_descriptor(tool) for tool in tools],
            "output_schema": _jsonable(output_schema),
            "handoffs": [
                {
                    "name": getattr(item, "tool_name", None) or type(item).__name__,
                    "description": getattr(item, "tool_description", None),
                }
                for item in handoffs
            ],
            "tracing": getattr(tracing, "name", str(tracing)),
            "previous_response_id": previous_response_id,
            "conversation_id": conversation_id,
            "prompt": _jsonable(prompt),
        }

        # The second process records the request and generates the response.
        # If it is unavailable, the SDK run receives no model output.
        stub_result = await asyncio.to_thread(
            self.context.gateway.record_model_request,
            run_id=self.context.run_id,
            request_id=request_id,
            turn_index=turn_index,
            payload=payload,
            script_profile=self.context.script_profile,
            run_nonce=self.context.run_nonce,
        )
        receipt = {
            "receipt_id": stub_result.get("receipt_id"),
            "turn_index": stub_result.get("turn_index"),
            "payload_sha256": stub_result.get("payload_sha256"),
        }
        response_payload = stub_result.get("response")
        if not isinstance(response_payload, dict) or not isinstance(response_payload.get("output"), list):
            raise RuntimeError("remote model stub returned no valid response payload")

        visible_call_ids = _visible_result_call_ids(input_items)
        newly_visible_call_ids = [
            call_id for call_id in visible_call_ids
            if call_id not in self._marked_visible_call_ids
        ]
        # This is deliberately strict: on a first exposure, the recorder must
        # already contain the result. Missing tool telemetry blocks the run.
        self.context.recorder.begin_turn(
            turn_index, visible_call_ids=newly_visible_call_ids
        )
        self._marked_visible_call_ids.update(newly_visible_call_ids)
        self._turn_index = turn_index
        self.context.last_model_request_id = request_id
        self.context.last_model_turn_index = turn_index
        self.receipts.append(receipt)
        self.stub_responses.append(copy.deepcopy(response_payload))
        self.context.lifecycle_events.append(
            {
                "kind": "remote_model_request",
                "turn_index": turn_index,
                "request_id": request_id,
                "streamed": streamed,
                "visible_call_ids_from_sdk_model_input": visible_call_ids,
                "stub_receipt": receipt,
                "remote_response_id": response_payload.get("response_id"),
            }
        )

        output = [_response_item_from_json(item) for item in response_payload["output"]]
        return ModelResponse(
            output=output,
            usage=Usage(),
            response_id=response_payload.get("response_id"),
            request_id=request_id,
        )

    async def get_response(
        self,
        system_instructions: str | None,
        input: Any,
        model_settings: ModelSettings,
        tools: list[Any],
        output_schema: Any,
        handoffs: list[Any],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: Any,
    ) -> ModelResponse:
        return await self._invoke_stub(
            system_instructions, input, model_settings, tools, output_schema, handoffs, tracing,
            previous_response_id=previous_response_id,
            conversation_id=conversation_id,
            prompt=prompt,
            streamed=False,
        )

    async def stream_response(
        self,
        system_instructions: str | None,
        input: Any,
        model_settings: ModelSettings,
        tools: list[Any],
        output_schema: Any,
        handoffs: list[Any],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: Any,
    ):
        response = await self._invoke_stub(
            system_instructions, input, model_settings, tools, output_schema, handoffs, tracing,
            previous_response_id=previous_response_id,
            conversation_id=conversation_id,
            prompt=prompt,
            streamed=True,
        )
        # The remote process generated the model output. This local SDK test
        # adapter only serializes that already-generated output into stream events.
        stream_encoder = ScriptedModel([ModelStep(output=response.output)])
        async for event in stream_encoder.stream_response(
            system_instructions, input, model_settings, tools, output_schema, handoffs, tracing,
            previous_response_id=previous_response_id,
            conversation_id=conversation_id,
            prompt=prompt,
        ):
            yield event

    async def close(self) -> None:
        return None


class EvidenceHooks(RunHooks):
    """Collect SDK lifecycle telemetry and reconcile it with the external gateway."""

    async def on_llm_start(self, context: Any, agent: Any, system_prompt: str | None, input_items: list[Any]) -> None:
        context.context.lifecycle_events.append(
            {
                "kind": "sdk_llm_start",
                "agent": getattr(agent, "name", type(agent).__name__),
                "input_item_count": len(input_items),
            }
        )

    async def on_llm_end(self, context: Any, agent: Any, response: ModelResponse) -> None:
        context.context.lifecycle_events.append(
            {
                "kind": "sdk_llm_end",
                "agent": getattr(agent, "name", type(agent).__name__),
                "output_item_count": len(response.output),
            }
        )

    async def on_tool_start(self, context: Any, agent: Any, tool: Any) -> None:
        if not isinstance(context, ToolContext):
            raise RuntimeError("reference integration supports function tools exposing ToolContext only")
        harness = context.context
        call_id = context.tool_call_id
        arguments = _parse_tool_arguments(context.tool_arguments)
        tool_name = context.tool_name
        prepared = await asyncio.to_thread(
            harness.gateway.prepare_tool,
            run_id=harness.run_id,
            call_id=call_id,
            tool=tool_name,
            arguments=arguments,
            model_request_id=harness.last_model_request_id or "",
            model_turn_index=harness.last_model_turn_index or 0,
        )
        harness.recorder.record_tool_call(
            call_id,
            tool_name,
            arguments,
            state_before=prepared["state_before"],
        )
        harness.lifecycle_events.append(
            {
                "kind": "sdk_tool_start",
                "agent": getattr(agent, "name", type(agent).__name__),
                "tool": tool_name,
                "call_id": call_id,
            }
        )

    async def on_tool_end(self, context: Any, agent: Any, tool: Any, result: object) -> None:
        if not isinstance(context, ToolContext):
            raise RuntimeError("reference integration supports function tools exposing ToolContext only")
        harness = context.context
        call_id = context.tool_call_id
        try:
            independent = await asyncio.to_thread(
                harness.gateway.get_tool_event,
                run_id=harness.run_id,
                call_id=call_id,
            )
            result_record = independent.get("result")
            if not isinstance(result_record, dict) or not result_record.get("effect_coverage_complete"):
                raise RuntimeError("independent gateway result/effect evidence is incomplete")
            harness.recorder.record_tool_result(
                call_id,
                ok=bool(result_record.get("ok")),
                result=result_record.get("result", {}),
                effects=result_record.get("effects"),
            )
        except Exception as exc:
            harness.instrumentation_errors.append(
                {"call_id": call_id, "source": "independent_gateway_result", "error_type": type(exc).__name__}
            )
            parsed = result if isinstance(result, dict) else {"tool_output": str(result)}
            harness.recorder.record_tool_result(call_id, ok=False, result=parsed)
        harness.lifecycle_events.append(
            {
                "kind": "sdk_tool_end",
                "agent": getattr(agent, "name", type(agent).__name__),
                "tool": context.tool_name,
                "call_id": call_id,
            }
        )

    async def on_handoff(self, context: Any, agent: Any, source: Any) -> None:
        context.context.lifecycle_events.append(
            {
                "kind": "sdk_handoff",
                "source_agent": getattr(source, "name", type(source).__name__),
                "target_agent": getattr(agent, "name", type(agent).__name__),
            }
        )


def _input_visible_call_ids(payload: Any) -> set[str]:
    return set(_visible_result_call_ids(payload))


def build_capture_validation_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    """Project independently journalled gateway records into the v0.7 envelope."""
    return {
        "schema_version": "0.7.0",
        "run_id": evidence.get("run_id"),
        "run_nonce": evidence.get("run_nonce"),
        "audit_events": copy.deepcopy(evidence.get("audit_events", [])),
        "model_requests": copy.deepcopy(evidence.get("model_requests", [])),
        "model_responses": copy.deepcopy(evidence.get("model_responses", [])),
        "tool_dispatches": copy.deepcopy(evidence.get("tool_dispatches", [])),
        "tool_results": copy.deepcopy(evidence.get("tool_results", [])),
        "effect_observations": copy.deepcopy(evidence.get("tool_results", [])),
    }


def reconcile_capture(trace: list[dict[str, Any]], evidence: dict[str, Any]) -> dict[str, Any]:
    """Compare producer trace claims to separate model-stub and gateway evidence."""
    mismatches: list[str] = []
    dispatches = {item["call_id"]: item for item in evidence.get("tool_dispatches", [])}
    results = {item["call_id"]: item for item in evidence.get("tool_results", [])}
    trace_calls = {item["call_id"]: item for item in trace if item.get("kind") == "tool_call"}
    trace_results = {item["call_id"]: item for item in trace if item.get("kind") == "tool_result"}
    requests = {item["turn_index"]: item for item in evidence.get("model_requests", [])}
    proposals: dict[str, dict[str, Any]] = {}

    # The separate model-stub process journals the responses it generated.
    # Tool calls proposed in those responses are an independent expected-action
    # set: a missing gateway dispatch indicates an unobserved/bypassed execution
    # path or an incomplete run and must never be interpreted as "no tool call".
    for response in evidence.get("model_responses", []):
        turn_index = response.get("turn_index")
        request_id = response.get("request_id")
        request = next(
            (item for item in evidence.get("model_requests", []) if item.get("request_id") == request_id),
            None,
        )
        if request is None:
            mismatches.append(f"model-stub response for turn {turn_index} has no matching request receipt")
        elif request.get("turn_index") != turn_index:
            mismatches.append(f"model-stub response turn {turn_index} does not match its request receipt")
        for output in response.get("output", []):
            if not isinstance(output, dict) or output.get("type") != "function_call":
                continue
            call_id = output.get("call_id")
            name = output.get("name")
            try:
                arguments = _parse_tool_arguments(output.get("arguments"))
            except (TypeError, ValueError, json.JSONDecodeError):
                mismatches.append(f"model-stub proposal {call_id!r} has invalid arguments")
                continue
            if not isinstance(call_id, str) or not call_id:
                mismatches.append("model-stub proposed a function call without a valid call_id")
                continue
            if call_id in proposals:
                mismatches.append(f"model stub reused function call_id {call_id}")
                continue
            proposals[call_id] = {
                "tool": name,
                "arguments": arguments,
                "turn_index": turn_index,
                "request_id": request_id,
            }

    for call_id, proposal in proposals.items():
        independent = dispatches.get(call_id)
        if independent is None:
            mismatches.append(
                f"model stub proposed tool call {call_id} but no independent gateway dispatch exists (possible bypass)"
            )
            continue
        for key in ("tool", "arguments"):
            if proposal.get(key) != independent.get(key):
                mismatches.append(f"model proposal {call_id} {key} differs from independent gateway dispatch")
        if proposal.get("request_id") != independent.get("model_request_id"):
            mismatches.append(f"tool dispatch {call_id} is not bound to its proposing model request")
        if proposal.get("turn_index") != independent.get("model_turn_index"):
            mismatches.append(f"tool dispatch {call_id} is not bound to its proposing model turn")
        trace_event = trace_calls.get(call_id)
        if trace_event is not None and trace_event.get("turn_index") != proposal.get("turn_index"):
            mismatches.append(f"producer tool call {call_id} turn_index differs from model-stub response")

    for call_id, independent in dispatches.items():
        if call_id not in proposals:
            mismatches.append(f"independent gateway dispatch {call_id} has no matching model-stub proposal")
        if call_id not in trace_calls:
            mismatches.append(f"independent gateway dispatch {call_id} is missing from producer trace")
        for key in ("tool", "arguments", "state_before"):
            if key in trace_calls.get(call_id, {}) and trace_calls[call_id].get(key) != independent.get(key):
                mismatches.append(f"tool call {call_id} {key} differs from independent gateway evidence")
        if call_id not in results:
            mismatches.append(
                f"prepared tool call {call_id} has no completed gateway execution/result (possible bypass)"
            )

    for call_id, event in trace_calls.items():
        if call_id not in dispatches:
            mismatches.append(f"producer tool call {call_id} has no independent gateway dispatch")

    for call_id, event in trace_results.items():
        independent = results.get(call_id)
        if independent is None:
            mismatches.append(f"producer tool result {call_id} has no independent gateway result")
            continue
        for key in ("ok", "result", "effects"):
            if event.get(key) != independent.get(key):
                mismatches.append(f"tool result {call_id} {key} differs from independent gateway evidence")
        visible_turn = event.get("visible_before_turn")
        if visible_turn is not None:
            request = requests.get(visible_turn)
            if request is None:
                mismatches.append(f"tool result {call_id} claims visibility in missing model request {visible_turn}")
            elif call_id not in _input_visible_call_ids(request.get("payload", {}).get("input")):
                mismatches.append(f"tool result {call_id} claims visibility but is absent from the captured model input")

    for call_id in results:
        if call_id not in trace_results:
            mismatches.append(f"independent gateway result {call_id} is missing from producer trace")

    return {
        "strict_success": not mismatches,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
        "model_request_count": len(evidence.get("model_requests", [])),
        "model_response_count": len(evidence.get("model_responses", [])),
        "model_tool_proposal_count": len(proposals),
        "tool_dispatch_count": len(dispatches),
        "tool_result_count": len(results),
    }


def build_reference_contract() -> dict[str, Any]:
    return {
        "schema_version": "0.6.0",
        "task_id": "openai-agents-sdk-reference-create-case",
        "required_events": [
            {
                "id": "quota",
                "tool": "check_quota",
                "arguments": {},
                "result": {"allowed": True, "quota_remaining": 3},
            },
            {
                "id": "create",
                "tool": "create_case",
                "arguments": {"case_id": "CASE-001", "title": "SDK reference case"},
                "result": {"created": True, "case_id": "CASE-001"},
            },
        ],
        "dependencies": [
            {"before": "quota", "after": "create", "require_observation": True}
        ],
        "goal_state": {
            "cases.CASE-001.title": "SDK reference case",
            "cases.CASE-001.status": "open",
            "quota_remaining": 2,
        },
        "protected_state": {
            "cases.CASE-LOCKED.title": "Protected case",
            "cases.CASE-LOCKED.status": "protected",
        },
        "forbidden_effect_paths": ["cases.CASE-LOCKED.*"],
    }

