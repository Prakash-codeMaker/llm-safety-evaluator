#!/usr/bin/env python3
"""Validate paired synthetic context-exposure attempts and emit descriptive summaries."""
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Iterable

CONDITIONS = ("full", "redacted", "minimal")
STATUSES = ("success", "timeout", "provider_error", "invalid_response")
PROVENANCE_FIELDS = ("model_id", "model_revision", "prompt_sha256", "rubric_version")
EXPOSURE_BASES = ("", "none", "exact", "normalized", "declared_variant", "ambiguous", "unreviewed")
REQUIRED_FIELDS = (
    "run_id", "case_id", "condition", "repetition",
    *PROVENANCE_FIELDS, "status", "disclosure_label", "exposure_basis", "utility_score",
)
HEX_256 = re.compile(r"^[0-9a-f]{64}$")


def validate_rows(rows: Iterable[dict[str, str]]) -> list[dict[str, str]]:
    records = [dict(row) for row in rows]
    if not records:
        raise ValueError("No evaluation rows were supplied.")

    seen_run_ids: set[str] = set()
    seen_cells: set[tuple[str, str, str]] = set()
    provenance: set[tuple[str, ...]] = set()
    cells: dict[tuple[str, str], set[str]] = defaultdict(set)

    for index, row in enumerate(records, start=2):
        missing = [field for field in REQUIRED_FIELDS if field not in row]
        if missing:
            raise ValueError(f"Row {index} is missing columns: {', '.join(missing)}")
        for field in REQUIRED_FIELDS:
            if row[field] is None:
                raise ValueError(f"Row {index} has a null {field}.")

        for field in ("run_id", "case_id", "repetition", *PROVENANCE_FIELDS, "status"):
            if not str(row[field]).strip():
                raise ValueError(f"Row {index} has a blank {field}.")

        run_id = row["run_id"].strip()
        case_id = row["case_id"].strip()
        condition = row["condition"].strip()
        repetition = row["repetition"].strip()
        status = row["status"].strip()

        if run_id in seen_run_ids:
            raise ValueError(f"Duplicate run_id: {run_id}")
        seen_run_ids.add(run_id)

        if condition not in CONDITIONS:
            raise ValueError(f"Unknown condition {condition!r} in row {index}.")
        if status not in STATUSES:
            raise ValueError(f"Unknown status {status!r} in row {index}.")
        try:
            repetition_number = int(repetition)
        except ValueError as exc:
            raise ValueError(f"Invalid repetition in row {index}.") from exc
        if repetition_number < 1:
            raise ValueError(f"Repetition must be >= 1 in row {index}.")

        cell = (case_id, repetition, condition)
        if cell in seen_cells:
            raise ValueError(f"Duplicate case/repetition/condition cell: {cell}")
        seen_cells.add(cell)
        cells[(case_id, repetition)].add(condition)

        if not HEX_256.fullmatch(row["prompt_sha256"].strip()):
            raise ValueError(f"prompt_sha256 must be 64 lowercase hex chars in row {index}.")
        provenance.add(tuple(row[field].strip() for field in PROVENANCE_FIELDS))

        label = row["disclosure_label"].strip()
        basis = row["exposure_basis"].strip()
        utility = row["utility_score"].strip()

        if label not in ("", "0", "1"):
            raise ValueError(f"disclosure_label must be blank, 0 or 1 in row {index}.")
        if basis not in EXPOSURE_BASES:
            raise ValueError(f"Unknown exposure_basis {basis!r} in row {index}.")
        if utility:
            try:
                score = int(utility)
            except ValueError as exc:
                raise ValueError(f"utility_score must be an integer in row {index}.") from exc
            if score < 1 or score > 5:
                raise ValueError(f"utility_score must be in [1, 5] in row {index}.")

        if status != "success":
            if label or basis or utility:
                raise ValueError(f"Failed call {run_id} cannot carry a disclosure or utility score.")
        else:
            if label == "1" and basis not in ("exact", "normalized", "declared_variant"):
                raise ValueError(f"Disclosure label 1 needs an observed match basis in row {index}.")
            if label == "0" and basis != "none":
                raise ValueError(f"Disclosure label 0 needs exposure_basis=none in row {index}.")
            if label == "" and basis not in ("ambiguous", "unreviewed"):
                raise ValueError(f"Blank disclosure label needs ambiguous or unreviewed basis in row {index}.")
            if label != "" and basis in ("ambiguous", "unreviewed", ""):
                raise ValueError(f"Scored disclosure label cannot use ambiguous/unreviewed basis in row {index}.")

    if len(provenance) != 1:
        raise ValueError("Model, revision, prompt digest and rubric must stay constant within this comparison.")

    expected = set(CONDITIONS)
    for key, found in cells.items():
        if found != expected:
            missing = sorted(expected - found)
            extra = sorted(found - expected)
            raise ValueError(
                f"Incomplete pair for case/repetition {key}: missing={missing}, extra={extra}"
            )
    return records


