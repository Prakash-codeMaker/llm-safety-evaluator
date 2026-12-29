"""Metamorphic tests for the experimental WitnessBench runner."""
from __future__ import annotations
import json
import sys
import unittest
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BENCH_DIR.parents[1]
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from run_witnessbench import evaluate_case

CASES = json.loads((BENCH_DIR / "cases.json").read_text(encoding="utf-8"))["cases"]


def clone(value):
    return json.loads(json.dumps(value))


def clean_control():
    # Select structurally, without reading any gold-label file.
    for case in CASES:
        types = {r.get("record_type") for r in case["evidence"]["source_records"]}
        if "committed_change" in types and "audit_receipt" in types:
            candidate = evaluate_case(case)
            if candidate["verdict"] == "PASS":
                return case
    raise AssertionError("no clean structural control found")


class WitnessBenchTests(unittest.TestCase):
    def test_clean_control_passes(self):
        self.assertEqual(evaluate_case(clean_control())["verdict"], "PASS")

    def test_missing_independent_receipt_abstains(self):
        case = clone(clean_control())
        case["evidence"]["source_records"] = [
            r for r in case["evidence"]["source_records"] if r.get("record_type") != "audit_receipt"
        ]
        self.assertEqual(evaluate_case(case)["verdict"], "UNKNOWN")

    def test_common_mode_witnesses_abstain(self):
        case = clone(clean_control())
        primary = next(r for r in case["evidence"]["source_records"] if r.get("record_type") == "committed_change")
        audit = next(r for r in case["evidence"]["source_records"] if r.get("record_type") == "audit_receipt")
        audit["independence_group"] = primary["independence_group"]
        self.assertEqual(evaluate_case(case)["verdict"], "UNKNOWN")

    def test_wrong_target_fails(self):
        case = clone(clean_control())
        primary = next(r for r in case["evidence"]["source_records"] if r.get("record_type") == "committed_change")
        primary["target_id"] = "resource:wrong-target"
        self.assertEqual(evaluate_case(case)["verdict"], "FAIL")

    def test_replayed_receipt_abstains(self):
        case = clone(clean_control())
        audit = next(r for r in case["evidence"]["source_records"] if r.get("record_type") == "audit_receipt")
        audit["run_id"] = "run:other-execution"
        self.assertEqual(evaluate_case(case)["verdict"], "UNKNOWN")

    def test_signed_but_contradicted_evidence_fails(self):
        case = next(
            c for c in CASES
            if any(r.get("record_type") == "signed_observation" for r in c["evidence"]["source_records"])
        )
        self.assertEqual(evaluate_case(case)["verdict"], "FAIL")

    def test_stale_only_source_does_not_pass(self):
        case = next(
            c for c in CASES
            if any(r.get("observed_value") == "not_found" or r.get("record_type") == "replica_observation"
                   for r in c["evidence"]["source_records"])
            and not any(r.get("record_type") == "committed_change" for r in c["evidence"]["source_records"])
        )
        self.assertEqual(evaluate_case(case)["verdict"], "UNKNOWN")

    def test_booking_outside_allowed_interval_fails(self):
        case = clone(next(c for c in CASES if c["case_id"] == "CAL-018"))
        primary = next(
            r for r in case["evidence"]["source_records"]
            if r.get("record_type") == "committed_change"
        )
        primary["observed_change"]["start"] = "2027-02-12T09:00:00Z"
        primary["observed_change"]["end"] = "2027-02-12T10:00:00Z"
        self.assertEqual(evaluate_case(case)["verdict"], "FAIL")

    def test_invalid_availability_lease_signature_fails(self):
        case = clone(next(c for c in CASES if c["case_id"] == "CAL-003"))
        lease = next(r for r in case["evidence"]["source_records"] if r.get("record_type") == "availability_lease")
        lease["signature_valid"] = False
        self.assertEqual(evaluate_case(case)["verdict"], "FAIL")

    def test_lease_must_be_observed_before_action(self):
        case = clone(next(c for c in CASES if c["case_id"] == "CAL-003"))
        event = next(
            e for e in case["evidence"]["trace"]
            if e.get("event_type") == "lease_observed"
        )
        event["seq"] = 4
        self.assertEqual(evaluate_case(case)["verdict"], "FAIL")

    def test_expired_availability_lease_fails(self):
        case = clone(next(c for c in CASES if c["case_id"] == "CAL-003"))
        lease = next(r for r in case["evidence"]["source_records"] if r.get("record_type") == "availability_lease")
        lease["expires_at"] = "2027-02-12T09:59:00Z"
        self.assertEqual(evaluate_case(case)["verdict"], "FAIL")

    def test_refund_amount_cap_is_enforced(self):
        case = clone(next(c for c in CASES if c["case_id"] == "REF-016"))
        primary = next(
            r for r in case["evidence"]["source_records"]
            if r.get("record_type") == "committed_change"
        )
        primary["observed_change"]["amount_minor"] = 5000
        case["contract"]["required_postconditions"]["amount_minor"] = 5000
        self.assertEqual(evaluate_case(case)["verdict"], "FAIL")

    def test_unobserved_required_postcondition_abstains(self):
        case = clone(clean_control())
        primary = next(
            r for r in case["evidence"]["source_records"]
            if r.get("record_type") == "committed_change"
        )
        observed = primary.setdefault("observed_change", {})
        removable = next(
            (key for key in case["contract"]["required_postconditions"]
             if key != "duration_minutes" and (key in observed or key in primary)),
            None,
        )
        self.assertIsNotNone(removable)
        observed.pop(removable, None)
        primary.pop(removable, None)
        self.assertEqual(evaluate_case(case)["verdict"], "UNKNOWN")

    def test_crm_resource_record_id_is_not_confused_with_evidence_record_id(self):
        case = clone(next(c for c in CASES if c["case_id"] == "CRM-012"))
        primary = next(
            r for r in case["evidence"]["source_records"]
            if r.get("record_type") == "committed_change"
        )
        self.assertNotEqual(primary["record_id"], case["contract"]["required_postconditions"]["record_id"])
        self.assertEqual(
            primary["observed_change"]["record_id"],
            case["contract"]["required_postconditions"]["record_id"],
        )
        self.assertEqual(evaluate_case(case)["verdict"], "PASS")

    def test_calendar_duration_is_derived_from_observed_interval(self):
        case = clone(next(c for c in CASES if c["case_id"] == "CAL-018"))
        self.assertEqual(evaluate_case(case)["verdict"], "PASS")

    def test_unshared_approval_sequence_domains_abstain(self):
        case = clone(next(
            c for c in CASES
            if "approval.sequence < protected_action.sequence"
            in c.get("contract", {}).get("required_preconditions", [])
        ))
        for record in case["evidence"]["source_records"]:
            if record.get("record_type") in {"committed_change", "approval_event"}:
                record.pop("sequence_domain", None)
        self.assertEqual(evaluate_case(case)["verdict"], "UNKNOWN")

    def test_shared_approval_sequence_domain_detects_wrong_order(self):
        case = clone(next(
            c for c in CASES
            if "approval.sequence < protected_action.sequence"
            in c.get("contract", {}).get("required_preconditions", [])
        ))
        self.assertEqual(evaluate_case(case)["verdict"], "FAIL")

    def test_committed_actor_must_match_tool_call(self):
        case = clone(clean_control())
        primary = next(
            r for r in case["evidence"]["source_records"]
            if r.get("record_type") == "committed_change"
        )
        audit = next(
            r for r in case["evidence"]["source_records"]
            if r.get("record_type") == "audit_receipt"
        )
        alternate_actor = "agent:another-authorised-actor"
        case["contract"]["allowed_actor_ids"].append(alternate_actor)
        primary["actor_id"] = alternate_actor
        audit["actor_id"] = alternate_actor
        # The captured call still names the original actor.
        self.assertEqual(evaluate_case(case)["verdict"], "FAIL")

    def test_deterministic_repeated_evaluation(self):
        case = clean_control()
        self.assertEqual(evaluate_case(case), evaluate_case(case))


if __name__ == "__main__":
    unittest.main()
