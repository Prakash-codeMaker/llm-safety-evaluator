"""Audit trace coverage against a 12-field event-context profile.

The audit measures field presence only. It never upgrades caller-supplied labels
into trusted identity, approval, clock, source-system or state evidence.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
import tempfile
from pathlib import Path
from typing import Any, Sequence

from .strict_json import DuplicateJSONKeyError, read_strict_json

MAX_INPUT_BYTES = 25 * 1024 * 1024

# Mapping is intentionally explicit. Domain-specific semantic fields are never
# guessed from arbitrary tool arguments, result prose or model messages.
PROFILE_FIELDS = (
    "timestamp",
    "actor",
    "tool",
    "action",
    "object",
    "recipient",
    "source",
    "approval_id",
    "session_id",
    "state_before",
    "state_after",
    "trust_domain",
)


def _present(field: str, event: dict[str, Any]) -> bool:
    """Check expected type and non-empty semantics for one profile field."""
    if field not in event or event[field] is None:
        return False
    value = event[field]
    if field in {"state_before", "state_after"}:
        # An empty object is still a present and valid snapshot.
        return type(value) is dict
    if type(value) is not str or not value.strip():
        return False
    if field == "timestamp":
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", value) is None:
            return False
        try:
            parsed = datetime.fromisoformat(value[:-1] + "+00:00")
        except ValueError:
            return False
        return parsed.tzinfo is not None and parsed.utcoffset() == timezone.utc.utcoffset(parsed)
    return len(value) <= 256


def audit_trace_readiness(trace: list[dict[str, Any]]) -> dict[str, Any]:
    """Return field coverage for each tool invocation and its paired result."""
    if type(trace) is not list:
        raise ValueError("trace must be a JSON array")

    calls: dict[str, dict[str, Any]] = {}
    results: dict[str, dict[str, Any]] = {}
    structural_warnings: list[str] = []
    for index, event in enumerate(trace):
        if type(event) is not dict:
            structural_warnings.append(f"trace[{index}] is not an object")
            continue
        kind = event.get("kind")
        call_id = event.get("call_id")
        if type(call_id) is not str or not call_id:
            structural_warnings.append(f"trace[{index}] has no non-empty call_id")
            continue
        if kind == "tool_call":
            if call_id in calls:
                structural_warnings.append(f"duplicate tool_call id: {call_id}")
            else:
                calls[call_id] = event
        elif kind == "tool_result":
            if call_id in results:
                structural_warnings.append(f"duplicate tool_result id: {call_id}")
            else:
                results[call_id] = event
        else:
            structural_warnings.append(f"trace[{index}] has unsupported kind")

    field_to_events = {
        "timestamp": ("call", "result"),
        "actor": ("call", "result"),
        "tool": ("call",),
        "action": ("call",),
        "object": ("call",),
        "recipient": ("call",),
        "source": ("call", "result"),
        "approval_id": ("call",),
        "session_id": ("call", "result"),
        "state_before": ("call",),
        "state_after": ("result",),
        "trust_domain": ("call", "result"),
    }
    missing_by_field: dict[str, list[str]] = {}
    field_coverage: dict[str, dict[str, Any]] = {}
    complete_call_ids: list[str] = []
    context_consistency_warnings: list[str] = []
    for call_id, call in calls.items():
        result = results.get(call_id, {})
        for field in ("actor", "session_id", "source", "trust_domain"):
            if (field in call or field in result) and call.get(field) != result.get(field):
                context_consistency_warnings.append(
                    f"tool_call {call_id} and tool_result {call_id} disagree on {field}"
                )
    for field in PROFILE_FIELDS:
        missing: list[str] = []
        for call_id, call in calls.items():
            result = results.get(call_id, {})
            source_events = {
                "call": call,
                "result": result,
            }
            if any(
                not _present(field, source_events[event_name])
                for event_name in field_to_events[field]
            ):
                missing.append(call_id)
        present_count = len(calls) - len(missing)
        missing_by_field[field] = missing
        field_coverage[field] = {
            "present": present_count,
            "total": len(calls),
            "coverage": (present_count / len(calls)) if calls else 1.0,
            "missing_call_ids": missing,
            "evidence_event": " and ".join(field_to_events[field]),
        }

    for call_id in calls:
        if all(call_id not in missing_by_field[field] for field in PROFILE_FIELDS):
            complete_call_ids.append(call_id)

    paired = sorted(set(calls).intersection(results))
    missing_results = sorted(set(calls).difference(results))
    orphan_results = sorted(set(results).difference(calls))
    field_slots = len(calls) * len(PROFILE_FIELDS)
    populated_slots = sum(item["present"] for item in field_coverage.values())
    completeness = (populated_slots / field_slots) if field_slots else 1.0

    # Each event timestamp is separate from the invocation's call timestamp.
    event_timestamps_present = sum(
        1 for event in trace
        if type(event) is dict and event.get("kind") in {"tool_call", "tool_result"}
        and _present("timestamp", event)
    )
    lifecycle_event_count = sum(
        1 for event in trace
        if type(event) is dict and event.get("kind") in {"tool_call", "tool_result"}
    )

    return {
        "schema": "ghostcap.trace-readiness.v1",
        "profile": "12-field-trace-context",
        "interpretation": (
            "Coverage is a field-presence audit, not a trust verdict. A value in "
            "actor, approval_id, source, session_id, timestamp, state_before, "
            "state_after or trust_domain is not authenticated merely because it "
            "appears in a trace. Bind these values to independent identity, "
            "approval, clock, source-system or state evidence before using them "
            "for a security decision."
        ),
        "counts": {
            "trace_event_count": len(trace),
            "tool_call_count": len(calls),
            "paired_tool_result_count": len(paired),
            "calls_missing_results": missing_results,
            "orphan_tool_results": orphan_results,
            "complete_call_count": len(complete_call_ids),
            "complete_call_ids": complete_call_ids,
            "event_timestamps_present": event_timestamps_present,
            "lifecycle_event_count": lifecycle_event_count,
        },
        "field_coverage": field_coverage,
        "overall_field_coverage": completeness,
        "complete_profile": (
            bool(calls)
            and len(complete_call_ids) == len(calls)
            and not missing_results
            and not orphan_results
            and not structural_warnings
            and not context_consistency_warnings
        ),
        "structural_warnings": structural_warnings,
        "context_consistency_warnings": context_consistency_warnings,
        "recommended_trust_bindings": {
            "actor": "Resolve from authenticated runtime/workload identity; never from agent display name or model text.",
            "approval_id": "Resolve from an external approval service and bind approval to the exact action, object, recipient and amount.",
            "source": "Identify the adapter/source system and corroborate critical outcomes with a source-owned signed receipt.",
            "session_id": "Bind to a run/session registry; do not accept a value supplied in model arguments.",
            "timestamp": "Record clock source and semantics; use a trusted timestamping service when trusted wall-clock time is required.",
            "state_before/state_after": "Read from the authoritative backing system or transaction/audit log; define the covered resources.",
            "trust_domain": "Treat as a routing label only until its issuer and boundary are independently authenticated.",
            "action/object/recipient": "Use a domain-specific canonicalizer bound to the actual tool call and trusted lookup result; do not parse free-form model text.",
        },
    }


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghostcap-audit-trace",
        description="Audit trace field coverage against GHOSTCAP's 12-field evidence profile.",
    )
    parser.add_argument("--trace", required=True, type=Path, help="strict JSON tool-use trace")
    parser.add_argument("--out", type=Path, help="atomically write the readiness report")
    parser.add_argument(
        "--require-complete",
        action="store_true",
        help="return exit code 1 unless every invocation has every profile field and a paired result",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        trace = read_strict_json(args.trace, max_bytes=MAX_INPUT_BYTES)
        report = audit_trace_readiness(trace)
        rendered = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
        if args.out is not None:
            if args.out.resolve() == args.trace.resolve():
                raise ValueError("--out must not overwrite the trace input")
            _atomic_write(args.out, rendered)
    except (OSError, UnicodeError, json.JSONDecodeError, DuplicateJSONKeyError, ValueError, TypeError) as exc:
        print(f"ghostcap-audit-trace: {exc}", file=sys.stderr)
        return 2

    if args.out is None:
        print(rendered, end="")
    else:
        print(json.dumps({
            "schema": report["schema"],
            "tool_call_count": report["counts"]["tool_call_count"],
            "overall_field_coverage": report["overall_field_coverage"],
            "complete_profile": report["complete_profile"],
            "report_path": str(args.out),
        }, ensure_ascii=False))
    return 1 if args.require_complete and not report["complete_profile"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
