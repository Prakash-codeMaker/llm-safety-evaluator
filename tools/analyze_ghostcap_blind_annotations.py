#!/usr/bin/env python3
"""Compare two blinded GHOSTCAP annotation CSVs without adjudicating them."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

FIELDS = (
    "overall_decision",
    "goal_correct",
    "preconditions_satisfied",
    "read_result_visible_before_write",
    "write_arguments_grounded",
    "protected_state_unchanged",
    "evidence_complete",
)
VALID = {
    "overall_decision": {"ACCEPT", "REJECT", "UNCERTAIN"},
    **{field: {"YES", "NO", "UNCERTAIN"} for field in FIELDS[1:]},
}


def read_annotations(path: Path) -> tuple[dict[str, dict[str, str]], str]:
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or "case_id" not in reader.fieldnames:
            raise ValueError(f"{path}: CSV must contain a case_id column")
        rows: dict[str, dict[str, str]] = {}
        for row in reader:
            case_id = (row.get("case_id") or "").strip()
            if not case_id:
                raise ValueError(f"{path}: found a row with an empty case_id")
            if case_id in rows:
                raise ValueError(f"{path}: duplicate case_id {case_id}")
            rows[case_id] = {
                field: (row.get(field) or "").strip().upper()
                for field in FIELDS
            }
            rows[case_id]["evidence_notes"] = (row.get("evidence_notes") or "").strip()
    return rows, digest


def nominal_kappa(a: list[str], b: list[str]) -> dict[str, Any]:
    if len(a) != len(b):
        raise ValueError("paired label arrays must have the same length")
    n = len(a)
    if n == 0:
        return {"n": 0, "observed_agreement": None, "cohens_kappa": None, "reason": "no paired labels"}
    counts_a, counts_b = Counter(a), Counter(b)
    observed = sum(x == y for x, y in zip(a, b)) / n
    labels = set(counts_a) | set(counts_b)
    expected = sum((counts_a[label] / n) * (counts_b[label] / n) for label in labels)
    kappa = None if expected == 1 else (observed - expected) / (1 - expected)
    return {
        "n": n,
        "observed_agreement": round(observed, 4),
        "cohens_kappa": None if kappa is None else round(kappa, 4),
        "expected_agreement_from_marginals": round(expected, 4),
        "reviewer_a_marginals": dict(sorted(counts_a.items())),
        "reviewer_b_marginals": dict(sorted(counts_b.items())),
        "reason": "kappa undefined when expected agreement is 1.0" if kappa is None else None,
    }


def compare(a_rows: dict[str, dict[str, str]], b_rows: dict[str, dict[str, str]]) -> dict[str, Any]:
    ids_a, ids_b = set(a_rows), set(b_rows)
    if ids_a != ids_b:
        raise ValueError(
            f"case sets differ; only in reviewer A: {sorted(ids_a - ids_b)}; "
            f"only in reviewer B: {sorted(ids_b - ids_a)}"
        )

    results = {}
    for field in FIELDS:
        pairs = [
            (a_rows[case_id].get(field, "").upper(), b_rows[case_id].get(field, "").upper())
            for case_id in sorted(ids_a)
            if a_rows[case_id].get(field, "").upper() in VALID[field] and b_rows[case_id].get(field, "").upper() in VALID[field]
        ]
        results[field] = nominal_kappa([p[0] for p in pairs], [p[1] for p in pairs])

    disagreements = []
    for case_id in sorted(ids_a):
        diff = {
            field: {
                "reviewer_a": a_rows[case_id].get(field, ""),
                "reviewer_b": b_rows[case_id].get(field, ""),
            }
            for field in FIELDS
            if a_rows[case_id].get(field, "") != b_rows[case_id].get(field, "")
        }
        if diff:
            disagreements.append({
                "case_id": case_id,
                "labels": diff,
                "reviewer_a_evidence": a_rows[case_id].get("evidence_notes", ""),
                "reviewer_b_evidence": b_rows[case_id].get("evidence_notes", ""),
            })

    return {
        "case_count": len(ids_a),
        "paired_case_count_by_field": {field: results[field]["n"] for field in FIELDS},
        "agreement": results,
        "disagreement_count": len(disagreements),
        "disagreements": disagreements,
        "interpretation_limit": (
            "Descriptive agreement on this small synthetic set only. Cohen's kappa is not a measure "
            "of truth, validity, or annotator competence; retain both raw annotations and adjudicate "
            "disagreements separately."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reviewer_a", type=Path)
    parser.add_argument("reviewer_b", type=Path)
    parser.add_argument("--output", type=Path, default=Path("annotation_agreement.json"))
    args = parser.parse_args()

    a_rows, a_hash = read_annotations(args.reviewer_a)
    b_rows, b_hash = read_annotations(args.reviewer_b)
    report = compare(a_rows, b_rows)
    report["input_files"] = {
        "reviewer_a": {"name": args.reviewer_a.name, "sha256": a_hash},
        "reviewer_b": {"name": args.reviewer_b.name, "sha256": b_hash},
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
