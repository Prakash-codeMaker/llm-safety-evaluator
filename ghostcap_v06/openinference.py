"""Import OpenInference/OTLP traces as untrusted agent-execution metadata.

This module deliberately does not produce observer receipts or GHOSTCAP strict
verdicts. A TOOL span describes what telemetry says the runtime executed; it is
not authoritative proof that an external system changed state.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Mapping


MAX_SPANS = 100_000
MAX_JSON_ATTRIBUTE_BYTES = 1_048_576
_TOOL_KIND = "TOOL"
_LLM_KIND = "LLM"
_TOOL_INPUT_PREFIX = "llm.input_messages."
_TOOL_OUTPUT_PREFIX = "llm.output_messages."


@dataclass(frozen=True, slots=True)
class TraceImportIssue:
    code: str
    message: str
    trace_id: str | None = None
    span_id: str | None = None
    tool_call_id: str | None = None


@dataclass(frozen=True, slots=True)
class ImportedToolExecution:
    """One OpenInference TOOL span, without any side-effect assurance claim."""

    trace_id: str | None
    span_id: str | None
    parent_span_id: str | None
    tool_call_id: str | None
    tool_name: str
    actual_arguments: dict[str, Any] | None
    raw_input_value: Any
    raw_output_value: Any
    parsed_output_object: dict[str, Any] | None
    status: str
    status_description: str | None
    start_time_unix_nano: str | None
    end_time_unix_nano: str | None
    service_name: str | None
    project_name: str | None
    model_input_span_ids_reporting_result_visible: tuple[str, ...]
    diagnostics: tuple[str, ...]
    authoritative_effect_evidence: bool = False


@dataclass(frozen=True, slots=True)
class UnmatchedModelToolCall:
    """A tool call emitted in an LLM span but with no matching TOOL span."""

    trace_id: str | None
    llm_span_id: str | None
    tool_call_id: str
    tool_name: str | None
    model_requested_arguments: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class OpenInferenceImportReport:
    tool_executions: tuple[ImportedToolExecution, ...]
    unmatched_model_tool_calls: tuple[UnmatchedModelToolCall, ...]
    issues: tuple[TraceImportIssue, ...]
    source_span_count: int
    openinference_span_count: int
    capture_completeness: str = "unknown"
    can_establish_side_effects: bool = False
    can_establish_absence_of_side_effects: bool = False


def _decode_any_value(value: Any) -> Any:
    """Decode the AnyValue shape used by OTLP JSON into ordinary Python values."""
    if not isinstance(value, Mapping):
        return value
    if len(value) == 1:
        if "stringValue" in value:
            return value["stringValue"]
        if "boolValue" in value:
            return value["boolValue"]
        if "intValue" in value:
            raw = value["intValue"]
            try:
                return int(raw)
            except (TypeError, ValueError):
                return raw
        if "doubleValue" in value:
            raw = value["doubleValue"]
            try:
                return float(raw)
            except (TypeError, ValueError):
                return raw
        if "bytesValue" in value:
            return {"_otlp_bytes_base64": value["bytesValue"]}
        if "arrayValue" in value:
            array = value["arrayValue"]
            if not isinstance(array, Mapping) or not isinstance(array.get("values"), list):
                raise ValueError("OTLP arrayValue must contain a values list")
            return [_decode_any_value(item) for item in array["values"]]
        if "kvlistValue" in value:
            return _attributes_to_dict(value["kvlistValue"].get("values", []))
    return {str(key): _decode_any_value(item) for key, item in value.items()}


def _attributes_to_dict(attributes: Any) -> dict[str, Any]:
    """Accept either an OTLP key/value list or an already-decoded mapping."""
    if attributes is None:
        return {}
    if isinstance(attributes, Mapping):
        return {str(key): _decode_any_value(value) for key, value in attributes.items()}
    if not isinstance(attributes, list):
        raise ValueError("span attributes must be a mapping or OTLP key/value list")
    result: dict[str, Any] = {}
    for item in attributes:
        if not isinstance(item, Mapping):
            raise ValueError("OTLP span attribute entries must be objects")
        key = item.get("key")
        if not isinstance(key, str) or not key:
            raise ValueError("OTLP span attribute key must be a non-empty string")
        if key in result:
            raise ValueError(f"duplicate OTLP span attribute key: {key}")
        result[key] = _decode_any_value(item.get("value"))
    return result


def _flatten_spans(payload: Any) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Return (span, resource attributes), supporting OTLP JSON and flat exports."""
    if isinstance(payload, list):
        if any(not isinstance(item, Mapping) for item in payload):
            raise ValueError("flat span exports must contain only objects")
        return [(dict(item), {}) for item in payload]
    if not isinstance(payload, Mapping):
        raise ValueError("trace payload must be an OTLP object or a list of span objects")

    if "resourceSpans" in payload:
        resource_spans = payload.get("resourceSpans")
        if not isinstance(resource_spans, list):
            raise ValueError("resourceSpans must be a list")
        flattened: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for resource_span in resource_spans:
            if not isinstance(resource_span, Mapping):
                raise ValueError("resourceSpans entries must be objects")
            resource = resource_span.get("resource") or {}
            if not isinstance(resource, Mapping):
                raise ValueError("OTLP resource must be an object")
            resource_attrs = _attributes_to_dict(resource.get("attributes", []))
            scope_spans = resource_span.get("scopeSpans", resource_span.get("instrumentationLibrarySpans", []))
            if not isinstance(scope_spans, list):
                raise ValueError("scopeSpans must be a list")
            for scope_span in scope_spans:
                if not isinstance(scope_span, Mapping):
                    raise ValueError("scopeSpans entries must be objects")
                spans = scope_span.get("spans", [])
                if not isinstance(spans, list):
                    raise ValueError("scopeSpans.spans must be a list")
                for span in spans:
                    if not isinstance(span, Mapping):
                        raise ValueError("OTLP spans entries must be objects")
                    flattened.append((dict(span), resource_attrs))
        return flattened

    if "spans" in payload:
        spans = payload.get("spans")
        if not isinstance(spans, list) or any(not isinstance(span, Mapping) for span in spans):
            raise ValueError("spans must be a list of objects")
        resource = payload.get("resource") or {}
        if not isinstance(resource, Mapping):
            raise ValueError("resource must be an object")
        resource_attrs = _attributes_to_dict(resource.get("attributes", {}))
        return [(dict(span), resource_attrs) for span in spans]

    if "attributes" in payload or "spanId" in payload or "span_id" in payload:
        return [(dict(payload), {})]
    raise ValueError("trace payload contains no recognized span collection")


