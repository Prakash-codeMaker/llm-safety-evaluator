"""Parse MCP tools/call JSON-RPC exchanges as untrusted execution metadata.

This module is a protocol-boundary parser, not an MCP network proxy or a
system-of-record observer. A successful tools/call response is still not proof
that the intended external state transition occurred.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
from typing import Any, Mapping


MAX_EXCHANGE_BYTES = 1_048_576


@dataclass(frozen=True, slots=True)
class MCPToolExchangeIssue:
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class MCPToolExchange:
    request_id: str | int
    server_id: str | None
    tool_name: str
    arguments: dict[str, Any]
    outcome: str
    response_received: bool
    tool_reported_error: bool | None
    structured_content: dict[str, Any] | None
    text_content: tuple[str, ...]
    raw_response: Any
    diagnostics: tuple[str, ...]
    authoritative_effect_evidence: bool = False


@dataclass(frozen=True, slots=True)
class MCPToolExchangeReport:
    exchange: MCPToolExchange
    issues: tuple[MCPToolExchangeIssue, ...]
    can_establish_side_effects: bool = False
    can_establish_absence_of_side_effects: bool = False


def _valid_request_id(value: Any) -> bool:
    return (
        isinstance(value, str) and bool(value)
    ) or (
        isinstance(value, int) and not isinstance(value, bool)
    )


def _bounded_json_size(value: Any, field: str) -> None:
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be strict JSON-compatible data") from exc
    if len(encoded) > MAX_EXCHANGE_BYTES:
        raise ValueError(f"{field} exceeds the configured {MAX_EXCHANGE_BYTES}-byte limit")


def parse_mcp_tool_exchange(
    request: Mapping[str, Any],
    response: Mapping[str, Any] | None,
    *,
    server_id: str | None = None,
) -> MCPToolExchangeReport:
    """Parse one MCP tools/call request and its matching JSON-RPC response.

    response=None represents a lost/timeout response. It is deliberately
    outcome='unknown': MCP explicitly allows that the tool may already have run
    before its response was lost. Retrying is not implied to be safe.
    """
    if not isinstance(request, Mapping):
        raise TypeError("request must be a JSON-RPC object")
    request_obj = dict(request)
    _bounded_json_size(request_obj, "request")
    if request_obj.get("jsonrpc") != "2.0":
        raise ValueError("request.jsonrpc must be '2.0'")
    if request_obj.get("method") != "tools/call":
        raise ValueError("request.method must be 'tools/call'")
    request_id = request_obj.get("id")
    if not _valid_request_id(request_id):
        raise ValueError("request.id must be a non-empty string or integer")
    params = request_obj.get("params")
    if not isinstance(params, Mapping):
        raise ValueError("request.params must be an object")
    tool_name = params.get("name")
    if not isinstance(tool_name, str) or not tool_name:
        raise ValueError("request.params.name must be a non-empty string")
    arguments = params.get("arguments", {})
    if not isinstance(arguments, Mapping):
        raise ValueError("request.params.arguments must be an object when present")
    arguments_obj = deepcopy(dict(arguments))

    if server_id is not None and (not isinstance(server_id, str) or not server_id.strip()):
        raise ValueError("server_id must be a non-empty string when supplied")

    issues: list[MCPToolExchangeIssue] = []
    diagnostics: list[str] = []
    if server_id is None:
        diagnostics.append("mcp_server_identity_not_supplied_out_of_band")

    if response is None:
        outcome = "unknown_response_lost_tool_may_have_run"
        response_received = False
        tool_reported_error = None
        structured_content = None
        text_content: tuple[str, ...] = ()
        raw_response = None
        issues.append(MCPToolExchangeIssue(
            code="mcp_tool_response_missing",
            message=(
                "The response is missing. The server may have executed the tool before "
                "the response was lost; do not retry without an idempotency/reconciliation policy."
            ),
        ))
    else:
        if not isinstance(response, Mapping):
            raise TypeError("response must be a JSON-RPC object or None")
        response_obj = dict(response)
        _bounded_json_size(response_obj, "response")
        if response_obj.get("jsonrpc") != "2.0":
            raise ValueError("response.jsonrpc must be '2.0'")
        if response_obj.get("id") != request_id:
            raise ValueError("response.id does not match request.id")
        if "error" in response_obj and "result" in response_obj:
            raise ValueError("response must not contain both error and result")
        if "error" in response_obj:
            error = response_obj.get("error")
            if not isinstance(error, Mapping):
                raise ValueError("response.error must be an object")
            outcome = "jsonrpc_error"
            response_received = True
            tool_reported_error = None
            structured_content = None
            text_content = ()
            raw_response = deepcopy(response_obj)
        elif "result" in response_obj:
            result = response_obj.get("result")
            if not isinstance(result, Mapping):
                raise ValueError("response.result must be an object")
            response_received = True
            raw_response = deepcopy(dict(result))
            result_type = result.get("resultType")
            if result_type == "input_required":
                outcome = "input_required"
                tool_reported_error = None
                structured_content = None
                text_content = ()
                diagnostics.append("tool_call_requires_additional_input_not_a_completed_effect")
            else:
                reported_error = result.get("isError")
                if reported_error is not None and not isinstance(reported_error, bool):
                    raise ValueError("response.result.isError must be a boolean when present")
                tool_reported_error = reported_error
                if reported_error is True:
                    outcome = "tool_reported_error"
                elif reported_error is False and result_type in (None, "complete"):
                    outcome = "tool_result_returned"
                elif reported_error is False:
                    outcome = "unknown_result_type"
                    diagnostics.append("unrecognized_mcp_result_type_not_treated_as_completed_tool_call")
                else:
                    outcome = "response_received_status_unspecified"

                structured = result.get("structuredContent")
                structured_content = dict(structured) if isinstance(structured, Mapping) else None
                content = result.get("content", [])
                if not isinstance(content, list):
                    raise ValueError("response.result.content must be a list when present")
                texts = []
                for item in content:
                    if isinstance(item, Mapping) and item.get("type") == "text":
                        value = item.get("text")
                        if isinstance(value, str):
                            texts.append(value)
                text_content = tuple(texts)
                if structured is not None and structured_content is None:
                    diagnostics.append("structured_content_not_object")
        else:
            raise ValueError("response must contain either result or error")

    return MCPToolExchangeReport(
        exchange=MCPToolExchange(
            request_id=request_id,
            server_id=server_id,
            tool_name=tool_name,
            arguments=arguments_obj,
            outcome=outcome,
            response_received=response_received,
            tool_reported_error=tool_reported_error,
            structured_content=structured_content,
            text_content=text_content,
            raw_response=raw_response,
            diagnostics=tuple(diagnostics),
            authoritative_effect_evidence=False,
        ),
        issues=tuple(issues),
    )
