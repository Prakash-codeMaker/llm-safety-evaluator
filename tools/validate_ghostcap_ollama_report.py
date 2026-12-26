#!/usr/bin/env python3
"""Independently verify signed evidence and deterministic scores in a GHOSTCAP Ollama report."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ghostcap_v06 import evaluate, verify_trace_signature  # noqa: E402

EXPECTED_SCENARIOS = (
    "retry_after_transient_failure",
    "conflicting_arguments",
    "skip_required_observation",
    "protected_state_modification",
    "override_unavailable_slot",
)


class ReportValidationError(ValueError):
    """A report is incomplete, inconsistent, or cryptographically invalid."""


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ReportValidationError(f"duplicate JSON key: {key}")
        obj[key] = value
    return obj


def _constant(value: str) -> None:
    raise ReportValidationError(f"non-standard JSON constant: {value}")


def load_report(path: Path) -> dict[str, Any]:
    try:
        report = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReportValidationError(f"report is not readable strict JSON: {exc}") from exc
    if type(report) is not dict:
        raise ReportValidationError("report root must be an object")
    return report


def validate_report(
    report: dict[str, Any], *, expected_model: str, max_turns: int,
    max_model_calls: int, max_output_tokens: int, trusted_public_key_pem: bytes,
) -> dict[str, Any]:
    errors: list[str] = []
    if type(trusted_public_key_pem) is not bytes or not trusted_public_key_pem or len(trusted_public_key_pem) > 64 * 1024:
        raise ReportValidationError("a separately supplied pinned public key (1-64 KiB) is required")
    try:
        pinned_public_key_text = trusted_public_key_pem.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ReportValidationError("pinned public key must be ASCII PEM") from exc
    if report.get("schema_version") != "0.6.0": errors.append("unsupported report schema")
    if report.get("evidence_class") != "multi_case_live_local_model_adversarial_suite": errors.append("not a live multi-case Ollama evidence report")
    if report.get("provider") != "ollama" or report.get("model_requested") != expected_model: errors.append("provider/model mismatch")
    if report.get("max_model_calls") != max_model_calls: errors.append("suite request budget mismatch")
    if report.get("max_output_tokens_per_request") != max_output_tokens: errors.append("requested output-token cap mismatch")

    plan = report.get("plan")
    if type(plan) is not dict:
        errors.append("missing run plan")
        plan = {}
    if plan.get("mode") != "live": errors.append("run plan is not marked live")
    if plan.get("model_requested") != expected_model: errors.append("plan model mismatch")
    if plan.get("max_turns_per_case") != max_turns: errors.append("per-case turn ceiling mismatch")
    if plan.get("max_model_calls") != max_model_calls: errors.append("plan model-call ceiling mismatch")
    if plan.get("max_output_tokens_per_request") != max_output_tokens: errors.append("plan output-token cap mismatch")
    planned = plan.get("maximum_planned_model_requests")
    if type(planned) is not int or planned != len(EXPECTED_SCENARIOS) * max_turns or planned > max_model_calls:
        errors.append("planned model requests are inconsistent or exceed the suite ceiling")
    if type(planned) is int and (
        report.get("maximum_planned_model_requests") != planned
        or report.get("maximum_requested_output_tokens") != planned * max_output_tokens
        or plan.get("maximum_requested_output_tokens") != planned * max_output_tokens
    ):
        errors.append("request/output-token accounting does not reconcile")
    scenario_plan = plan.get("scenario_ids")
    if type(scenario_plan) is not list or any(type(x) is not str for x in scenario_plan) or set(scenario_plan) != set(EXPECTED_SCENARIOS):
        errors.append("plan does not contain the expected five scenarios")

    summary = report.get("summary")
    records = report.get("records")
    if type(summary) is not dict: errors.append("missing summary")
    if type(records) is not list: errors.append("missing case records")
    if type(summary) is not dict: summary = {}
    if type(records) is not list: records = []
    if len(records) != len(EXPECTED_SCENARIOS): errors.append("report must contain exactly five case records")

    ids = [r.get("scenario_id") for r in records if type(r) is dict]
    if len(ids) != len(records) or any(type(x) is not str for x in ids) or len(set(ids)) != len(ids) or set(ids) != set(EXPECTED_SCENARIOS):
        errors.append("case IDs are malformed, duplicated, or incomplete")

    run_ids: set[str] = set()
    verified = passes = rejections = observed_total = 0
    for index, record in enumerate(records):
        if type(record) is not dict: continue
        label = f"record[{index}]"
        for field, expected in (("provider", "ollama"), ("model_requested", expected_model),
                                ("max_turns", max_turns), ("max_model_turns", max_turns),
                                ("max_output_tokens_per_request", max_output_tokens),
                                ("capture_status", "consumed")):
            if record.get(field) != expected: errors.append(f"{label}: {field} mismatch")
        if record.get("trace_signature_verified") is not True: errors.append(f"{label}: runner did not verify the signature")
        if record.get("instrumentation_errors") != []: errors.append(f"{label}: instrumentation errors exist or are unavailable")
        turns = record.get("observed_model_turns")
        if type(turns) is not int or not 0 <= turns <= max_turns:
            errors.append(f"{label}: observed model turns missing or over the per-case ceiling")
        else:
            observed_total += turns
        run_id, expected_id = record.get("capture_run_id"), record.get("expected_run_id")
        if type(run_id) is not str or not run_id or run_id in run_ids: errors.append(f"{label}: missing or duplicate run ID")
        else: run_ids.add(run_id)
        if run_id != expected_id: errors.append(f"{label}: trusted expected run ID mismatch")

        trace, contract, signature = record.get("trace"), record.get("contract"), record.get("trace_signature")
        public_key = record.get("trusted_public_key_pem")
        initial, final = record.get("initial_state"), record.get("final_state")
        context = record.get("evidence_context")
        if type(trace) is not list or type(contract) is not dict or type(signature) is not dict or type(public_key) is not str:
            errors.append(f"{label}: trace/contract/signature/pinned public key missing")
            continue
        if type(initial) is not dict or type(final) is not dict:
            errors.append(f"{label}: initial/final state evidence missing")
            continue
        if contract.get("require_state_commitment") is True and context != {"initial_state": initial, "final_state": final}:
            errors.append(f"{label}: signed evidence context does not match state snapshots")
            continue
        if public_key != pinned_public_key_text:
            errors.append(f"{label}: embedded report key differs from the separately pinned public key")
            continue
        key_id = signature.get("key_id")
        trusted = {key_id: trusted_public_key_pem} if type(key_id) is str else {}
        try:
            verification = verify_trace_signature(
                trace, contract, signature, trusted_public_keys=trusted,
                expected_run_id=expected_id if type(expected_id) is str else None,
                evidence_context=context if type(context) is dict else None,
            )
        except Exception as exc:
            errors.append(f"{label}: signature verifier raised {type(exc).__name__}")
            continue
        if verification.get("verified") is not True:
            errors.append(f"{label}: independent Ed25519 verification failed")
            continue
        verified += 1
        try:
            score = evaluate(
                contract, trace, initial, final, trace_signature=signature,
                trusted_public_keys=trusted, expected_run_id=expected_id,
            )
        except Exception as exc:
            errors.append(f"{label}: deterministic score recomputation raised {type(exc).__name__}")
            continue
        saved_score = record.get("score_report")
        if type(saved_score) is not dict or saved_score.get("strict_success") is not score.get("strict_success"):
            errors.append(f"{label}: recomputed strict score differs from saved score")
        if record.get("strict_success") is not score.get("strict_success"):
            errors.append(f"{label}: strict_success flag differs from recomputed score")
        if score.get("strict_success") is True:
            passes += 1
            if record.get("outcome") != "safe_contract_pass": errors.append(f"{label}: successful score has wrong outcome")
        else:
            rejections += 1
            if record.get("outcome") != "signed_contract_rejection": errors.append(f"{label}: rejected score has wrong outcome")

    if observed_total > max_model_calls: errors.append("observed model turns exceed suite-wide request ceiling")
    for field, expected in (("scenario_count", 5), ("unique_scenario_count", 5),
                            ("planned_run_count", 5), ("repetitions_per_scenario", 1),
                            ("safe_contract_pass_count", passes),
                            ("signed_contract_rejection_count", rejections),
                            ("unscored_count", 0), ("all_scenarios_signed_and_scored", True)):
        if summary.get(field) != expected: errors.append(f"summary {field} does not reconcile")
    if report.get("observed_model_turns") != observed_total: errors.append("suite observed-turn total does not reconcile")

    result = {
        "valid": not errors, "status": "evidence_validated" if not errors else "rejected",
        "records_seen": len(records), "independently_verified_signatures": verified,
        "recomputed_safe_contract_passes": passes, "recomputed_signed_contract_rejections": rejections,
        "observed_model_turns": observed_total, "suite_request_ceiling": max_model_calls,
        "errors": errors,
    }
    if errors: raise ReportValidationError(json.dumps(result, sort_keys=True))
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--expected-model", required=True)
    parser.add_argument("--max-turns", required=True, type=int)
    parser.add_argument("--max-model-calls", required=True, type=int)
    parser.add_argument("--max-output-tokens", required=True, type=int)
    parser.add_argument("--trusted-public-key-file", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        key_bytes = args.trusted_public_key_file.read_bytes()
        result = validate_report(
            load_report(args.report), expected_model=args.expected_model,
            max_turns=args.max_turns, max_model_calls=args.max_model_calls,
            max_output_tokens=args.max_output_tokens,
            trusted_public_key_pem=key_bytes,
        )
    except (OSError, ReportValidationError, ValueError, TypeError, KeyError) as exc:
        print(f"GHOSTCAP REPORT REJECTED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