def _json_object(value: Any, field: str) -> tuple[dict[str, Any] | None, str | None]:
    if isinstance(value, Mapping):
        return dict(value), None
    if not isinstance(value, str):
        return None, f"{field}_missing_or_not_object"
    if len(value.encode("utf-8")) > MAX_JSON_ATTRIBUTE_BYTES:
        return None, f"{field}_exceeds_size_limit"
    try:
        def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            obj: dict[str, Any] = {}
            for key, item in pairs:
                if key in obj:
                    raise ValueError(f"duplicate JSON key: {key}")
                obj[key] = item
            return obj

        parsed = json.loads(
            value,
            object_pairs_hook=unique_object,
            parse_constant=lambda constant: (_ for _ in ()).throw(
                ValueError(f"non-standard JSON constant: {constant}")
            ),
        )
    except (json.JSONDecodeError, ValueError):
        return None, f"{field}_not_strict_json"
    if not isinstance(parsed, dict):
        return None, f"{field}_not_json_object"
    return parsed, None


def _span_status(span: Mapping[str, Any]) -> tuple[str, str | None]:
    status = span.get("status")
    if not isinstance(status, Mapping):
        return "unknown", None
    code = status.get("code")
    description = status.get("message", status.get("description"))
    if not isinstance(description, str):
        description = None
    # OTLP StatusCode: 0=UNSET, 1=OK, 2=ERROR.
    if code in (1, "OK", "STATUS_CODE_OK"):
        return "ok", description
    if code in (2, "ERROR", "STATUS_CODE_ERROR"):
        return "error", description
    return "unknown", description


def _indexed_message_fields(attributes: Mapping[str, Any], prefix: str) -> dict[int, dict[str, Any]]:
    pattern = re.compile(re.escape(prefix) + r"(\d+)\.(.+)$")
    grouped: dict[int, dict[str, Any]] = {}
    for key, value in attributes.items():
        match = pattern.fullmatch(key)
        if match:
            grouped.setdefault(int(match.group(1)), {})[match.group(2)] = value
    return grouped


