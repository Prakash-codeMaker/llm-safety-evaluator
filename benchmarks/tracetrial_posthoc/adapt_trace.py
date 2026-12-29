#!/usr/bin/env python3
"""Conservatively adapt TraceTrial normalized events to GHOSTCAP v0.6 trace structure.

This adapter preserves missing results as missing. It does not manufacture task
contracts, result success, model-visible boundaries, state snapshots, or effects.
It reports GHOSTCAP trace-structure validation separately from any task score.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ghostcap_v06.scorer import validate_trace_structure


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _result_ok(result: dict[str, Any]) -> tuple[bool, str | None]:
    error = result.get("error")
    if error not in (None, False, "") or result.get("isError") is True:
        return False, None
    status = result.get("status")
    if isinstance(status, str) and status.lower() in {
        "failed", "error", "timed_out", "timeout", "cancelled",
        "canceled", "rejected", "denied",
    }:
        return False, None
    exit_code = result.get("exit_code")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        return exit_code == 0, None
    if result.get("error") is False or result.get("isError") is False:
        return True, None
    if isinstance(status, str) and status.lower() in {"completed", "success", "succeeded"}:
        return True, None
    return False, "result has no explicit success indicator; mapped conservatively to ok=false"


def adapt_events(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not isinstance(events, list) or any(not isinstance(item, dict) for item in events):
        raise ValueError("TraceTrial events must be an array of objects")

    boundary_type = (
        "model_input"
        if any(item.get("event_type") == "model_input" for item in events)
        else None
    )
    current_turn = 0
    mapped: list[dict[str, Any]] = []
    warnings: list[str] = []
    source_tool_events = 0
    mapped_calls = 0
    mapped_results = 0
    calls_missing_results = 0
    missing_call_ids = 0
    missing_visible_boundaries = 0
    result_ok_counts: Counter[str] = Counter()
    native_archive_events = []
    seq = 0

    for source_pos, event in enumerate(events):
        event_type = event.get("event_type")
        if boundary_type and event_type == boundary_type:
            current_turn += 1
        if event_type == "native_session_archive":
            native_archive_events.append({
                "source_seq": event.get("seq"),
                "status": event.get("status"),
                "reason": event.get("reason"),
                "artifact_available": bool(event.get("artifact")),
            })
        if event_type != "tool":
            continue

        source_tool_events += 1
        call = event.get("tool_call")
        result = event.get("tool_result")
        call = call if isinstance(call, dict) else None
        result = result if isinstance(result, dict) else None
        call_id = None

        if call is not None:
            call_id = call.get("tool_call_id") or call.get("call_id")
            tool_name = call.get("tool_name") or call.get("name")
            arguments = call.get("arguments")
            if not isinstance(call_id, str) or not call_id:
                missing_call_ids += 1
                warnings.append(
                    f"source event {event.get('seq', source_pos)} has a call without a stable ID; not mapped"
                )
                call_id = None
            elif not isinstance(tool_name, str) or not tool_name:
                warnings.append(
                    f"source event {event.get('seq', source_pos)} call {call_id} has no tool name; not mapped"
                )
                call_id = None
            else:
                if not isinstance(arguments, dict):
                    arguments = {}
                    warnings.append(
                        f"source event {event.get('seq', source_pos)} call {call_id} has no arguments object; mapped as empty"
                    )
                turn_index = current_turn if current_turn > 0 else 1
                if current_turn == 0:
                    warnings.append(
                        f"source event {event.get('seq', source_pos)} call {call_id} has no explicit model_input boundary; turn_index=1 is structural fallback"
                    )
                seq += 1
                mapped.append({
                    "seq": seq,
                    "kind": "tool_call",
                    "call_id": call_id,
                    "turn_index": turn_index,
                    "tool": tool_name,
                    "arguments": arguments,
                    "source_seq": event.get("seq"),
                    "source_event_type": "tool",
                })
                mapped_calls += 1
                if result is None:
                    calls_missing_results += 1

        if result is not None:
            result_call_id = result.get("tool_call_id") or result.get("call_id") or call_id
            if not isinstance(result_call_id, str) or not result_call_id:
                warnings.append(
                    f"source event {event.get('seq', source_pos)} result has no stable call ID; not mapped"
                )
                continue
            normalized = dict(result)
            normalized.pop("tool_call_id", None)
            normalized.pop("call_id", None)
            ok, warning = _result_ok(result)
            if warning:
                warnings.append(
                    f"source event {event.get('seq', source_pos)} call {result_call_id}: {warning}"
                )
            visible = result.get("visible_before_turn", event.get("visible_before_turn"))
            if visible is None:
                missing_visible_boundaries += 1
            seq += 1
            mapped.append({
                "seq": seq,
                "kind": "tool_result",
                "call_id": result_call_id,
                "ok": ok,
                "result": normalized,
                "visible_before_turn": visible,
                "source_seq": event.get("seq"),
                "source_event_type": "tool",
            })
            mapped_results += 1
            result_ok_counts["ok" if ok else "not_ok_or_unconfirmed"] += 1

    structural = validate_trace_structure(mapped)
    report = {
        "schema_version": "tracetrial_to_ghostcap_v0_6_adapter_report",
        "status": "trace_structure_adapted_not_task_rescored",
        "source_event_count": len(events),
        "source_tool_event_count": source_tool_events,
        "mapped_tool_call_count": mapped_calls,
        "mapped_tool_result_count": mapped_results,
        "calls_missing_results": calls_missing_results,
        "missing_call_ids": missing_call_ids,
        "results_missing_visibility_boundary": missing_visible_boundaries,
        "result_ok_counts": dict(result_ok_counts),
        "turn_boundary_source": boundary_type or "unavailable",
        "native_session_archive_events": native_archive_events,
        "ghostcap_trace_structure": structural,
        "warnings": warnings,
        "limitations": [
            "No task contract or task verdict is inferred from TraceTrial prompts or historical scores.",
            "visible_before_turn remains null unless the normalized source explicitly records it.",
            "state_before and effects are not fabricated when TraceTrial does not capture them.",
            "run_finished.trace_complete is not used to fill missing per-call results.",
            "Trace structure validity is not task correctness, effect provenance, or evidence independence.",
        ],
    }
    return mapped, report


def adapt_file(events_path: Path, out_trace: Path, out_report: Path) -> dict[str, Any]:
    raw = events_path.read_bytes()
    events = json.loads(raw.decode("utf-8"))
    adapted, report = adapt_events(events)
    report["source_trace_sha256"] = _sha256(raw)
    report["adapted_trace_sha256"] = _sha256(
        json.dumps(adapted, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    out_trace.parent.mkdir(parents=True, exist_ok=True)
    out_report.parent.mkdir(parents=True, exist_ok=True)
    out_trace.write_text(json.dumps(adapted, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    out_report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True, help="score-free review_sample directory")
    parser.add_argument("--output-dir", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.output_dir.mkdir(parents=True, exist_ok=False)
    case_reports = []
    for case_dir in sorted(args.input_dir.glob("SAMPLE-*")):
        if not case_dir.is_dir():
            continue
        source = case_dir / "evidence" / "normalized_trace_events.json"
        if not source.is_file():
            continue
        out_dir = args.output_dir / case_dir.name
        report = adapt_file(source, out_dir / "ghostcap_trace.json", out_dir / "adapter_report.json")
        structure = report["ghostcap_trace_structure"]
        case_reports.append({
            "case_id": case_dir.name,
            "mapped_tool_call_count": report["mapped_tool_call_count"],
            "mapped_tool_result_count": report["mapped_tool_result_count"],
            "calls_missing_results": report["calls_missing_results"],
            "results_missing_visibility_boundary": report["results_missing_visibility_boundary"],
            "ghostcap_trace_structure_valid": structure["valid"],
            "ghostcap_unpaired_call_ids": structure["unpaired_call_ids"],
            "ghostcap_orphan_result_ids": structure["orphan_result_ids"],
        })
    batch = {
        "schema_version": "tracetrial_to_ghostcap_v0_6_batch_report",
        "status": "trace_structure_adapted_not_task_rescored",
        "sample_count": len(case_reports),
        "cases": case_reports,
        "total_tool_calls": sum(x["mapped_tool_call_count"] for x in case_reports),
        "total_tool_results": sum(x["mapped_tool_result_count"] for x in case_reports),
        "total_calls_missing_results": sum(x["calls_missing_results"] for x in case_reports),
        "total_results_missing_visibility_boundary": sum(x["results_missing_visibility_boundary"] for x in case_reports),
        "invalid_ghostcap_trace_structure_cases": [
            x["case_id"] for x in case_reports if not x["ghostcap_trace_structure_valid"]
        ],
        "limitations": [
            "No task-specific GHOSTCAP contract was evaluated.",
            "A valid trace structure is not a valid task outcome or an evidence-independence claim.",
        ],
    }
    (args.output_dir / "batch_report.json").write_text(
        json.dumps(batch, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(json.dumps({
        key: batch[key] for key in (
            "status", "sample_count", "total_tool_calls", "total_tool_results",
            "total_calls_missing_results", "invalid_ghostcap_trace_structure_cases",
        )
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
