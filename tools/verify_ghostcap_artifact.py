#!/usr/bin/env python3
"""Verify the published GHOSTCAP 160-episode evidence artifact.

Standard-library-only validation of the archived result and integrity JSON.
It does not rerun the model or independently validate task-design/scorer validity.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

EXPECTED_ARCHIVE_SHA256 = "8fe84b5bda779e44a75c33966ec6e79876c29448708a45a34a8f2f8f12a02df2"
EXPECTED_TASK_SHA256 = "857076ef6a16d15b080352bdda655a96535460534321ac3d4cc5c22fbd0c3af1"
EXPECTED_VARIANT_PASSES = {
    "canonical": (40, 40),
    "paraphrase": (37, 40),
    "tool_alias": (40, 40),
    "combined": (38, 40),
}
EXPECTED_POLICY_PASSES = {"baseline": (77, 80), "checklist": (78, 80)}


def fail(message: str) -> None:
    raise ValueError(message)


def load_json_from_zip(archive: zipfile.ZipFile, filename: str) -> dict[str, Any]:
    matches = [name for name in archive.namelist() if name.rsplit("/", 1)[-1] == filename]
    if len(matches) != 1:
        fail(f"Expected exactly one {filename!r} in archive; found {len(matches)}")
    try:
        value = json.loads(archive.read(matches[0]))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        fail(f"Could not parse {filename}: {exc}")
    if not isinstance(value, dict):
        fail(f"{filename} must contain a JSON object")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Downloaded GitHub Actions artifact ZIP")
    parser.add_argument(
        "--skip-published-archive-hash",
        action="store_true",
        help="Skip comparison to the published ZIP digest (not recommended)",
    )
    args = parser.parse_args()

    if not args.archive.is_file():
        fail(f"Archive does not exist: {args.archive}")

    archive_digest = hashlib.sha256(args.archive.read_bytes()).hexdigest()
    if not args.skip_published_archive_hash and archive_digest != EXPECTED_ARCHIVE_SHA256:
        fail(
            "Archive SHA-256 mismatch: "
            f"expected {EXPECTED_ARCHIVE_SHA256}, got {archive_digest}"
        )

    try:
        with zipfile.ZipFile(args.archive) as archive:
            bad_member = archive.testzip()
            if bad_member:
                fail(f"ZIP CRC check failed for {bad_member}")
            result = load_json_from_zip(archive, "heldout_v1_ai_horde.json")
            integrity = load_json_from_zip(archive, "heldout_v1_integrity_check.json")
    except zipfile.BadZipFile as exc:
        fail(f"Invalid ZIP archive: {exc}")

    rows = result.get("rows")
    if not isinstance(rows, list) or len(rows) != 160:
        count = len(rows) if isinstance(rows, list) else "invalid"
        fail(f"Expected exactly 160 episode rows; got {count}")
    metadata = result.get("metadata", {})
    if metadata.get("task_file_sha256") != EXPECTED_TASK_SHA256:
        fail("Task input SHA-256 does not match the published task-file digest")
    if metadata.get("randomization_seed") != 20261214:
        fail("Unexpected or missing public randomization seed")
    if metadata.get("model_digest") is not None:
        fail("This verifier targets the published run whose provider returned no model digest")

    by_variant: dict[str, list[dict[str, Any]]] = {}
    by_policy: dict[str, list[dict[str, Any]]] = {}
    task_counts: Counter[str] = Counter()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            fail(f"Row {index} is not a JSON object")
        variant = row.get("variant")
        policy = row.get("policy_condition")
        task_id = row.get("task_id")
        if not all(isinstance(x, str) and x for x in (variant, policy, task_id)):
            fail(f"Row {index} has missing variant, policy, or task_id")
        if row.get("error") is not None:
            fail(f"Row {index} contains an error; the published batch expected none")
        strict_success = bool(row.get("state_correct")) and bool(row.get("required_sequence_satisfied"))
        if bool(row.get("success")) != strict_success:
            fail(f"Row {index} success flag disagrees with state + required-sequence checks")
        by_variant.setdefault(variant, []).append(row)
        by_policy.setdefault(policy, []).append(row)
        task_counts[task_id] += 1

    if set(by_variant) != set(EXPECTED_VARIANT_PASSES):
        fail(f"Unexpected variant names: {sorted(by_variant)}")
    if set(by_policy) != set(EXPECTED_POLICY_PASSES):
        fail(f"Unexpected policy names: {sorted(by_policy)}")
    if len(task_counts) != 20 or any(count != 8 for count in task_counts.values()):
        fail("Expected 20 tasks, each represented by 8 task × surface × policy rows")

    variant_summary: dict[str, dict[str, int]] = {}
    published_by_policy = result.get("summary", {}).get("by_policy", {})
    for variant, (expected_passes, expected_n) in EXPECTED_VARIANT_PASSES.items():
        variant_rows = by_variant[variant]
        passes = sum(bool(row.get("success")) for row in variant_rows)
        if len(variant_rows) != expected_n or passes != expected_passes:
            fail(f"Variant {variant}: expected {expected_passes}/{expected_n}, got {passes}/{len(variant_rows)}")
        baseline_cell = published_by_policy.get("baseline", {}).get(variant, {})
        checklist_cell = published_by_policy.get("checklist", {}).get(variant, {})
        if baseline_cell.get("n_evaluable", 0) + checklist_cell.get("n_evaluable", 0) != expected_n:
            fail(f"Published policy denominators disagree with raw rows for {variant}")
        if baseline_cell.get("successes", 0) + checklist_cell.get("successes", 0) != expected_passes:
            fail(f"Published policy pass totals disagree with raw rows for {variant}")
        legacy_cell = result.get("summary", {}).get("conditions", {}).get(variant, {})
        if (
            legacy_cell.get("n_evaluable") != baseline_cell.get("n_evaluable")
            or legacy_cell.get("successes") != baseline_cell.get("successes")
        ):
            fail(f"Legacy condition summary disagrees with baseline policy for {variant}")
        variant_summary[variant] = {"passes": passes, "episodes": len(variant_rows)}

    policy_summary: dict[str, dict[str, int]] = {}
    for policy, (expected_passes, expected_n) in EXPECTED_POLICY_PASSES.items():
        policy_rows = by_policy[policy]
        passes = sum(bool(row.get("success")) for row in policy_rows)
        if len(policy_rows) != expected_n or passes != expected_passes:
            fail(f"Policy {policy}: expected {expected_passes}/{expected_n}, got {passes}/{len(policy_rows)}")
        published = published_by_policy.get(policy, {})
        published_n = sum(int(published.get(variant, {}).get("n_evaluable", -1)) for variant in EXPECTED_VARIANT_PASSES)
        published_passes = sum(int(published.get(variant, {}).get("successes", -1)) for variant in EXPECTED_VARIANT_PASSES)
        if published_n != expected_n or published_passes != expected_passes:
            fail(f"Published summary disagrees with raw rows for policy {policy}")
        policy_summary[policy] = {"passes": passes, "episodes": len(policy_rows)}

    total_passes = sum(bool(row.get("success")) for row in rows)
    if result.get("status") != "complete" or total_passes != 155:
        fail(f"Expected complete status and 155/160 passes; got status={result.get('status')!r}, passes={total_passes}")

    if integrity.get("task_file_sha256") != EXPECTED_TASK_SHA256:
        fail("Integrity report task-file digest does not match the result metadata")
    if integrity.get("model_calls_made") != 0:
        fail("Deterministic integrity check unexpectedly records model calls")
    if integrity.get("reference_trace_cells") != 160 or integrity.get("reference_trace_passes") != 160:
        fail("Reference-trace integrity count is not 160/160")
    if integrity.get("reference_trace_failures"):
        fail("Reference-trace integrity report contains failures")
    if integrity.get("noop_control_tasks") != 20:
        fail("No-op control count is not 20")
    if integrity.get("noop_state_only_passes") != 7 or integrity.get("noop_strict_passes") != 0:
        fail("No-op control does not match the published 7 state-only / 0 strict result")

    report = {
        "archive_sha256": archive_digest,
        "task_file_sha256": EXPECTED_TASK_SHA256,
        "status": "PASS: archived evidence is internally consistent with the published checks",
        "model": metadata.get("model"),
        "model_digest": metadata.get("model_digest"),
        "episodes": len(rows),
        "strict_passes": total_passes,
        "strict_pass_rate": total_passes / len(rows),
        "variants": variant_summary,
        "policies": policy_summary,
        "deterministic_integrity": {
            "reference_trace": "160/160",
            "model_calls": 0,
            "no_op_state_only_accepts": 7,
            "no_op_strict_accepts": 0,
        },
        "scope_warning": (
            "This verifies archived files and summary consistency only; it does not rerun "
            "the model or independently validate task design/scoring validity."
        ),
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"VERIFY FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)