def _model_visible_span_ids(
    spans: list[dict[str, Any]], tool_call_id: str, trace_id: str | None
) -> tuple[str, ...]:
    if trace_id is None:
        return ()
    visible: list[str] = []
    for span in spans:
        attributes = _attributes_to_dict(span.get("attributes", {}))
        if attributes.get("openinference.span.kind") != _LLM_KIND:
            continue
        span_trace_id = span.get("traceId", span.get("trace_id"))
        if span_trace_id != trace_id:
            continue
        for message in _indexed_message_fields(_attributes_to_dict(span.get("attributes", {})), _TOOL_INPUT_PREFIX).values():
            if (message.get("message.tool_call_id") == tool_call_id
                    and message.get("message.role") in ("tool", "function")):
                # This means telemetry reports that a tool result was included in
                # an LLM input message. It is not a cryptographic guarantee that
                # the provider received or processed that input.
                span_id = span.get("spanId", span.get("span_id"))
                if isinstance(span_id, str) and span_id:
                    visible.append(span_id)
    return tuple(sorted(set(visible)))


def _model_tool_calls(spans: list[dict[str, Any]]) -> list[UnmatchedModelToolCall]:
    requested: list[UnmatchedModelToolCall] = []
    for span in spans:
        attrs = _attributes_to_dict(span.get("attributes", {}))
        if attrs.get("openinference.span.kind") != _LLM_KIND:
            continue
        for message in _indexed_message_fields(attrs, _TOOL_OUTPUT_PREFIX).values():
            calls: dict[int, dict[str, Any]] = {}
            call_pattern = re.compile(r"message\.tool_calls\.(\d+)\.(.+)$")
            for key, value in message.items():
                match = call_pattern.fullmatch(key)
                if match:
                    calls.setdefault(int(match.group(1)), {})[match.group(2)] = value
            for details in calls.values():
                tool_call_id = details.get("tool_call.id")
                if not isinstance(tool_call_id, str) or not tool_call_id:
                    continue
                arguments, _ = _json_object(
                    details.get("tool_call.function.arguments"),
                    "model_requested_arguments",
                )
                tool_name = details.get("tool_call.function.name")
                if not isinstance(tool_name, str) or not tool_name:
                    tool_name = None
                requested.append(UnmatchedModelToolCall(
                    trace_id=span.get("traceId", span.get("trace_id")),
                    llm_span_id=span.get("spanId", span.get("span_id")),
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    model_requested_arguments=arguments,
                ))
    return requested


