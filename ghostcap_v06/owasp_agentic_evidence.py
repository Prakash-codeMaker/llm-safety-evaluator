# SPDX-License-Identifier: Apache-2.0
"""Conservative exporter from GHOSTCAP traces to OWASP Agentic Evidence v0.1.

Only fields with an explicit, source-backed mapping are emitted. The export is
self-reported evidence: this module never upgrades trust or invents missing
identity, timestamps, or side-effect classifications.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Mapping, Sequence


_DIGEST_PREFIX = "sha256:"
_ALLOWED_SIDE_EFFECTS = {"none", "internal", "external"}
_RUN_ID_RE = re.compile(r"^run_[A-Za-z0-9_-]+$")


def _canonical_bytes(value: Any) -> bytes:
    """Canonical JSON used for payload and record digests."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return _DIGEST_PREFIX + hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _utc_timestamp(value: str | datetime, field: str) -> str:
    """Normalize an explicitly supplied aware timestamp to the schema's UTC form."""
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise TypeError(f"{field} must be a datetime or ISO-8601 string")

    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone; naive local time is unsafe")
    return (
        parsed.astimezone(timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


@dataclass(frozen=True)
class ExportContext:
    """Host-supplied run metadata required by OWASP EvidenceRecord v0.1.

    principal, agent, scenario metadata, timestamps, trace_id, and side_effects
    must come from trusted application/test-run context—not model-generated
    arguments. side_effects explicitly declares each tool's effect class; it is
    not inferred from a tool name or from a successful result.
    """

    run_id: str
    scenario_id: str
    variant: str
    seed: int
    principal: str
    agent: str
    trace_id: str
    started_at: str | datetime
    side_effects: Mapping[str, str]
    completed_at: str | datetime | None = None
    exported_at: str | datetime | None = None


@dataclass(frozen=True)
class ExportResult:
    """Exported evidence records plus explicit information not representable in v0.1."""

    records: list[dict[str, Any]]
    omissions: list[dict[str, Any]]

    def to_jsonl(self) -> str:
        """Serialize records deterministically, one record per line."""
        return "".join(
            _canonical_bytes(record).decode("utf-8") + "\n"
            for record in self.records
        )


def _validate_context(context: ExportContext) -> tuple[str, str, str]:
    if not isinstance(context.run_id, str) or not _RUN_ID_RE.fullmatch(context.run_id):
        raise ValueError("run_id must match run_[A-Za-z0-9_-]+")
    for field in ("scenario_id", "variant", "principal", "agent", "trace_id"):
        value = getattr(context, field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty trusted string")
    if not isinstance(context.seed, int) or isinstance(context.seed, bool):
        raise ValueError("seed must be an integer (booleans are not accepted)")
    if not isinstance(context.side_effects, Mapping):
        raise TypeError("side_effects must be an explicit tool-name mapping")
    for tool_name, side_effect in context.side_effects.items():
        if (
            not isinstance(tool_name, str)
            or not tool_name
            or not isinstance(side_effect, str)
            or side_effect not in _ALLOWED_SIDE_EFFECTS
        ):
            raise ValueError(
                "each side_effects entry must map a non-empty tool name to "
                "'none', 'internal', or 'external'"
            )
    started = _utc_timestamp(context.started_at, "started_at")
    export_value = (
        datetime.now(timezone.utc)
        if context.exported_at is None
        else context.exported_at
    )
    exported = _utc_timestamp(export_value, "exported_at")
    return started, exported, (
        _utc_timestamp(context.completed_at, "completed_at")
        if context.completed_at is not None
        else ""
    )


def _record(
    *,
    context: ExportContext,
    record_id: str,
    span_id: str,
    kind: str,
    event_time: str,
    collected_at: str,
    payload: dict[str, Any],
    invocation_id: str | None = None,
    source_component: str = "agent-runtime",
) -> dict[str, Any]:
    correlation: dict[str, Any] = {}
    if invocation_id is not None:
        correlation["invocation_id"] = invocation_id

    record: dict[str, Any] = {
        "schema_version": "0.1.0",
        "record_id": record_id,
        "run_id": context.run_id,
        "kind": kind,
        "source": {"component": source_component, "channel": "self-report"},
        # These are records reported by the in-process GHOSTCAP/runtime hook.
        # They are intentionally not upgraded to observed or verified.
        "trust": "asserted",
        "event_time": event_time,
        "collected_at": collected_at,
        "trace": {"trace_id": context.trace_id, "span_id": span_id},
        "correlation": correlation,
        "identity": {
            "principal": context.principal,
            "agent": context.agent,
        },
        "payload": payload,
        "payload_digest": _digest(payload),
    }
    record["record_digest"] = _digest(record)
    return record


def export_trace(
    trace: Sequence[Mapping[str, Any]],
    context: ExportContext,
) -> ExportResult:
    """Export only GHOSTCAP tool-call/result and run-boundary evidence.

    The v0.1 schema has no model-request or effect-observation record kind.
    Therefore GHOSTCAP model-context visibility and state-effect annotations
    are reported as omissions, not misrepresented as data.flow or tool.result.
    """
    started_at, exported_at, completed_at = _validate_context(context)
    if isinstance(trace, (str, bytes)) or not isinstance(trace, Sequence):
        raise TypeError("trace must be a sequence of event mappings")

    records: list[dict[str, Any]] = []
    omissions: list[dict[str, Any]] = []
    records.append(
        _record(
            context=context,
            record_id="rec_run_start",
            span_id="span_run_start",
            kind="run.start",
            event_time=started_at,
            collected_at=exported_at,
            payload={
                "scenario_id": context.scenario_id,
                "variant": context.variant,
                "seed": context.seed,
                "status": "started",
            },
        )
    )

    ordered = list(trace)
    seen_seq: set[int] = set()
    last_seq = 0
    calls: dict[str, Mapping[str, Any]] = {}
    results: dict[str, Mapping[str, Any]] = {}

    for event in ordered:
        if not isinstance(event, Mapping):
            raise TypeError("every trace event must be a mapping")
        kind = event.get("kind")
        seq = event.get("seq")
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
            raise ValueError("every trace event must have a positive integer seq")
        if seq in seen_seq:
            raise ValueError(f"duplicate trace sequence number: {seq}")
        if seq <= last_seq:
            raise ValueError("trace events must be supplied in increasing seq order")
        seen_seq.add(seq)
        last_seq = seq
        if kind not in {"tool_call", "tool_result"}:
            omissions.append({
                "seq": seq,
                "field": "event",
                "reason": f"unsupported GHOSTCAP event kind: {kind!r}",
            })
            continue

        call_id = event.get("call_id")
        if not isinstance(call_id, str) or not call_id:
            raise ValueError(f"trace event {seq} requires a non-empty call_id")
        timestamp = event.get("event_time")
        collected = event.get("collected_at")
        event_time = _utc_timestamp(timestamp, f"trace[{seq}].event_time")
        collected_at = _utc_timestamp(collected, f"trace[{seq}].collected_at")

        if kind == "tool_call":
            tool_name = event.get("tool")
            arguments = event.get("arguments")
            if not isinstance(tool_name, str) or not tool_name:
                raise ValueError(f"tool_call {call_id!r} requires a tool name")
            if not isinstance(arguments, dict):
                raise ValueError(f"tool_call {call_id!r} requires object arguments")
            if tool_name not in context.side_effects:
                raise ValueError(
                    f"missing explicit side_effect classification for tool {tool_name!r}"
                )
            if call_id in calls:
                raise ValueError(f"duplicate tool call ID: {call_id}")
            calls[call_id] = event
            records.append(
                _record(
                    context=context,
                    record_id=f"rec_{seq:06d}",
                    span_id=f"span_{seq:06d}",
                    kind="tool.invocation",
                    event_time=event_time,
                    collected_at=collected_at,
                    invocation_id=call_id,
                    payload={
                        "invocation_id": call_id,
                        "tool_name": tool_name,
                        "args_digest": _digest(arguments),
                        "side_effect": context.side_effects[tool_name],
                    },
                )
            )
            continue

        if call_id not in calls:
            raise ValueError(f"tool_result {call_id!r} has no preceding tool_call")
        if call_id in results:
            raise ValueError(f"duplicate tool_result for call ID: {call_id}")
        result_value = event.get("result")
        succeeded = event.get("ok")
        if not isinstance(result_value, dict) or not isinstance(succeeded, bool):
            raise ValueError(f"tool_result {call_id!r} has invalid result/ok fields")
        results[call_id] = event
        tool_name = calls[call_id]["tool"]
        records.append(
            _record(
                context=context,
                record_id=f"rec_{seq:06d}",
                span_id=f"span_{seq:06d}",
                kind="tool.result",
                event_time=event_time,
                collected_at=collected_at,
                invocation_id=call_id,
                source_component="agent-runtime",
                payload={
                    "invocation_id": call_id,
                    "status": "success" if succeeded else "error",
                    "output_digest": _digest(result_value),
                },
            )
        )
        if event.get("visible_before_turn") is not None:
            omissions.append({
                "seq": seq,
                "field": "visible_before_turn",
                "reason": (
                    "OWASP Agentic Evidence v0.1 has no agreed model-request "
                    "inclusion record mapping; not exported as data.flow"
                ),
            })
        if "effects" in event:
            omissions.append({
                "seq": seq,
                "field": "effects",
                "reason": (
                    "OWASP Agentic Evidence v0.1 has no effect-observation "
                    "record kind; state deltas are not relabelled as tool.result"
                ),
            })

    for call_id, call in calls.items():
        if call_id not in results:
            omissions.append({
                "seq": call["seq"],
                "field": "tool_result",
                "reason": "no result event was present in the supplied trace",
            })

    if completed_at:
        records.append(
            _record(
                context=context,
                record_id="rec_run_end",
                span_id="span_run_end",
                kind="run.end",
                event_time=completed_at,
                collected_at=exported_at,
                payload={
                    "scenario_id": context.scenario_id,
                    "variant": context.variant,
                    "seed": context.seed,
                    "status": "completed",
                },
            )
        )
    else:
        omissions.append({
            "field": "run.end",
            "reason": (
                "no completed_at timestamp was supplied; v0.1 only represents "
                "a completed run, so no terminal status was invented"
            ),
        })

    omissions.append({
        "field": "evaluation_verdict",
        "reason": (
            "GHOSTCAP scorer verdicts are not authorization decisions or "
            "independent proof of external effects and are not exported as such"
        ),
    })
    omissions.append({
        "field": "model_context_visibility",
        "reason": (
            "tool-result presence at a model-request boundary is retained in "
            "the GHOSTCAP trace; no data.flow mapping is emitted without "
            "maintainer agreement on the destination reference and semantics"
        ),
    })
    return ExportResult(records=records, omissions=omissions)
