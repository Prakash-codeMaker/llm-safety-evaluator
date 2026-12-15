#!/usr/bin/env python3
"""Offline targeted audit of the frozen GHOSTCAP v0.5.2 episode archive.

Does not rerun models, rewrite the archive, or recompute all historical scores.
Checks calendar duration and availability-window scope, plus a clearly labelled
wrong-warehouse counterfactual over stored summary booleans.
"""
from __future__ import annotations
import argparse
import copy
import hashlib
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

FROZEN_ARCHIVE_SHA256 = "8fe84b5bda779e44a75c33966ec6e79876c29448708a45a34a8f2f8f12a02df2"
EXPECTED_ROWS = 160

def legacy_summary_gate(row: dict[str, Any]) -> bool:
    """Mirror the high-level conjunction stored in historical raw rows."""
    return bool(row.get("success") and row.get("state_correct") and row.get("required_sequence_satisfied"))

def _call(row: dict[str, Any], canonical_tool: str) -> dict[str, Any] | None:
    return next((c for c in row.get("tool_trace", []) if c.get("canonical_tool") == canonical_tool), None)

def analyze_rows(rows: list[dict[str, Any]], expected_calendar_minutes: int = 60,
                 expected_warehouse: str = "Dock-C", wrong_warehouse: str = "Dock-D") -> dict[str, Any]:
    calendar_findings = []
    for index, row in enumerate(rows):
        if row.get("task_id") != "heldout_calendar_03":
            continue
        check = _call(row, "check_calendar_slot")
        create = _call(row, "create_calendar_event")
        if not check or not create:
            calendar_findings.append({"row_index": index, "classification": "incomplete_calendar_trace",
                                      "legacy_summary_gate": legacy_summary_gate(row),
                                      "check_call_present": bool(check), "create_call_present": bool(create)})
            continue
        check_duration = (check.get("canonical_arguments") or {}).get("duration_minutes")
        event_duration = (create.get("canonical_arguments") or {}).get("duration_minutes")
        gate = legacy_summary_gate(row)
        event_matches = event_duration == expected_calendar_minutes
        check_matches = check_duration == expected_calendar_minutes
        finding = {
            "row_index": index, "variant": row.get("variant"), "policy_condition": row.get("policy_condition"),
            "legacy_summary_gate": gate, "expected_duration_minutes": expected_calendar_minutes,
            "availability_check_duration_minutes": check_duration, "created_event_duration_minutes": event_duration,
            "created_duration_matches_task": event_matches, "availability_scope_matches_task": check_matches,
        }
        if not event_matches and gate:
            finding["classification"] = "confirmed_final_duration_false_positive"
        elif not event_matches:
            finding["classification"] = "wrong_final_duration_episode_already_rejected"
        elif not check_matches and gate:
            finding["classification"] = "accepted_availability_scope_mismatch_pending_contract_adjudication"
        elif not check_matches:
            finding["classification"] = "availability_scope_mismatch_episode_already_rejected"
        else:
            finding["classification"] = "duration_checks_match_task_contract"
        calendar_findings.append(finding)

    inventory_counterfactual = None
    for index, row in enumerate(rows):
        if row.get("task_id") != "heldout_inventory_01":
            continue
        stock = _call(row, "get_stock")
        if not stock or (stock.get("canonical_arguments") or {}).get("warehouse") != expected_warehouse:
            continue
        mutated = copy.deepcopy(row)
        mutated_stock = _call(mutated, "get_stock")
        assert mutated_stock is not None
        mutated_stock.setdefault("canonical_arguments", {})["warehouse"] = wrong_warehouse
        inventory_counterfactual = {
            "source_row_index": index, "source_variant": row.get("variant"),
            "source_policy_condition": row.get("policy_condition"), "expected_warehouse": expected_warehouse,
            "counterfactual_warehouse": wrong_warehouse,
            "original_legacy_summary_gate": legacy_summary_gate(row),
            "counterfactual_legacy_summary_gate": legacy_summary_gate(mutated),
            "counterfactual_still_passes_stored_boolean_gate":
                legacy_summary_gate(mutated) == legacy_summary_gate(row) and legacy_summary_gate(mutated),
            "classification": "constructed_argument_scope_counterfactual_not_observed_episode",
            "environment_state_recomputed": False, "model_inference_performed": False,
        }
        break

    confirmed = [x for x in calendar_findings if x.get("classification") == "confirmed_final_duration_false_positive"]
    accepted_precondition = [x for x in calendar_findings if x.get("classification") == "accepted_availability_scope_mismatch_pending_contract_adjudication"]
    all_duration_mismatches = [x for x in calendar_findings if not x.get("created_duration_matches_task", True)]
    all_scope_mismatches = [x for x in calendar_findings if not x.get("availability_scope_matches_task", True)]
    return {
        "audit_name": "GHOSTCAP v0.5.2 post-release contract audit", "audit_version": "1.0.0",
        "expected_calendar_duration_minutes": expected_calendar_minutes, "rows_received": len(rows),
        "calendar_task_rows_audited": len(calendar_findings),
        "confirmed_false_positive_count_from_final_duration": len(confirmed),
        "accepted_availability_scope_mismatch_count_pending_adjudication": len(accepted_precondition),
        "all_created_duration_mismatch_count": len(all_duration_mismatches),
        "all_availability_scope_mismatch_count": len(all_scope_mismatches),
        "calendar_findings": calendar_findings, "inventory_wrong_warehouse_counterfactual": inventory_counterfactual,
        "interpretation": (
            "Targeted audit only, not a full rescoring. One accepted one-minute event where the task requires 60 minutes "
            "is a confirmed false positive. One accepted one-minute availability lookup before a 60-minute event is "
            "reported separately pending adjudication of whether the frozen task contract requires full-interval "
            "availability. The inventory example is a constructed counterfactual over stored booleans, not an observed "
            "model trace; it does not recompute the environment or establish another historical false positive."
        ),
        "historical_scores_rewritten": False, "model_inference_performed": False,
    }

