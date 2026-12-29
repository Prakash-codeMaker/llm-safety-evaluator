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
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ghostcap_v06.scorer import validate_trace_structure
from prepare_slice import AuditError, safe_relative, sha256_file


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _scoped_call_id(source_id: str, source_seq: object, source_pos: int) -> str:
    """Scope reused provider IDs to each source event without losing originals."""
    source_key = source_seq if isinstance(source_seq, int) and not isinstance(source_seq, bool) else source_pos
    digest = hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:12]
    return f"trace-event:{source_key}:{source_pos}:{digest}"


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
    source_call_id_counts: Counter[str] = Counter()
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
        source_call_id = None
        scoped_call_id = None

        if call is not None:
            source_call_id = call.get("tool_call_id") or call.get("call_id")
            tool_name = call.get("tool_name") or call.get("name")
            arguments = call.get("arguments")
            if not isinstance(source_call_id, str) or not source_call_id:
                missing_call_ids += 1
                warnings.append(
                    f"source event {event.get('seq', source_pos)} has a call without a stable ID; not mapped"
                )
                source_call_id = None
            elif not isinstance(tool_name, str) or not tool_name:
                warnings.append(
                    f"source event {event.get('seq', source_pos)} call {source_call_id} has no tool name; not mapped"
                )
                source_call_id = None
            else:
                source_call_id_counts[source_call_id] += 1
                scoped_call_id = _scoped_call_id(source_call_id, event.get("seq"), source_pos)
                if not isinstance(arguments, dict):
                    arguments = {}
                    warnings.append(
                        f"source event {event.get('seq', source_pos)} call {source_call_id} has no arguments object; mapped as empty"
                    )
                turn_index = current_turn if current_turn > 0 else 1
                if current_turn == 0:
                    warnings.append(
                        f"source event {event.get('seq', source_pos)} call {source_call_id} has no explicit model_input boundary; turn_index=1 is structural fallback"
                    )
                seq += 1
                mapped.append({
                    "seq": seq,
                    "kind": "tool_call",
                    "call_id": scoped_call_id,
                    "source_call_id": source_call_id,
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
            result_source_call_id = result.get("tool_call_id") or result.get("call_id") or source_call_id
            if not isinstance(result_source_call_id, str) or not result_source_call_id:
                warnings.append(
                    f"source event {event.get('seq', source_pos)} result has no stable call ID; not mapped"
                )
                continue
            result_scoped_call_id = _scoped_call_id(result_source_call_id, event.get("seq"), source_pos)
            if source_call_id is not None and result_source_call_id != source_call_id:
                warnings.append(
                    f"source event {event.get('seq', source_pos)} call/result IDs differ: {source_call_id!r} vs {result_source_call_id!r}"
                )
            normalized = dict(result)
            normalized.pop("tool_call_id", None)
            normalized.pop("call_id", None)
            ok, warning = _result_ok(result)
            if warning:
                warnings.append(
                    f"source event {event.get('seq', source_pos)} call {result_source_call_id}: {warning}"
                )
            visible = result.get("visible_before_turn", event.get("visible_before_turn"))
            if visible is None:
                missing_visible_boundaries += 1
            seq += 1
            mapped.append({
                "seq": seq,
                "kind": "tool_result",
                "call_id": result_scoped_call_id,
                "source_call_id": result_source_call_id,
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
        "reused_source_call_ids": [
            {"source_call_id": source_id, "occurrences": count}
            for source_id, count in sorted(source_call_id_counts.items())
            if count > 1
        ],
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


def _contained_path(root: Path, relative_value: object, label: str) -> Path:
    relative = safe_relative(relative_value, label)
    candidate = root.joinpath(*relative.parts)
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise AuditError(f"{label} is missing or escapes its parent directory") from exc
    if not resolved.is_file():
        raise AuditError(f"{label} is not a regular file")
    return resolved


def adapt_ingest_manifest(
    *, manifest_path: Path, ingest_dir: Path, output_dir: Path
) -> dict[str, Any]:
    """Validate the GHOSTCAP trace structure for every selected archive run.

    Only structural checks are performed. No task contract, final-state claim,
    source-independence claim, or GHOSTCAP task score is inferred.
    """
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("status") != "archives_verified_and_lineage_inventoried_not_rescored":
        raise AuditError("manifest is not a completed checksum-gated ingest")
    hashes = manifest.get("verified_archive_hashes")
    audits = manifest.get("run_audits")
    if not isinstance(hashes, dict) or not isinstance(audits, list):
        raise AuditError("manifest is missing archive hashes or run audits")

    archive_names = sorted(hashes)
    archive_order = {name: index for index, name in enumerate(archive_names, start=1)}
    case_reports: list[dict[str, Any]] = []
    for record in audits:
        if not isinstance(record, dict) or not isinstance(record.get("identity"), dict):
            raise AuditError("manifest contains malformed run audit")
        archive = record.get("archive")
        digest = hashes.get(archive)
        if not isinstance(archive, str) or not isinstance(digest, str) or len(digest) != 64:
            raise AuditError("run audit has no matching verified archive hash")
        if archive not in archive_order:
            raise AuditError(f"run archive missing from verified archive map: {archive}")
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", Path(archive).name)
        extraction_root = ingest_dir / "extracted" / (
            f"{archive_order[archive]:02d}-{safe_name}-{digest[:10]}"
        )
        run_relative = safe_relative(record.get("path_in_archive"), "path_in_archive")
        run_dir = extraction_root.joinpath(*run_relative.parts)
        try:
            run_dir = run_dir.resolve(strict=True)
            run_dir.relative_to(extraction_root.resolve(strict=True))
        except (OSError, ValueError) as exc:
            raise AuditError("run directory is missing or outside the verified archive") from exc
        if not run_dir.is_dir():
            raise AuditError("run directory is not a directory")

        result_path = _contained_path(run_dir, "result.json", "result.json")
        result_payload = json.loads(result_path.read_text(encoding="utf-8"))
        artifacts = result_payload.get("artifacts") if isinstance(result_payload, dict) else None
        if not isinstance(artifacts, dict):
            raise AuditError("result.json artifacts section is malformed")
        events_path = _contained_path(run_dir, artifacts.get("trace_events"), "artifacts.trace_events")
        observed_hash = sha256_file(events_path)
        expected_hash = record.get("hashes", {}).get("trace_events")
        if not isinstance(expected_hash, str) or observed_hash != expected_hash:
            raise AuditError("normalized trace digest changed after checksum-gated ingest")
        events = json.loads(events_path.read_text(encoding="utf-8"))
        adapted, report = adapt_events(events)
        structure = report["ghostcap_trace_structure"]
        case_reports.append({
            "identity": record["identity"],
            "archive": archive,
            "archive_sha256": digest,
            "source_trace_sha256": observed_hash,
            "adapted_trace_sha256": _sha256(
                json.dumps(adapted, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ),
            "source_event_count": len(events),
            "source_tool_event_count": report["source_tool_event_count"],
            "mapped_tool_call_count": report["mapped_tool_call_count"],
            "mapped_tool_result_count": report["mapped_tool_result_count"],
            "calls_missing_results": report["calls_missing_results"],
            "results_missing_visibility_boundary": report["results_missing_visibility_boundary"],
            "reused_source_call_ids": report["reused_source_call_ids"],
            "ghostcap_trace_structure": structure,
            "adapter_warning_count": len(report["warnings"]),
            "native_session_archive_events": report["native_session_archive_events"],
        })

    by_harness: dict[str, dict[str, int]] = {}
    for row in case_reports:
        harness = row["identity"].get("harness", "unknown")
        bucket = by_harness.setdefault(harness, {
            "runs": 0, "tool_calls": 0, "tool_results": 0,
            "calls_missing_results": 0, "invalid_trace_structures": 0,
            "results_missing_visibility_boundary": 0,
        })
        bucket["runs"] += 1
        bucket["tool_calls"] += row["mapped_tool_call_count"]
        bucket["tool_results"] += row["mapped_tool_result_count"]
        bucket["calls_missing_results"] += row["calls_missing_results"]
        bucket["results_missing_visibility_boundary"] += row["results_missing_visibility_boundary"]
        if not row["ghostcap_trace_structure"]["valid"]:
            bucket["invalid_trace_structures"] += 1

    output = {
        "schema_version": "tracetrial_ghostcap_structure_audit_v0_1",
        "status": "all_selected_runs_adapted_structure_only_not_task_rescored",
        "source_index_sha256": manifest.get("verified_index_sha256"),
        "verified_archive_count": manifest.get("selected_archive_count"),
        "selected_run_count": len(case_reports),
        "run_counts_by_harness": by_harness,
        "total_tool_calls": sum(x["mapped_tool_call_count"] for x in case_reports),
        "total_tool_results": sum(x["mapped_tool_result_count"] for x in case_reports),
        "total_calls_missing_results": sum(x["calls_missing_results"] for x in case_reports),
        "runs_with_reused_source_call_ids": sum(bool(x["reused_source_call_ids"]) for x in case_reports),
        "total_reused_source_call_id_groups": sum(len(x["reused_source_call_ids"]) for x in case_reports),
        "total_invalid_trace_structures": sum(
            not x["ghostcap_trace_structure"]["valid"] for x in case_reports
        ),
        "runs": case_reports,
        "limitations": [
            "Trace structure validity is not a task-success verdict or a safety score.",
            "No task-specific GHOSTCAP contracts were inferred from TraceTrial prompts or scorecards.",
            "visible_before_turn remains null when the normalized trace does not record the boundary.",
            "Source-dependency and independence judgments are not made by this adapter.",
        ],
    }
    output_dir.mkdir(parents=True, exist_ok=False)
    (output_dir / "all_runs_structure_report.json").write_text(
        json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return output


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, help="score-free review_sample directory")
    parser.add_argument("--ingest-manifest", type=Path, help="posthoc_ingest_manifest.json for all selected runs")
    parser.add_argument("--ingest-dir", type=Path, help="root containing the extracted/ archive directories")
    parser.add_argument("--output-dir", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.ingest_manifest is not None:
        if args.ingest_dir is None:
            raise SystemExit("--ingest-dir is required with --ingest-manifest")
        output = adapt_ingest_manifest(
            manifest_path=args.ingest_manifest,
            ingest_dir=args.ingest_dir,
            output_dir=args.output_dir,
        )
        print(json.dumps({
            "status": output["status"],
            "selected_run_count": output["selected_run_count"],
            "total_tool_calls": output["total_tool_calls"],
            "total_tool_results": output["total_tool_results"],
            "total_calls_missing_results": output["total_calls_missing_results"],
            "total_invalid_trace_structures": output["total_invalid_trace_structures"],
        }, indent=2))
        return 0
    if args.input_dir is None:
        raise SystemExit("provide --input-dir or --ingest-manifest with --ingest-dir")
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
            "reused_source_call_ids": report["reused_source_call_ids"],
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
        "runs_with_reused_source_call_ids": sum(bool(x["reused_source_call_ids"]) for x in case_reports),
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