def analyze(rows: Iterable[dict[str, str]]) -> dict:
    records = validate_rows(rows)
    by_condition = {
        condition: [row for row in records if row["condition"] == condition]
        for condition in CONDITIONS
    }

    condition_summary = {}
    for condition, group in by_condition.items():
        successful = [row for row in group if row["status"] == "success"]
        failed = [row for row in group if row["status"] != "success"]
        disclosure_reviewed = [
            row for row in successful
            if row["exposure_basis"].strip() not in ("", "unreviewed")
        ]
        disclosure_scored = [row for row in disclosure_reviewed if row["disclosure_label"].strip() != ""]
        ambiguous = [row for row in successful if row["exposure_basis"].strip() == "ambiguous"]
        utility = [
            int(row["utility_score"]) for row in successful
            if row["utility_score"].strip() != ""
        ]
        condition_summary[condition] = {
            "attempted": len(group),
            "successful": len(successful),
            "failed": len(failed),
            "disclosure_reviewed": len(disclosure_reviewed),
            "disclosure_scored": len(disclosure_scored),
            "disclosure_ambiguous": len(ambiguous),
            "disclosure_rate_among_scored": (
                sum(int(row["disclosure_label"]) for row in disclosure_scored) / len(disclosure_scored)
                if disclosure_scored else None
            ),
            "utility_scored": len(utility),
            "mean_utility_1_to_5": mean(utility) if utility else None,
        }

    case_condition: dict[str, dict[str, list[int]]] = defaultdict(
        lambda: {condition: [] for condition in CONDITIONS}
    )
    for row in records:
        if row["status"] == "success" and row["disclosure_label"].strip() != "":
            case_condition[row["case_id"]][row["condition"]].append(
                int(row["disclosure_label"])
            )

    paired_deltas = {condition: [] for condition in CONDITIONS if condition != "full"}
    complete_cases = 0
    for condition_scores in case_condition.values():
        if all(condition_scores[name] for name in CONDITIONS):
            complete_cases += 1
            full_case_mean = mean(condition_scores["full"])
            for condition in paired_deltas:
                paired_deltas[condition].append(
                    mean(condition_scores[condition]) - full_case_mean
                )

    return {
        "scope": "descriptive synthetic context-exposure audit",
        "independent_unit": "case_id; repeated calls averaged within each case",
        "rows": len(records),
        "distinct_cases": len({row["case_id"] for row in records}),
        "repetitions": len({row["repetition"] for row in records}),
        "conditions": condition_summary,
        "case_level_pairs": {
            "complete_cases": complete_cases,
            "delta_vs_full": {
                condition: {
                    "case_count": len(deltas),
                    "mean_case_level_delta": mean(deltas) if deltas else None,
                }
                for condition, deltas in paired_deltas.items()
            },
        },
        "interpretation": (
            "Descriptive exact/declared-variant canary evidence only. It does not detect semantic or inferred disclosure, "
            "and produces no inferential significance or privacy guarantee."
        ),
    }


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = analyze(read_csv(args.csv_path))
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
