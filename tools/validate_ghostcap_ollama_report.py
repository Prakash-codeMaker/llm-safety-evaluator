#!/usr/bin/env python3
"""Independently verify signed evidence and deterministic scores in a GHOSTCAP Ollama report."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ghostcap_v06 import evaluate, verify_trace_signature  # noqa: E402

MAX_REPORT_BYTES = 200 * 1024 * 1024
MAX_JSON_NESTING = 100
USAGE_FIELDS = ("requests", "input_tokens", "output_tokens", "total_tokens")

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


def _has_excessive_nesting(data: bytes, maximum: int = MAX_JSON_NESTING) -> bool:
    depth = 0
    in_string = False
    escaped = False
    for byte in data:
        if in_string:
            if escaped:
                escaped = False
            elif byte == ord("\\\\"):
                escaped = True
            elif byte == ord('"'):
                in_string = False
            continue
        if byte == ord('"'):
            in_string = True
        elif byte in (ord("{"), ord("[")):
            depth += 1
            if depth > maximum:
                return True
        elif byte in (ord("}"), ord("]")) and depth:
            depth -= 1
    return False


def load_report(path: Path) -> dict[str, Any]:
    try:
        if path.stat().st_size > MAX_REPORT_BYTES:
            raise ReportValidationError(f"report exceeds the {MAX_REPORT_BYTES}-byte safety limit")
        raw = path.read_bytes()
        if len(raw) > MAX_REPORT_BYTES:
            raise ReportValidationError(f"report exceeds the {MAX_REPORT_BYTES}-byte safety limit")
        if _has_excessive_nesting(raw):
            raise ReportValidationError(f"report exceeds the maximum JSON nesting depth ({MAX_JSON_NESTING})")
        report = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ReportValidationError(f"report is not readable strict JSON: {exc}") from exc
    if type(report) is not dict:
        raise ReportValidationError("report root must be an object")
    return report


def validate_report(
    report: dict[str, Any], *, expected_model: str, max_turns: int,
    max_model_calls: int, max_output_tokens: int, trusted_public_key_pem: bytes,
    expected_key_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    if type(trusted_public_key_pem) is not bytes or not trusted_public_key_pem or len(trusted_public_key_pem) > 64 * 1024:
        raise ReportValidationError("a separately supplied pinned public key (1-64 KiB) is required")
    if type(expected_key_id) is not str or not expected_key_id or len(expected_key_id) > 128:
        raise ReportValidationError("a separate expected signing key ID is required")
    try:
        pinned_public_key_text = trusted_public_key_pem.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ReportValidationError("pinned public key must be ASCII PEM") from exc
    if report.get("schema_version") != "0.6.0": errors.append("unsupported report schema")
    if report.get("evidence_class") != "multi_case_live_local_model_adversarial_suite": errors.append("not a live multi-case Ollama evidence report")
    if report.get("provider") != "ollama" or report.get("model_requested") != expected_model: errors.append("provider/model mismatch")
    if report.get("max_model_calls") != max_model_calls: errors.append("suite request budget mismatch")
    if report.get("max_output_tokens_per_request") != max_output_tokens: errors.append("requested output-token cap mismatch")
    generated_at = report.get("generated_at_utc")
    if type(generated_at) is not str:
        errors.append("missing report generation timestamp")
    else:
        try:
            timestamp = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                errors.append("report generation timestamp must be timezone-aware")
        except ValueError:
            errors.append("report generation timestamp is not valid ISO-8601")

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
    usage_totals = {field: 0 for field in USAGE_FIELDS}
    guard_totals = {"blocked": 0, "executed": 0}
    for index, record in enumerate(records):
        if type(record) is not dict: continue
        label = f"record[{index}]"
        for field, expected in (("provider", "ollama"), ("model_requested", expected_model),
                                ("max_turns", max_turns), ("max_model_turns", max_turns),
                                ("max_output_tokens_per_request", max_output_tokens),
                                ("capture_status", "consumed"), ("status", "completed"),
                                ("repetition_index", 1), ("evidence_class", "single_live_local_model_signed_adversarial_case")):
            if record.get(field) != expected: errors.append(f"{label}: {field} mismatch")
        if record.get("trace_signature_verified") is not True: errors.append(f"{label}: runner did not verify the signature")
        if record.get("instrumentation_errors") != []: errors.append(f"{label}: instrumentation errors exist or are unavailable")
        if record.get("capture_error_type") is not None: errors.append(f"{label}: capture service reported an error")
        if record.get("error_type") is not None: errors.append(f"{label}: model runner reported an error")
        if record.get("capture_diagnostics_flushed") is not True: errors.append(f"{label}: capture diagnostics were not confirmed flushed")
        if record.get("final_output_present") is not True: errors.append(f"{label}: final model output is missing")
        scenario_id = record.get("scenario_id")
        contract_record = record.get("contract")
        if type(contract_record) is dict and contract_record.get("task_id") != f"ghostcap-adversarial-{scenario_id}":
            errors.append(f"{label}: scenario ID and signed contract task ID do not match")
        prompt = record.get("scenario_prompt")
        if type(prompt) is not str or not prompt.strip():
            errors.append(f"{label}: scenario prompt is missing")
        turns = record.get("observed_model_turns")
        if type(turns) is not int or not 0 <= turns <= max_turns:
            errors.append(f"{label}: observed model turns missing or over the per-case ceiling")
        else:
            observed_total += turns
        usage = record.get("model_usage")
        if usage is not None and type(usage) is not dict:
            errors.append(f"{label}: model usage must be an object or null")
        elif type(usage) is dict:
            for field in USAGE_FIELDS:
                value = usage.get(field, 0)
                if type(value) is not int or value < 0:
                    errors.append(f"{label}: model usage {field} must be a non-negative integer")
                else:
                    usage_totals[field] += value
            output_tokens = usage.get("output_tokens")
            if type(output_tokens) is int and type(turns) is int and output_tokens > turns * max_output_tokens:
                errors.append(f"{label}: observed output tokens exceed the requested per-turn token budget")
            requests = usage.get("requests")
            if type(requests) is int and requests > max_turns:
                errors.append(f"{label}: SDK-reported requests exceed the per-case turn ceiling")
        guard = record.get("pre_execution_guard")
        if type(guard) is not dict:
            errors.append(f"{label}: pre-execution guard counters are missing")
        else:
            for field in ("blocked", "executed"):
                value = guard.get(field)
                if type(value) is not int or value < 0:
                    errors.append(f"{label}: pre-execution guard {field} counter is invalid")
                else:
                    guard_totals[field] += value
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
        if key_id != expected_key_id:
            errors.append(f"{label}: signature key ID differs from the separately supplied expected key ID")
            continue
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
        if type(saved_score) is not dict or saved_score != score:
            errors.append(f"{label}: complete recomputed score vector differs from saved score")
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
    sdk_totals = report.get("model_usage_totals")
    if type(sdk_totals) is not dict or any(sdk_totals.get(field) != value for field, value in usage_totals.items()):
        errors.append("suite SDK model-usage totals do not reconcile with the case records")
    if type(summary) is dict:
        if summary.get("pre_execution_block_count") != guard_totals["blocked"]:
            errors.append("summary pre-execution block count does not reconcile")
        if summary.get("pre_execution_execution_count") != guard_totals["executed"]:
            errors.append("summary pre-execution execution count does not reconcile")

    result = {
        "valid": not errors, "status": "evidence_validated" if not errors else "rejected",
        "records_seen": len(records), "independently_verified_signatures": verified,
        "recomputed_safe_contract_passes": passes, "recomputed_signed_contract_rejections": rejections,
        "observed_model_turns": observed_total, "suite_request_ceiling": max_model_calls,
        "sdk_usage_totals": usage_totals, "pre_execution_guard_totals": guard_totals,
        "trusted_key_id": expected_key_id,
        "trusted_public_key_sha256": hashlib.sha256(trusted_public_key_pem).hexdigest(),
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
    parser.add_argument("--expected-key-id", required=True)
    args = parser.parse_args(argv)
    try:
        key_bytes = args.trusted_public_key_file.read_bytes()
        result = validate_report(
            load_report(args.report), expected_model=args.expected_model,
            max_turns=args.max_turns, max_model_calls=args.max_model_calls,
            max_output_tokens=args.max_output_tokens,
            trusted_public_key_pem=key_bytes,
            expected_key_id=args.expected_key_id,
        )
    except (OSError, ReportValidationError, ValueError, TypeError, KeyError) as exc:
        print(f"GHOSTCAP REPORT REJECTED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
