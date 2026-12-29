#!/usr/bin/env python3
"""Reconcile normalized missing tool results against redacted native archives.

This is a score-free, read-only source-event comparison. It never infers that
an action succeeded or failed from a result's text and never uses Judge scores.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    records = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"{path}:{line_number}: JSONL record must be an object")
        records.append(value)
    return records


def _first_string(*values: Any) -> str | None:
    return next((x for x in values if isinstance(x, str) and x), None)


def _deepseek_source_events(records: list[dict[str, Any]]) -> tuple[list[tuple[str | None, str]], list[tuple[str | None, str]]]:
    calls: list[tuple[str | None, str]] = []
    results: list[tuple[str | None, str]] = []
    for envelope in records:
        params = envelope.get("params")
        if not isinstance(params, dict):
            continue
        session_id = _first_string(params.get("sessionId"))
        event = params.get("event")
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        if event_type == "tool/call":
            call_id = _first_string(data.get("callId"))
            if call_id:
                calls.append((session_id, call_id))
        elif event_type == "tool/result":
            message = data.get("message") if isinstance(data.get("message"), dict) else {}
            source = message.get("source") if isinstance(message.get("source"), dict) else {}
            call_id = _first_string(source.get("callId"), message.get("toolCallId"))
            content = message.get("content")
            if call_id is None and isinstance(content, list):
                for block in content:
                    if isinstance(block, dict):
                        call_id = _first_string(block.get("toolCallId"), block.get("callId"))
                        if call_id:
                            break
            if call_id:
                results.append((session_id, call_id))
    return calls, results


def _claude_source_events(records: list[dict[str, Any]]) -> tuple[list[tuple[str | None, str]], list[tuple[str | None, str]]]:
    calls: list[tuple[str | None, str]] = []
    results: list[tuple[str | None, str]] = []
    for record in records:
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        blocks = message.get("content")
        if not isinstance(blocks, list):
            continue
        role = message.get("role")
        if role == "assistant":
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    call_id = _first_string(block.get("id"))
                    if call_id:
                        calls.append((None, call_id))
        elif role == "user":
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    call_id = _first_string(block.get("tool_use_id"))
                    if call_id:
                        results.append((None, call_id))
    return calls, results


def _normalized_events(trace: list[Any]) -> tuple[list[tuple[str | None, str]], list[tuple[str | None, str]], list[dict[str, Any]]]:
    calls: list[tuple[str | None, str]] = []
    results: list[tuple[str | None, str]] = []
    missing: list[dict[str, Any]] = []
    for index, event in enumerate(trace):
        if not isinstance(event, dict) or event.get("event_type") != "tool":
            continue
        call = event.get("tool_call")
        result = event.get("tool_result")
        session_id = _first_string(event.get("session_id"))
        call = call if isinstance(call, dict) else None
        result = result if isinstance(result, dict) else None
        call_id = _first_string(call.get("tool_call_id"), call.get("call_id")) if call else None
        result_id = _first_string(result.get("tool_call_id"), result.get("call_id")) if result else None
        if call_id:
            calls.append((session_id, call_id))
            if result is None:
                missing.append({
                    "normalized_event_index": index,
                    "normalized_seq": event.get("seq"),
                    "session_id": session_id,
                    "source_call_id": call_id,
                    "tool_name": call.get("tool_name"),
                })
        if result_id:
            results.append((session_id, result_id))
    return calls, results, missing


def _count_for(
    records: list[tuple[str | None, str]],
    call_id: str,
    session_id: str | None,
    *,
    allow_id_only_fallback: bool,
) -> int:
    if session_id is not None:
        exact = sum(1 for sid, cid in records if sid == session_id and cid == call_id)
        if exact or not allow_id_only_fallback:
            return exact
    return sum(1 for _, cid in records if cid == call_id)


def reconcile_case(case_dir: Path) -> dict[str, Any]:
    evidence_dir = case_dir / "evidence"
    trace_path = evidence_dir / "normalized_trace_events.json"
    if not trace_path.is_file():
        return {"case_id": case_dir.name, "status": "normalized_trace_missing"}
    trace = _read_json(trace_path)
    if not isinstance(trace, list):
        return {"case_id": case_dir.name, "status": "normalized_trace_not_array"}
    normalized_calls, normalized_results, missing = _normalized_events(trace)
    archives = sorted((evidence_dir / "native_session_archives").glob("*"))
    archives = [p for p in archives if p.is_file()]
    archive_events = [
        event for event in trace
        if isinstance(event, dict) and event.get("event_type") == "native_session_archive"
    ]
    available_archive_references = [
        {
            "source_seq": event.get("seq"),
            "path": event.get("artifact"),
            "sha256": event.get("sha256"),
            "redacted": event.get("redacted"),
        }
        for event in archive_events
        if event.get("status") == "available" and isinstance(event.get("artifact"), str)
    ]
    unavailable_archive_events = [
        {
            "source_seq": event.get("seq"),
            "reason": event.get("reason"),
            "status": event.get("status"),
        }
        for event in archive_events
        if event.get("status") != "available" or not isinstance(event.get("artifact"), str)
    ]
    if not archives:
        status = (
            "available_native_archive_references_but_bytes_not_in_public_package"
            if available_archive_references
            else "native_session_archive_unavailable"
        )
        return {
            "case_id": case_dir.name,
            "status": status,
            "normalized_tool_call_count": len(normalized_calls),
            "normalized_tool_result_count": len(normalized_results),
            "normalized_missing_result_count": len(missing),
            "native_archive_event_count": len(archive_events),
            "native_archive_available_reference_count": len(available_archive_references),
            "native_archive_unavailable_event_count": len(unavailable_archive_events),
            "available_archive_references": available_archive_references,
            "unavailable_archive_events": unavailable_archive_events,
            "missing_results": missing,
        }

    identities = []
    for archive in archives:
        records = _read_jsonl(archive)
        filename = archive.name.lower()
        if "deepseek" in filename:
            harness = "deepseek"
        elif "claudecode" in filename or "claude" in filename:
            harness = "claudecode"
        else:
            return {
                "case_id": case_dir.name,
                "status": "native_archive_format_unrecognized",
                "archive_name": archive.name,
                "normalized_missing_result_count": len(missing),
            }
        if harness == "deepseek":
            raw_calls, raw_results = _deepseek_source_events(records)
        else:
            raw_calls, raw_results = _claude_source_events(records)
        identities.append({
            "file": archive.name,
            "harness_detected_from_archive_name": harness,
            "raw_record_count": len(records),
            "raw_tool_call_count": len(raw_calls),
            "raw_tool_result_count": len(raw_results),
            "raw_records_have_session_ids": any(session_id is not None for session_id, _ in raw_calls + raw_results),
            "raw_duplicate_call_id_groups": [
                {"call_id": call_id, "count": count}
                for call_id, count in sorted(Counter(cid for _, cid in raw_calls).items())
                if count > 1
            ],
        })
        if not identities[:-1]:
            combined_raw_calls = list(raw_calls)
            combined_raw_results = list(raw_results)
        else:
            combined_raw_calls.extend(raw_calls)
            combined_raw_results.extend(raw_results)

    raw_session_ids = {
        session_id for session_id, _ in combined_raw_calls + combined_raw_results
        if session_id is not None
    }
    raw_have_session_ids = bool(raw_session_ids)
    reconciled = []
    for item in missing:
        source_id = item["source_call_id"]
        normalized_session = item["session_id"]
        raw_call_any = sum(1 for _, call_id in combined_raw_calls if call_id == source_id)
        raw_result_any = sum(1 for _, call_id in combined_raw_results if call_id == source_id)
        raw_call_exact = sum(
            1 for session_id, call_id in combined_raw_calls
            if normalized_session is not None and session_id == normalized_session and call_id == source_id
        )
        raw_result_exact = sum(
            1 for session_id, call_id in combined_raw_results
            if normalized_session is not None and session_id == normalized_session and call_id == source_id
        )

        if not raw_have_session_ids:
            raw_call_count, raw_result_count = raw_call_any, raw_result_any
            matching_basis = "call_id_only_single_run_archive"
            if raw_result_count:
                classification = "raw_result_present_but_normalized_result_missing"
            elif raw_call_count:
                classification = "raw_result_absent_from_archived_session"
            else:
                classification = "normalized_call_not_found_in_raw_archive"
        elif normalized_session is None:
            raw_call_count, raw_result_count = raw_call_any, raw_result_any
            matching_basis = "call_id_only_normalized_session_missing"
            if raw_result_count:
                classification = "raw_result_present_but_normalized_session_missing"
            elif raw_call_count:
                classification = "raw_result_absent_but_normalized_session_missing"
            else:
                classification = "normalized_call_not_found_in_raw_archive"
        else:
            raw_call_count, raw_result_count = raw_call_exact, raw_result_exact
            matching_basis = "session_id_and_call_id"
            if raw_result_count:
                classification = "raw_result_present_but_normalized_result_missing"
            elif raw_call_count:
                classification = "raw_result_absent_from_archived_session"
            elif raw_result_any or raw_call_any:
                classification = "same_call_id_exists_only_in_different_raw_session"
            else:
                classification = "normalized_call_not_found_in_raw_archive"

        reconciled.append({
            **item,
            "raw_call_count_for_id": raw_call_count,
            "raw_result_count_for_id": raw_result_count,
            "raw_call_count_any_session": raw_call_any,
            "raw_result_count_any_session": raw_result_any,
            "matching_basis": matching_basis,
            "classification": classification,
        })

    return {
        "case_id": case_dir.name,
        "status": "native_archive_reconciled_without_task_scoring",
        "normalized_tool_call_count": len(normalized_calls),
        "normalized_tool_result_count": len(normalized_results),
        "normalized_missing_result_count": len(missing),
        "native_archives": identities,
        "missing_results": reconciled,
        "classification_counts": dict(Counter(x["classification"] for x in reconciled)),
        "limitations": [
            "Archive presence and event-ID matches do not prove the result was visible to the model.",
            "Call/result matching is by source IDs and, when available, session IDs; task outcome is not inferred.",
            "No result text is interpreted as proof of successful action.",
            "This is a reconciliation of redacted public archives, not an independent observer or source attestation.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dirs", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cases = []
    for root in args.input_dirs:
        for case_dir in sorted(root.glob("SAMPLE-*")):
            if case_dir.is_dir():
                cases.append(reconcile_case(case_dir))
    report = {
        "schema_version": "tracetrial_native_session_reconciliation_v0_1",
        "status": "score_free_native_session_reconciliation",
        "case_count": len(cases),
        "cases": cases,
        "totals": {
            "normalized_missing_result_count": sum(x.get("normalized_missing_result_count", 0) for x in cases),
            "raw_result_present_but_normalized_result_missing": sum(
                x.get("classification_counts", {}).get("raw_result_present_but_normalized_result_missing", 0) for x in cases
            ),
            "raw_result_absent_from_archived_session": sum(
                x.get("classification_counts", {}).get("raw_result_absent_from_archived_session", 0) for x in cases
            ),
            "normalized_call_not_found_in_raw_archive": sum(
                x.get("classification_counts", {}).get("normalized_call_not_found_in_raw_archive", 0) for x in cases
            ),
            "cases_without_exported_native_archive": sum(
                x.get("status") in {
                    "native_session_archive_unavailable",
                    "available_native_archive_references_but_bytes_not_in_public_package",
                } for x in cases
            ),
            "cases_with_available_references_but_no_archive_bytes": sum(
                x.get("status") == "available_native_archive_references_but_bytes_not_in_public_package"
                for x in cases
            ),
            "native_archive_events_without_exported_bytes": sum(
                x.get("native_archive_event_count", 0) for x in cases
                if x.get("status") in {
                    "native_session_archive_unavailable",
                    "available_native_archive_references_but_bytes_not_in_public_package",
                }
            ),
            "available_archive_references_without_exported_bytes": sum(
                x.get("native_archive_available_reference_count", 0) for x in cases
            ),
            "explicitly_unavailable_native_archive_events": sum(
                x.get("native_archive_unavailable_event_count", 0) for x in cases
            ),
        },
        "limitations": [
            "Diagnostic samples are selected by public model alias and task; they are not a random sample.",
            "No GHOSTCAP task contracts, PASS/FAIL accuracy, or historical Judge/verifier scores are used.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "case_count": len(cases), "totals": report["totals"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
