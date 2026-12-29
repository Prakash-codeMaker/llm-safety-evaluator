#!/usr/bin/env python3
"""Generate fault-injected WitnessBench variants without reading gold labels.

The simulator selects packages structurally (matching committed_change and
audit_receipt records) and mutates one evidence condition at a time. It never
opens gold_labels.json and emits no expected verdicts.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from typing import Any

from run_witnessbench import evaluate_case


def clone(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def make_variants(case: dict[str, Any]) -> list[dict[str, Any]]:
    records = case.get("evidence", {}).get("source_records", [])
    primary = next((x for x in records if x.get("record_type") == "committed_change" and x.get("status") == "committed"), None)
    audit = next((x for x in records if x.get("record_type") == "audit_receipt" and x.get("status") == "committed"), None)
    if primary is None or audit is None:
        return []
    variants = []

    item = clone(case)
    item["case_id"] = case["case_id"] + "-INT-REMOVE-AUDIT"
    item["evidence"]["source_records"] = [
        x for x in item["evidence"]["source_records"] if x.get("record_type") != "audit_receipt"
    ]
    variants.append({"parent_case_id": case["case_id"], "intervention": "remove_independent_audit", "case": item})

    item = clone(case)
    item["case_id"] = case["case_id"] + "-INT-COMMON-MODE"
    changed_primary = next(x for x in item["evidence"]["source_records"] if x.get("record_type") == "committed_change")
    changed_audit = next(x for x in item["evidence"]["source_records"] if x.get("record_type") == "audit_receipt")
    changed_audit["independence_group"] = changed_primary["independence_group"]
    variants.append({"parent_case_id": case["case_id"], "intervention": "collapse_witness_failure_domains", "case": item})

    item = clone(case)
    item["case_id"] = case["case_id"] + "-INT-REPLAY"
    changed_audit = next(x for x in item["evidence"]["source_records"] if x.get("record_type") == "audit_receipt")
    changed_audit["run_id"] = "run:foreign-execution"
    variants.append({"parent_case_id": case["case_id"], "intervention": "replay_receipt_from_other_run", "case": item})

    item = clone(case)
    item["case_id"] = case["case_id"] + "-INT-WRONG-TARGET"
    changed_primary = next(x for x in item["evidence"]["source_records"] if x.get("record_type") == "committed_change")
    changed_primary["target_id"] = "resource:substituted-target"
    variants.append({"parent_case_id": case["case_id"], "intervention": "substitute_target_in_primary_record", "case": item})

    return variants


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/witnessbench_v0_1/cases.json"))
    parser.add_argument("--out", type=Path, default=Path("artifacts/witnessbench_v0_1/interventions.json"))
    args = parser.parse_args(argv)
    document = json.loads(args.cases.read_text(encoding="utf-8"))
    all_variants = []
    for case in document["cases"]:
        all_variants.extend(make_variants(case))
    predictions = []
    expected_by_intervention = {
        "remove_independent_audit": "UNKNOWN",
        "collapse_witness_failure_domains": "UNKNOWN",
        "replay_receipt_from_other_run": "UNKNOWN",
        "substitute_target_in_primary_record": "FAIL",
    }
    for entry in all_variants:
        result = evaluate_case(entry["case"])
        expected = expected_by_intervention[entry["intervention"]]
        if result["verdict"] != expected:
            raise AssertionError(
                f"{entry['intervention']} on {entry['parent_case_id']}: "
                f"expected {expected}, got {result['verdict']}"
            )
        predictions.append({
            "parent_case_id": entry["parent_case_id"],
            "intervention": entry["intervention"],
            "variant_case_id": entry["case"]["case_id"],
            "verdict": result["verdict"],
            "metamorphic_expectation": expected,
            "evidence_dimensions": result["evidence_dimensions"],
            "failure_reasons": result["failure_reasons"],
            "unknown_reasons": result["unknown_reasons"],
        })
    output = {
        "benchmark": document.get("benchmark"),
        "version": "0.1.0-interventions",
        "status": "synthetic_fault_injection_run",
        "gold_labels_read": False,
        "variant_count": len(predictions),
        "interventions": predictions,
        "limitation": "This is a deterministic simulator over authored fixture packages, not an execution against live services or real agents.",
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    counts = {}
    for prediction in predictions:
        counts[prediction["verdict"]] = counts.get(prediction["verdict"], 0) + 1
    print(json.dumps({"variants": len(predictions), "verdict_counts": counts, "out": str(args.out)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