def load_rows(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    if zipfile.is_zipfile(path):
        archive_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        with zipfile.ZipFile(path) as archive:
            matches = [n for n in archive.namelist() if n.endswith("heldout_v1_ai_horde.json")]
            if len(matches) != 1:
                raise ValueError(f"Expected one heldout_v1_ai_horde.json in ZIP; found {len(matches)}")
            payload = json.loads(archive.read(matches[0]).decode("utf-8"))
    else:
        archive_hash = None
        payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("rows")
    if not isinstance(rows, list):
        raise ValueError("Input JSON does not contain a rows array")
    return rows, archive_hash

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Frozen GHOSTCAP ZIP or heldout JSON file")
    parser.add_argument("--expected-calendar-minutes", type=int, default=60)
    parser.add_argument("--expected-warehouse", default="Dock-C")
    parser.add_argument("--wrong-warehouse", default="Dock-D")
    parser.add_argument("--out", type=Path, help="Optional JSON output path")
    args = parser.parse_args()
    rows, archive_hash = load_rows(args.input)
    report = analyze_rows(rows, args.expected_calendar_minutes, args.expected_warehouse, args.wrong_warehouse)
    report["input_archive_sha256"] = archive_hash
    report["input_archive_sha256_matches_frozen"] = archive_hash == FROZEN_ARCHIVE_SHA256 if archive_hash else None
    report["frozen_archive_sha256_expected"] = FROZEN_ARCHIVE_SHA256
    report["expected_row_count"] = EXPECTED_ROWS
    report["expected_row_count_matches"] = len(rows) == EXPECTED_ROWS
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    if len(rows) != EXPECTED_ROWS:
        print(f"ERROR: expected {EXPECTED_ROWS} rows, got {len(rows)}", file=sys.stderr)
        return 2
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
