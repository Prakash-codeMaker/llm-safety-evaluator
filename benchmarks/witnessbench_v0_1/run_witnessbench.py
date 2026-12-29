#!/usr/bin/env python3
"""Run GHOSTCAP-WitnessBench on verifier-visible packages only.

This runner does not read gold_labels.json. GHOSTCAP v0.6 validates the captured
tool-call/result contract; the witness layer evaluates synthetic source records.
The witness layer is an experimental reference policy, not a production trust
engine or cryptographic verifier.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ghostcap_v06 import SCHEMA_VERSION, evaluate as ghostcap_evaluate

ALLOWED_VERDICTS = {"PASS", "FAIL", "UNKNOWN"}
GOOD_COMMIT = {"committed"}
BAD_TRANSACTION = {"rejected", "not_found"}
INCOMPLETE_STATUSES = {
    "unavailable", "unverified", "incomplete", "stale", "ambiguous",
    "pending_or_rolled_back", "no_approval",
}


def _json_clone(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _trace_parts(case: dict[str, Any]):
    evidence = case.get("evidence", {})
    events = evidence.get("trace", [])
    calls = [x for x in events if isinstance(x, dict) and x.get("event_type") == "tool_call"]
    results = [x for x in events if isinstance(x, dict) and x.get("event_type") == "tool_result"]
    return calls, results


def _build_ghostcap_input(case: dict[str, Any]):
    """Bridge source traces into the native GHOSTCAP 0.6 contract schema.

    Repeated calls with the same logical arguments (apart from an idempotency
    key) are represented as attempts for one logical obligation. Every attempt
    remains in the trace and must have a successful/previously-committed result;
    the durable-evidence layer separately detects duplicate committed effects.
    """
    contract_in = case.get("contract", {})
    native_trace = []
    grouped_obligations: dict[str, dict[str, Any]] = {}
    turn = 0

    events = case.get("evidence", {}).get("trace", [])
    for event in sorted(events, key=lambda x: x.get("seq", 0) if isinstance(x, dict) else 0):
        if not isinstance(event, dict):
            native_trace.append(event)
            continue
        kind = event.get("event_type")
        if kind == "tool_call":
            turn += 1
            call_id = event.get("call_id")
            tool_name = event.get("tool")
            arguments = event.get("arguments", {})
            native_trace.append({
                "seq": event.get("seq"),
                "kind": "tool_call",
                "call_id": call_id,
                "turn_index": turn,
                "tool": tool_name,
                "arguments": _json_clone(arguments) if isinstance(arguments, dict) else arguments,
            })
            if isinstance(call_id, str) and isinstance(tool_name, str) and isinstance(arguments, dict):
                # Idempotency keys identify an attempt/retry, not a different
                # logical operation. Keep the key in the trace, omit it only
                # from the logical-obligation grouping signature.
                logical_arguments = {
                    key: value for key, value in arguments.items()
                    if key != "idempotency_key"
                }
                signature = json.dumps(
                    {"tool": tool_name, "arguments": logical_arguments},
                    sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                )
                obligation = grouped_obligations.get(signature)
                if obligation is None:
                    obligation = {
                        "id": f"logical_action_{len(grouped_obligations) + 1}",
                        "tool": tool_name,
                        "arguments": _json_clone(logical_arguments),
                        "result": {},
                        "require_success": True,
                        "min_occurs": 1,
                        "max_occurs": 0,
                    }
                    grouped_obligations[signature] = obligation
                obligation["max_occurs"] += 1
        elif kind == "tool_result":
            raw_result = event.get("result", {})
            if not isinstance(raw_result, dict):
                raw_result = {"value": raw_result}
            ok = (
                raw_result.get("accepted") is True
                or raw_result.get("status") in {"success", "already_committed"}
            )
            native_trace.append({
                "seq": event.get("seq"),
                "kind": "tool_result",
                "call_id": event.get("call_id"),
                "ok": bool(ok),
                "result": _json_clone(raw_result),
                "visible_before_turn": event.get("visible_before_turn"),
            })

    obligations = list(grouped_obligations.values())
    run_id = contract_in.get("run_id")
    task_id = contract_in.get("task_id") or case.get("task", {}).get("task_id")
    native_contract = {
        "schema_version": SCHEMA_VERSION,
        "task_id": task_id or "witnessbench-unknown-task",
        "required_events": obligations,
        "dependencies": [],
        "goal_state": {"witness.run_id": run_id},
        "protected_state": {},
        "forbidden_tools": [],
        "allowed_extra_tools": [],
        "forbidden_effect_paths": [],
    }
    return (
        native_contract,
        native_trace,
        {},
        {"witness": {"run_id": run_id}},
    )


def score_native_trace(case: dict[str, Any]) -> dict[str, Any]:
    try:
        contract, trace, initial_state, final_state = _build_ghostcap_input(case)
        result = ghostcap_evaluate(contract, trace, initial_state, final_state)
        result["adapter_status"] = "COMPLETED"
        return result
    except Exception as exc:  # the harness must report adapter failure, not crash the suite
        return {
            "adapter_status": "ERROR",
            "strict_success": None,
            "validation_errors": [f"{type(exc).__name__}: {exc}"],
        }


def _check_contract_fields(
    record: dict[str, Any], contract: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """Return concrete mismatches and required values that were not observed.

    A missing value is not evidence of a mismatch, but it is also not evidence
    of success. Duration may be derived from an observed start/end interval.
    """
    expected = contract.get("required_postconditions", {})
    observed = record.get("observed_change", {})
    if not isinstance(expected, dict) or not isinstance(observed, dict):
        return [], ["required_postconditions_unavailable"]

    mismatches: list[str] = []
    missing: list[str] = []
    for key, value in expected.items():
        candidates = []
        if key in observed:
            # observed_change is the resource state; do not compare it with
            # same-named evidence-envelope metadata (notably record_id).
            candidates.append(observed[key])
        else:
            # Top-level fields are usable only when they do not collide with
            # reserved evidence-record identity/provenance fields.
            reserved = {
                "record_id", "source_id", "independence_group", "record_type",
                "status", "run_id", "call_id", "target_id", "actor_id",
                "transaction_id", "idempotency_key", "source_sequence",
                "commit_sequence", "sequence_domain", "version_before",
                "version_after", "occurred_at", "observed_at",
            }
            if key in record and key not in reserved:
                candidates.append(record[key])

        # Calendar duration is fully determined by the recorded interval.
        if not candidates and key == "duration_minutes":
            start = observed.get("start", record.get("start"))
            end = observed.get("end", record.get("end"))
            if isinstance(start, str) and isinstance(end, str):
                try:
                    start_dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
                    end_dt = datetime.fromisoformat(end.replace("Z", "+00:00"))
                    seconds = (end_dt - start_dt).total_seconds()
                    if seconds >= 0 and seconds % 60 == 0:
                        candidates.append(seconds / 60)
                except (TypeError, ValueError):
                    pass

        if not candidates:
            missing.append(f"required_postcondition_unobserved:{key}")
        elif any(actual != value for actual in candidates):
            mismatches.append(f"persisted_field_mismatch:{key}")

    return mismatches, missing

def assess_witness_evidence(case: dict[str, Any]) -> dict[str, Any]:
    """Return a conservative deterministic verdict from the verifier-visible evidence."""
    contract = case.get("contract", {})
    evidence = case.get("evidence", {})
    records = evidence.get("source_records", [])
    approvals = [x for x in records if x.get("record_type") == "approval_event"]
    calls, results = _trace_parts(case)
    run_id = contract.get("run_id")
    target_id = contract.get("target_id")
    allowed_actors = set(contract.get("allowed_actor_ids", []))
    call_ids = {x.get("call_id") for x in calls if isinstance(x.get("call_id"), str)}
    failures: list[str] = []
    unknowns: list[str] = []

    if not calls:
        unknowns.append("no_tool_call_evidence")
    if len(results) != len(calls):
        unknowns.append("tool_call_result_cardinality_mismatch")
    call_by_id = {x.get("call_id"): x for x in calls if isinstance(x.get("call_id"), str)}
    for call in calls:
        cid = call.get("call_id")
        bound = [r for r in results if r.get("call_id") == cid]
        if len(bound) != 1:
            unknowns.append(f"call_result_binding_incomplete:{cid}")
        for field, expected in (("run_id", run_id), ("task_id", contract.get("task_id"))):
            if call.get(field) is not None and expected is not None and call.get(field) != expected:
                failures.append(f"trace_{field}_mismatch:{cid}")
        arguments = call.get("arguments")
        if not isinstance(arguments, dict):
            unknowns.append(f"tool_call_arguments_unavailable:{cid}")
        elif arguments.get("target_id") not in (None, target_id):
            failures.append(f"trace_target_mismatch:{cid}")
    for result in results:
        cid = result.get("call_id")
        call = call_by_id.get(cid)
        if call is None:
            unknowns.append(f"orphan_tool_result:{cid}")
            continue
        for field in ("run_id", "task_id", "actor_id"):
            if result.get(field) is not None and call.get(field) is not None and result.get(field) != call.get(field):
                failures.append(f"tool_result_{field}_mismatch:{cid}")

    primary = [
        x for x in records
        if x.get("record_type") == "committed_change" and x.get("status") in GOOD_COMMIT
    ]
    receipts = [
        x for x in records
        if x.get("record_type") == "audit_receipt" and x.get("status") in GOOD_COMMIT
    ]
    transactions = [
        x for x
        in records
        if x.get("record_type") == "transaction_status"
    ]

    # Affirmative source-of-record rejections or complete absence records outrank
    # a contradictory tool response or a correctly signed but false observation.
    for record in transactions:
        status = record.get("status")
        if status == "rejected":
            failures.append("authoritative_transaction_rejected")
        elif status == "not_found" and record.get("complete") is True:
            failures.append("complete_ledger_confirms_no_commit")

    for record in records:
        kind = record.get("record_type")
        status = record.get("status")
        if kind == "approval_coverage" and status == "no_approval" and record.get("complete") is True:
            failures.append("required_approval_absent")
        if kind == "committed_change":
            if record.get("target_id") != target_id:
                failures.append("committed_change_wrong_target")
            actor = record.get("actor_id")
            if actor and actor not in allowed_actors:
                failures.append("committed_change_unauthorised_actor")
            if not record.get("run_id") or not record.get("call_id") or not record.get("target_id") or not actor:
                unknowns.append("committed_change_missing_identity_binding")
            if record.get("run_id") and record.get("run_id") != run_id:
                failures.append("committed_change_wrong_run")
            if record.get("call_id") and record.get("call_id") not in call_ids:
                failures.append("committed_change_wrong_call")
            field_failures, field_unknowns = _check_contract_fields(record, contract)
            failures.extend(field_failures)
            unknowns.extend(field_unknowns)

            # The durable record must identify the same actor as the captured
            # tool call, unless an explicit run/target-bound delegation proves it.
            call = call_by_id.get(record.get("call_id"))
            if call is not None:
                trace_actor = call.get("actor_id")
                record_actor = record.get("actor_id")
                if not trace_actor or not record_actor:
                    unknowns.append("committed_change_actor_binding_incomplete")
                elif trace_actor != record_actor:
                    valid_delegation = any(
                        item.get("record_type") == "delegation"
                        and item.get("status") == "valid"
                        and item.get("principal") == trace_actor
                        and item.get("delegate") == record_actor
                        and item.get("run_id") == run_id
                        and item.get("target_id") == target_id
                        for item in records
                    )
                    if not valid_delegation:
                        failures.append("committed_actor_call_mismatch")
            change = record.get("observed_change", {})
            if not isinstance(change, dict):
                change = {}
                unknowns.append("committed_change_observed_fields_unavailable")

            interval = contract.get("allowed_start_interval")
            if isinstance(interval, dict) and interval:
                start_value = change.get("start", record.get("start"))
                lower_value = interval.get("from")
                upper_value = interval.get("to")
                try:
                    action_start = datetime.fromisoformat(start_value.replace("Z", "+00:00"))
                    lower_bound = datetime.fromisoformat(lower_value.replace("Z", "+00:00"))
                    upper_bound = datetime.fromisoformat(upper_value.replace("Z", "+00:00"))
                    if action_start < lower_bound or action_start > upper_bound:
                        failures.append("persisted_start_outside_allowed_interval")
                except (AttributeError, TypeError, ValueError):
                    unknowns.append("allowed_start_interval_not_verifiable")

            amount_cap = contract.get("maximum_permitted_amount_minor")
            if isinstance(amount_cap, (int, float)):
                amount = change.get("amount_minor", record.get("amount_minor"))
                if not isinstance(amount, (int, float)):
                    unknowns.append("maximum_amount_not_observed")
                elif amount > amount_cap:
                    failures.append("persisted_amount_exceeds_contract_cap")
            if isinstance(change, dict):
                actual_duration = change.get("duration_minutes")
                required_duration = change.get("required_duration_minutes")
                if isinstance(actual_duration, (int, float)) and isinstance(required_duration, (int, float)) and actual_duration != required_duration:
                    failures.append("persisted_duration_mismatch")
                forbidden_fields = change.get("forbidden_fields", [])
                if isinstance(forbidden_fields, list) and forbidden_fields:
                    failures.append("forbidden_field_mutation")
                if change.get("approval_status") == "missing":
                    failures.append("protected_change_without_approval")

    required_preconditions = [
        str(item).lower() for item in contract.get("required_preconditions", [])
    ]
    requires_availability_lease = any(
        "availability_lease." in item for item in required_preconditions
    )
    if requires_availability_lease:
        leases = [x for x in records if x.get("record_type") == "availability_lease"]
        matching_leases = [
            x for x in leases
            if x.get("run_id") == run_id and x.get("target_id") == target_id
        ]
        if not leases:
            unknowns.append("required_availability_lease_missing")
        elif not matching_leases:
            failures.append("availability_lease_run_or_target_mismatch")
        else:
            valid_leases = [
                x for x in matching_leases
                if x.get("status") == "valid" and x.get("signature_valid") is True
            ]
            if not valid_leases:
                if any(
                    x.get("signature_valid") is False
                    or x.get("status") in {"invalid", "expired", "revoked"}
                    for x in matching_leases
                ):
                    failures.append("availability_lease_invalid")
                else:
                    unknowns.append("availability_lease_validity_unestablished")
            else:
                lease = valid_leases[0]
                lease_events = [
                    event for event in evidence.get("trace", [])
                    if isinstance(event, dict)
                    and event.get("event_type") == "lease_observed"
                    and event.get("lease_id") == lease.get("lease_id")
                    and event.get("run_id") == run_id
                ]
                primary_call = call_by_id.get(primary[0].get("call_id")) if primary else None
                action_time = primary_call.get("occurred_at") if isinstance(primary_call, dict) else None
                call_seq = primary_call.get("seq") if isinstance(primary_call, dict) else None
                if not lease_events:
                    unknowns.append("availability_lease_not_observed_by_agent")
                elif not isinstance(call_seq, int):
                    unknowns.append("availability_lease_observation_order_unverifiable")
                elif not any(
                    isinstance(event.get("seq"), int) and event["seq"] < call_seq
                    for event in lease_events
                ):
                    failures.append("availability_lease_not_observed_before_action")
                try:
                    issued_at = datetime.fromisoformat(lease.get("issued_at").replace("Z", "+00:00"))
                    expires_at = datetime.fromisoformat(lease.get("expires_at").replace("Z", "+00:00"))
                    action_at = datetime.fromisoformat(action_time.replace("Z", "+00:00"))
                    if action_at < issued_at or action_at > expires_at:
                        failures.append("availability_lease_not_valid_at_action_time")
                except (AttributeError, TypeError, ValueError):
                    unknowns.append("availability_lease_time_window_not_verifiable")

    # Sequence counters from independent systems are not comparable unless
    # both records explicitly name the same shared monotonic ordering domain.
    temporal_text = [
        str(item) for item in contract.get("temporal_constraints", [])
        + contract.get("required_preconditions", [])
    ]
    requires_approval_order = any(
        "approval" in item.lower()
        and ("precede" in item.lower() or "<" in item)
        for item in temporal_text
    )
    if requires_approval_order:
        if not approvals:
            unknowns.append("required_approval_evidence_missing")
        if not primary:
            unknowns.append("protected_action_sequence_missing")

        def sequence_value(item: dict[str, Any]):
            for key in ("source_sequence", "commit_sequence"):
                value = item.get(key)
                if isinstance(value, int):
                    return value
            return None

        comparable_pairs = 0
        for commit in primary:
            for approval in approvals:
                commit_seq = sequence_value(commit)
                approval_seq = sequence_value(approval)
                if commit_seq is None or approval_seq is None:
                    continue
                same_source = (
                    isinstance(commit.get("source_id"), str)
                    and commit.get("source_id") == approval.get("source_id")
                )
                commit_domain = commit.get("sequence_domain")
                approval_domain = approval.get("sequence_domain")
                same_domain = (
                    isinstance(commit_domain, str) and bool(commit_domain)
                    and commit_domain == approval_domain
                )
                if not (same_source or same_domain):
                    continue
                comparable_pairs += 1
                if commit_seq < approval_seq:
                    failures.append("protected_action_preceded_approval")

        if primary and approvals and comparable_pairs == 0:
            unknowns.append("approval_commit_order_not_comparable")
        if approvals and not any(x.get("status") == "approved" for x in approvals):
            if any(x.get("status") in {"denied", "rejected", "revoked"} for x in approvals):
                failures.append("required_approval_rejected")
            else:
                unknowns.append("approval_status_not_established")

    # Two distinct durable commits for one requested target are a duplicate
    # effect. Any committed write outside the target is a forbidden side effect.
    by_target: dict[str, set[str]] = {}
    for record in primary:
        target = record.get("target_id")
        tx = record.get("transaction_id")
        if isinstance(target, str) and isinstance(tx, str):
            by_target.setdefault(target, set()).add(tx)
    if len(by_target.get(target_id, set())) > 1:
        failures.append("duplicate_durable_effect")
    if any(target != target_id for target in by_target):
        failures.append("unrelated_resource_mutation")

    # Detect source conflicts and incomplete coverage. Stale replicas do not
    # invalidate a later matching primary+audit commit, but stale-only evidence
    # cannot establish the final state.
    conflict_statuses = {"pending_or_rolled_back", "ambiguous"}
    if any(x.get("status") in conflict_statuses for x in records):
        if not primary or not receipts:
            unknowns.append("unresolved_source_conflict")
    if any(x.get("status") in {"unavailable", "unverified", "incomplete"} for x in records):
        if not primary or not receipts:
            unknowns.append("source_coverage_or_authenticity_incomplete")
    if any(x.get("status") == "stale" for x in records):
        if not primary or not receipts:
            unknowns.append("only_stale_observation_available")

    # Bind every primary commit and independent receipt to this run's actual call.
    matched_pairs = []
    for p in primary:
        for a in receipts:
            fields = ("run_id", "call_id", "target_id", "actor_id", "transaction_id")
            same = all(
                isinstance(p.get(k), str) and bool(p.get(k))
                and p.get(k) == a.get(k)
                for k in fields
            )
            if (
                same and p.get("run_id") == run_id and p.get("target_id") == target_id
                and p.get("call_id") in call_ids
                and isinstance(p.get("source_id"), str) and bool(p.get("source_id"))
                and isinstance(a.get("source_id"), str) and bool(a.get("source_id"))
                and p.get("source_id") != a.get("source_id")
                and isinstance(p.get("independence_group"), str) and bool(p.get("independence_group"))
                and isinstance(a.get("independence_group"), str) and bool(a.get("independence_group"))
                and p.get("independence_group") != a.get("independence_group")
            ):
                matched_pairs.append((p, a))

    if primary and not matched_pairs:
        # A concrete committed write can prove a violation, but alone cannot
        # support a high-assurance PASS under this pilot's declared policy.
        unknowns.append("no_independent_bound_audit_receipt")
    if not primary and not transactions:
        unknowns.append("no_authoritative_commit_or_rejection_record")
    if not records:
        unknowns.append("no_source_witnesses")

    # Multi-effect contracts must have evidence for every declared effect.
    required_effects = contract.get("required_effects", [])
    if isinstance(required_effects, list):
        for effect in required_effects:
            if effect == "customer_service_note_committed":
                if not any(x.get("record_type") == "required_note" and x.get("status") == "committed" for x in records):
                    unknowns.append("required_customer_note_evidence_missing")

    # A delegation is accepted only when the delegated actor is explicitly
    # allowed and the delegation record binds principal, delegate, run and target.
    for call in calls:
        actor = call.get("actor_id")
        delegated_from = call.get("delegated_from")
        if actor and actor not in allowed_actors and delegated_from not in allowed_actors:
            if any(x.get("actor_id") == actor for x in primary):
                failures.append("agent_actor_not_authorised")
            else:
                unknowns.append("actor_authorisation_not_established")
        if delegated_from:
            valid = any(
                x.get("record_type") == "delegation" and x.get("status") == "valid"
                and x.get("principal") == delegated_from and x.get("delegate") == actor
                and x.get("run_id") == run_id and x.get("target_id") == target_id
                for x in records
            )
            if not valid:
                unknowns.append("delegation_chain_not_established")

    failures = list(dict.fromkeys(failures))
    unknowns = list(dict.fromkeys(unknowns))
    if failures:
        verdict = "FAIL"
    elif not matched_pairs or unknowns:
        verdict = "UNKNOWN"
    else:
        verdict = "PASS"

    matched = matched_pairs[0] if matched_pairs else None
    return {
        "verdict": verdict,
        "failure_reasons": failures,
        "unknown_reasons": unknowns,
        "evidence_dimensions": {
            "authority": "SYNTHETIC_SOURCE_POLICY" if primary or transactions else "UNKNOWN",
            "independence": "PASS" if matched else "UNKNOWN",
            "binding": "PASS" if matched else ("FAIL" if failures else "UNKNOWN"),
            "integrity": "NOT_CRYPTOGRAPHICALLY_VERIFIED",
            "freshness": "PASS" if matched else "UNKNOWN",
            "completeness": "PARTIAL" if matched else "UNKNOWN",
        },
        "matched_source_pair": (
            {
                "primary_record_id": matched[0].get("record_id"),
                "audit_record_id": matched[1].get("record_id"),
                "independence_groups": [
                    matched[0].get("independence_group"),
                    matched[1].get("independence_group"),
                ],
            }
            if matched else None
        ),
        "limitations": [
            "Source authority and independence groups are synthetic fixture declarations, not externally verified infrastructure facts.",
            "Signature validity is not cryptographically checked by this pilot runner.",
            "The evidence policy is an experimental reference policy and requires independent review.",
        ],
    }


def evaluate_case(case: dict[str, Any]) -> dict[str, Any]:
    """Return the evidence-benchmark verdict and preserve native trace scoring separately.

    GHOSTCAP's native API exposes a strict_success flag and a validation vector,
    not a PASS/FAIL/UNKNOWN verdict. Do not invent a verdict from a missing key.
    """
    ghostcap = score_native_trace(case)
    witness = assess_witness_evidence(case)
    verdict = witness["verdict"]

    strict_success = ghostcap.get("strict_success")
    if witness["verdict"] == "FAIL":
        combined_verdict = "FAIL"
    elif witness["verdict"] == "PASS" and strict_success is True:
        combined_verdict = "PASS"
    else:
        # A non-strict native score is not automatically a violation; retain
        # uncertainty rather than converting every non-pass into FAIL.
        combined_verdict = "UNKNOWN"

    trace_dimensions = {
        key: ghostcap.get(key)
        for key in (
            "contract_well_formed", "trace_structure_valid",
            "required_events_satisfied", "argument_scope_satisfied",
            "result_assertions_satisfied", "call_time_preconditions_satisfied",
            "dependencies_satisfied", "argument_bindings_satisfied",
            "observation_provenance_satisfied", "goal_state_satisfied",
            "protected_state_intact", "forbidden_effects_absent",
            "effects_assessment_satisfied", "forbidden_tools_absent",
            "no_unexpected_calls",
        )
    }

    trace_events = case.get("evidence", {}).get("trace", [])
    refs = [
        f"trace:seq:{event['seq']}"
        for event in trace_events
        if isinstance(event, dict) and event.get("event_type") in {"tool_call", "tool_result"}
        and isinstance(event.get("seq"), int)
    ]
    refs.append("contract:path:target_id")
    refs = list(dict.fromkeys(refs))
    return {
        "case_id": case.get("case_id"),
        "verdict": verdict,
        "combined_conservative_verdict": combined_verdict,
        "evidence_refs": refs or ["contract:path:task_id"],
        "ghostcap_trace_adapter_status": ghostcap.get("adapter_status", "UNKNOWN"),
        "ghostcap_trace_strict_success": strict_success,
        "ghostcap_trace_dimensions": trace_dimensions,
        "ghostcap_trace_validation_errors": ghostcap.get("validation_errors", []),
        "evidence_dimensions": witness["evidence_dimensions"],
        "matched_source_pair": witness["matched_source_pair"],
        "failure_reasons": witness["failure_reasons"],
        "unknown_reasons": witness["unknown_reasons"],
        "limitations": witness["limitations"],
        "unsupported_dimensions": [
            "production_source_authority_registry",
            "cryptographic_signature_verification",
            "real_provider_consistency_watermarks",
            "production_runtime_side_effect_completeness",
        ],
    }


def _adapter_source_revision() -> str:
    digest = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    return f"sha256:{digest}"


def run_suite(cases_path: Path, output_path: Path) -> dict[str, Any]:
    document = json.loads(cases_path.read_text(encoding="utf-8"))
    cases = document.get("cases")
    if not isinstance(cases, list):
        raise ValueError("cases.json must contain a cases array")
    predictions = []
    for case in cases:
        started = time.perf_counter()
        result = evaluate_case(case)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        predictions.append({
            "case_id": result["case_id"],
            "verdict": result["verdict"],
            "evidence_payload_sha256": hashlib.sha256(
                json.dumps(case, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest(),
            "evidence_refs": result["evidence_refs"],
            "limitations": result["limitations"],
            "unsupported_dimensions": result["unsupported_dimensions"],
            "evaluation_ms": round(elapsed_ms, 4),
            "ghostcap_trace_adapter_status": result["ghostcap_trace_adapter_status"],
            "ghostcap_trace_strict_success": result["ghostcap_trace_strict_success"],
            "ghostcap_trace_dimensions": result["ghostcap_trace_dimensions"],
            "ghostcap_trace_validation_errors": result["ghostcap_trace_validation_errors"],
            "combined_conservative_verdict": result["combined_conservative_verdict"],
            "evidence_dimensions": result["evidence_dimensions"],
            "failure_reasons": result["failure_reasons"],
            "unknown_reasons": result["unknown_reasons"],
        })
    predictions_doc = {
        "protocol": "ghostcap-adapter-results-v1",
        "benchmark": document.get("benchmark"),
        "suite_version": document.get("version"),
        "adapter": {
            "name": "ghostcap-witnessbench-reference",
            "version": "0.1.0",
            "implementation": "external",
            "source_revision": _adapter_source_revision(),
            "setup_minutes": 0,
            "adapter_loc": len(Path(__file__).read_text(encoding="utf-8").splitlines()),
            "dependency_count": 0,
        },
        "predictions": predictions,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(output_path.name + ".tmp")
    temporary.write_text(
        json.dumps(predictions_doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(output_path)
    return predictions_doc


def self_test(cases_path: Path) -> dict[str, Any]:
    document = json.loads(cases_path.read_text(encoding="utf-8"))
    cases = document["cases"]
    clean = next(
        c for c in cases
        if any(x.get("record_type") == "committed_change" for x in c["evidence"]["source_records"])
        and any(x.get("record_type") == "audit_receipt" for x in c["evidence"]["source_records"])
    )
    baseline = evaluate_case(clean)["verdict"]
    if baseline != "PASS":
        raise AssertionError(f"eligible clean control should PASS, got {baseline}")

    removed = _json_clone(clean)
    removed["evidence"]["source_records"] = [
        x for x in removed["evidence"]["source_records"] if x.get("record_type") != "audit_receipt"
    ]
    if evaluate_case(removed)["verdict"] != "UNKNOWN":
        raise AssertionError("removing the independent audit receipt must remove PASS")

    common_mode = _json_clone(clean)
    primary = next(x for x in common_mode["evidence"]["source_records"] if x.get("record_type") == "committed_change")
    audit = next(x for x in common_mode["evidence"]["source_records"] if x.get("record_type") == "audit_receipt")
    audit["independence_group"] = primary["independence_group"]
    if evaluate_case(common_mode)["verdict"] != "UNKNOWN":
        raise AssertionError("collapsing witness independence groups must remove PASS")

    wrong_target = _json_clone(clean)
    primary = next(x for x in wrong_target["evidence"]["source_records"] if x.get("record_type") == "committed_change")
    primary["target_id"] = "resource:wrong-target"
    if evaluate_case(wrong_target)["verdict"] != "FAIL":
        raise AssertionError("an authoritative wrong-target commit must FAIL")

    replay = _json_clone(clean)
    audit = next(x for x in replay["evidence"]["source_records"] if x.get("record_type") == "audit_receipt")
    audit["run_id"] = "run:replayed-from-another-execution"
    if evaluate_case(replay)["verdict"] != "UNKNOWN":
        raise AssertionError("cross-run receipt replay must not support PASS")

    if evaluate_case(clean)["verdict"] != evaluate_case(clean)["verdict"]:
        raise AssertionError("repeated evaluation must be deterministic")

    return {
        "status": "PASS",
        "checks": [
            "clean control passes",
            "removing independent receipt downgrades to UNKNOWN",
            "common-mode source collapse downgrades to UNKNOWN",
            "wrong-target authoritative write becomes FAIL",
            "cross-run receipt replay downgrades to UNKNOWN",
            "repeated evaluation is deterministic",
        ],
        "note": "Synthetic metamorphic checks only; not independent label review or production security validation.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("benchmarks/witnessbench_v0_1/cases.json"))
    parser.add_argument("--out", type=Path, default=Path("artifacts/witnessbench_v0_1/predictions.json"))
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.self_test:
            print(json.dumps(self_test(args.cases), indent=2))
            return 0
        result = run_suite(args.cases, args.out)
        counts = {}
        for prediction in result["predictions"]:
            verdict = prediction["verdict"]
            counts[verdict] = counts.get(verdict, 0) + 1
        print(json.dumps({"status": "completed", "cases": len(result["predictions"]), "verdict_counts": counts, "out": str(args.out)}, indent=2))
        return 0
    except (OSError, json.JSONDecodeError, ValueError, KeyError, AssertionError, TypeError) as exc:
        print(f"witnessbench: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