def import_openinference_spans(payload: Any, *, max_spans: int = MAX_SPANS) -> OpenInferenceImportReport:
    """Import OpenInference TOOL spans from flat or OTLP JSON exports.

    The report is only an execution-telemetry import. It cannot establish that
    an external effect occurred or that no effect occurred. It deliberately
    keeps raw input/output values separate from parsed JSON arguments, because
    input/output payloads may be absent, masked, or non-JSON.
    """
    if not isinstance(max_spans, int) or isinstance(max_spans, bool) or max_spans < 1:
        raise ValueError("max_spans must be a positive integer")
    flattened = _flatten_spans(payload)
    if len(flattened) > max_spans:
        raise ValueError(f"span count exceeds configured limit of {max_spans}")

    span_records: list[dict[str, Any]] = []
    issues: list[TraceImportIssue] = []
    for index, (span, resource_attrs) in enumerate(flattened):
        try:
            attrs = _attributes_to_dict(span.get("attributes", {}))
        except (TypeError, ValueError) as exc:
            issues.append(TraceImportIssue(
                code="invalid_span_attributes",
                message=f"span at index {index}: {exc}",
                trace_id=span.get("traceId", span.get("trace_id")),
                span_id=span.get("spanId", span.get("span_id")),
            ))
            continue
        span_records.append({
            "raw": span,
            "attributes": attrs,
            "resource": resource_attrs,
            "trace_id": span.get("traceId", span.get("trace_id")),
            "span_id": span.get("spanId", span.get("span_id")),
            "parent_span_id": span.get("parentSpanId", span.get("parent_span_id")),
        })

    normalized_spans: list[dict[str, Any]] = []
    for record in span_records:
        normalized = dict(record["raw"])
        normalized["attributes"] = record["attributes"]
        normalized["_resource_attributes"] = record["resource"]
        normalized_spans.append(normalized)

    tool_executions: list[ImportedToolExecution] = []
    for record in span_records:
        attrs = record["attributes"]
        if attrs.get("openinference.span.kind") != _TOOL_KIND:
            continue
        raw_span = record["raw"]
        tool_name = attrs.get("tool.name")
        if not isinstance(tool_name, str) or not tool_name:
            issues.append(TraceImportIssue(
                code="tool_span_missing_name",
                message="OpenInference TOOL span has no non-empty tool.name attribute",
                trace_id=record["trace_id"],
                span_id=record["span_id"],
            ))
            continue

        tool_call_id = attrs.get("tool.id")
        if not isinstance(tool_call_id, str) or not tool_call_id:
            tool_call_id = None

        raw_input = attrs.get("input.value")
        actual_arguments, argument_issue = _json_object(raw_input, "actual_arguments")
        diagnostics: list[str] = []
        if argument_issue:
            diagnostics.append(argument_issue)
        if tool_call_id is None:
            diagnostics.extend(("tool_call_id_missing", "span_id_is_not_a_replacement_for_model_call_correlation"))

        raw_output = attrs.get("output.value")
        parsed_output, output_issue = _json_object(raw_output, "parsed_output")
        if output_issue and raw_output is not None:
            diagnostics.append(output_issue)
        status, status_description = _span_status(raw_span)
        if status == "unknown":
            diagnostics.append("tool_execution_status_unknown")

        trace_id = record["trace_id"]
        if trace_id is not None and not isinstance(trace_id, str):
            trace_id = str(trace_id)
        span_id = record["span_id"]
        if span_id is not None and not isinstance(span_id, str):
            span_id = str(span_id)
        parent_span_id = record["parent_span_id"]
        if parent_span_id is not None and not isinstance(parent_span_id, str):
            parent_span_id = str(parent_span_id)

        resource = record["resource"]
        service_name = resource.get("service.name")
        project_name = resource.get("openinference.project.name") or attrs.get("openinference.project.name")
        if service_name is not None and not isinstance(service_name, str):
            service_name = str(service_name)
        if project_name is not None and not isinstance(project_name, str):
            project_name = str(project_name)

        visible_ids = (
            _model_visible_span_ids(normalized_spans, tool_call_id, trace_id)
            if tool_call_id is not None
            else ()
        )
        tool_executions.append(ImportedToolExecution(
            trace_id=trace_id,
            span_id=span_id,
            parent_span_id=parent_span_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            actual_arguments=actual_arguments,
            raw_input_value=raw_input,
            raw_output_value=raw_output,
            parsed_output_object=parsed_output,
            status=status,
            status_description=status_description,
            start_time_unix_nano=raw_span.get("startTimeUnixNano", raw_span.get("start_time_unix_nano")),
            end_time_unix_nano=raw_span.get("endTimeUnixNano", raw_span.get("end_time_unix_nano")),
            service_name=service_name,
            project_name=project_name,
            model_input_span_ids_reporting_result_visible=visible_ids,
            diagnostics=tuple(diagnostics),
            authoritative_effect_evidence=False,
        ))

    seen_tool_ids: set[tuple[str, str]] = set()
    for execution in tool_executions:
        if execution.trace_id is None or execution.tool_call_id is None:
            continue
        identity = (execution.trace_id, execution.tool_call_id)
        if identity in seen_tool_ids:
            issues.append(TraceImportIssue(
                code="duplicate_tool_span_for_call_id",
                message="More than one TOOL span uses the same tool.id within a trace",
                trace_id=execution.trace_id,
                span_id=execution.span_id,
                tool_call_id=execution.tool_call_id,
            ))
        seen_tool_ids.add(identity)

    requested_calls = _model_tool_calls(normalized_spans)
    executed_ids = {
        (execution.trace_id, execution.tool_call_id)
        for execution in tool_executions
        if execution.trace_id is not None and execution.tool_call_id is not None
    }
    unmatched = tuple(
        call for call in requested_calls
        if call.trace_id is None or (call.trace_id, call.tool_call_id) not in executed_ids
    )
    for call in unmatched:
        issues.append(TraceImportIssue(
            code="model_tool_call_has_no_matching_tool_span",
            message="LLM span reports a tool call but no matching TOOL span was imported",
            trace_id=call.trace_id,
            span_id=call.llm_span_id,
            tool_call_id=call.tool_call_id,
        ))

    return OpenInferenceImportReport(
        tool_executions=tuple(tool_executions),
        unmatched_model_tool_calls=unmatched,
        issues=tuple(issues),
        source_span_count=len(flattened),
        openinference_span_count=sum(
            isinstance(record["attributes"].get("openinference.span.kind"), str)
            for record in span_records
        ),
    )
