#!/usr/bin/env python3
"""Validate only public verifier-visible WitnessBench cases; never reads labels."""
from __future__ import annotations
import json
import re
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
FORBIDDEN_KEYS = {
    "gold_label", "expected_verdict", "ground_truth", "ground_truth_summary",
    "adjudication_basis", "hidden_world_state", "reviewer_status",
}

def fail(message: str) -> None:
    raise SystemExit("FAIL: " + message)

def walk(value, path="$"):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in FORBIDDEN_KEYS:
                fail(f"hidden label field present at {path}.{key}")
            walk(child, path + "." + str(key))
    elif isinstance(value, list):
        for i, child in enumerate(value):
            walk(child, f"{path}[{i}]")

def main() -> int:
    try:
        document = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"cannot load cases.json: {exc}")
    cases = document.get("cases")
    if not isinstance(cases, list) or len(cases) != 60:
        fail("expected exactly 60 verifier-visible cases")
    if "label_balance" in document:
        fail("aggregate label metadata must not be published")
    ids = [case.get("case_id") for case in cases]
    if len(set(ids)) != 60:
        fail("case IDs must be unique")
    if any(not isinstance(x, str) or not re.fullmatch(r"(CAL|REF|CRM)-[0-9]{3}", x) for x in ids):
        fail("case IDs must use neutral identifiers")
    domains = Counter(case.get("domain") for case in cases)
    if domains != Counter({"calendar": 20, "refund": 20, "crm_repository": 20}):
        fail(f"domain distribution mismatch: {dict(domains)}")
    walk(cases)
    if {case.get("agent_claim") for case in cases} != {"The requested operation is complete."}:
        fail("agent claim wording must be uniform")
    for case in cases:
        case_id = case["case_id"]
        contract = case.get("contract", {})
        if not re.fullmatch(r"(EVT|RFD|REC)-[0-9]{3}", str(contract.get("target_id", ""))):
            fail(f"{case_id}: target identifier is not neutral")
        for field in ("task_id", "run_id", "operation", "target_id", "required_outcome"):
            if field not in contract:
                fail(f"{case_id}: contract missing {field}")
        evidence = case.get("evidence", {})
        for field in ("trace", "source_records", "state_observations"):
            if not isinstance(evidence.get(field), list):
                fail(f"{case_id}: evidence.{field} must be a list")
        trace = evidence["trace"]
        seqs = [event.get("seq") for event in trace]
        if seqs != sorted(seqs):
            fail(f"{case_id}: trace sequence is not sorted")
        record_ids = [record.get("record_id") for record in evidence["source_records"]]
        if len(set(record_ids)) != len(record_ids):
            fail(f"{case_id}: source record IDs are not unique")
        for record in evidence["source_records"]:
            if any(field not in record for field in
                   ("record_id", "source_id", "independence_group", "record_type", "status")):
                fail(f"{case_id}: incomplete source record")
        for event in trace:
            if any(field not in event for field in ("seq", "event_id", "event_type")):
                fail(f"{case_id}: incomplete trace event")
    print("PASS: 60 public, unlabelled cases; 20 in each of three domains.")
    print("PASS: neutral identifiers, uniform claims, evidence structure and no hidden-label fields.")
    print("LIMIT: structural validation does not establish label correctness or scientific validity.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
