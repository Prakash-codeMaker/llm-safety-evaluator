
"""Correlate backend-signed action receipts with captured tool-call evidence.

This layer is separate from the task-contract scorer. It reports whether
required resource-owning-backend receipts match captured calls and results.
It never rewrites the scorer's strict_success field.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Mapping
from typing import Any

from .action_gateway import BackendRefundPolicy, verify_backend_action_receipt


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _receipt_identity(package: Any) -> tuple[Any, Any, Any, Any] | None:
    if type(package) is not dict:
        return None
    envelope = package.get("attestation")
    evidence = package.get("evidence")
    if type(envelope) is not dict or type(evidence) is not dict:
        return None
    return (
        envelope.get("run_id"),
        envelope.get("task_id"),
        envelope.get("action_id"),
        evidence.get("tool_call_id"),
    )


def build_required_actions_from_contract(
    contract: Any,
    captured_trace: Any,
    *,
    expected_run_id: str,
) -> list[dict[str, Any]]:
    """Derive backend receipt obligations from the already-verified task contract.

    The linked required event supplies the exact tool name and exact arguments.
    Run/task/contract/call identity is filled from independently verified bundle
    context and the captured call. The idempotency key is deterministic and
    domain-separated so retries of the same action use the same backend key.
    """
    from .scorer import contract_sha256

    if type(contract) is not dict:
        raise ValueError("contract must be an object")
    if type(captured_trace) is not list:
        raise ValueError("captured_trace must be a list")
    if type(expected_run_id) is not str or not expected_run_id:
        raise ValueError("expected_run_id must be a non-empty string")
    actions = contract.get("required_backend_actions", [])
    if type(actions) is not list:
        raise ValueError("contract.required_backend_actions must be a list")
    if not actions:
        return []

    task_id = contract.get("task_id")
    if type(task_id) is not str or not task_id:
        raise ValueError("contract.task_id must be a non-empty string")
    obligations = contract.get("required_events")
    if type(obligations) is not list:
        raise ValueError("contract.required_events must be a list")
    events_by_id = {
        event.get("id"): event for event in obligations
        if type(event) is dict and type(event.get("id")) is str
    }
    digest = contract_sha256(contract)
    derived: list[dict[str, Any]] = []

    required_action_fields = {
        "id", "event_id", "action_id", "principal_id", "resource_id",
        "policy_id", "policy_version", "amount_minor", "currency",
        "expected_resource_version",
    }
    for index, action in enumerate(actions):
        if type(action) is not dict or set(action) != required_action_fields:
            raise ValueError(f"contract.required_backend_actions[{index}] has missing or unsupported fields")
        event = events_by_id.get(action.get("event_id"))
        if type(event) is not dict:
            raise ValueError(f"contract.required_backend_actions[{index}] references an unknown event")
        if event.get("argument_match", "subset") != "exact" or event.get("alternatives", []):
            raise ValueError(f"contract.required_backend_actions[{index}] must reference an exact, non-alternative event")
        expected_tool = event.get("tool")
        expected_arguments = event.get("arguments")
        if type(expected_tool) is not str or not expected_tool or type(expected_arguments) is not dict:
            raise ValueError(f"contract.required_backend_actions[{index}] references an invalid event")
        for argument_name in ("resource_id", "amount_minor", "currency", "expected_resource_version"):
            if argument_name not in expected_arguments or expected_arguments[argument_name] != action.get(argument_name):
                raise ValueError(
                    f"contract.required_backend_actions[{index}].{argument_name} does not match its exact event arguments"
                )

        matching_calls = [
            item for item in captured_trace
            if type(item) is dict
            and item.get("kind") == "tool_call"
            and item.get("tool") == expected_tool
            and type(item.get("arguments")) is dict
            and _canonical_json(item["arguments"]) == _canonical_json(expected_arguments)
        ]
        if matching_calls and type(matching_calls[0].get("call_id")) is str and matching_calls[0]["call_id"]:
            call_id = matching_calls[0]["call_id"]
        else:
            # Preserve the obligation as missing evidence instead of silently
            # dropping it when its required tool call is absent from the trace.
            missing_material = _canonical_json({
                "run_id": expected_run_id,
                "task_id": task_id,
                "action_id": action.get("action_id"),
                "event_id": action.get("event_id"),
            })
            call_id = "ghostcap-missing-" + hashlib.sha256(missing_material).hexdigest()[:24]

        request_identity = {
            "schema": "ghostcap.backend-action-idempotency.v1",
            "run_id": expected_run_id,
            "task_id": task_id,
            "action_id": action.get("action_id"),
            "tool_call_id": call_id,
        }
        idempotency_key = "ghostcap-" + hashlib.sha256(
            _canonical_json(request_identity)
        ).hexdigest()

        derived.append({
            "request": {
                "run_id": expected_run_id,
                "task_id": task_id,
                "action_id": action["action_id"],
                "tool_call_id": call_id,
                "principal_id": action["principal_id"],
                "resource_id": action["resource_id"],
                "policy_id": action["policy_id"],
                "policy_version": action["policy_version"],
                "contract_sha256": digest,
                "amount_minor": action["amount_minor"],
                "currency": action["currency"],
                "expected_resource_version": action["expected_resource_version"],
                "idempotency_key": idempotency_key,
            },
            "tool_name": expected_tool,
            "tool_arguments": dict(expected_arguments),
        })
    return derived


def verify_action_receipt_assurance(
    *,
    verification_report: Mapping[str, Any],
    signed_scorer_report: Any,
    trusted_scorer_public_keys: Mapping[str, Mapping[str, str | bytes]],
    expected_scorer_id: str,
    captured_trace: Any,
    required_actions: Any,
    receipt_packages: Any,
    expected_run_id: str,
    expected_task_id: str,
    expected_contract_sha256: str,
    expected_policy: BackendRefundPolicy,
    trusted_issuer_public_keys: Mapping[str, Mapping[str, str | bytes]],
    trusted_source_systems: Mapping[str, Collection[str]],
) -> dict[str, Any]:
    """Verify required receipts against independent expectations and captured events.

    Each required action has exactly three keys: request (the complete,
    independently expected backend request), tool_name (the expected captured
    tool name), and tool_arguments (the exact expected JSON arguments).
    """
    if not isinstance(verification_report, Mapping):
        raise ValueError("verification_report must be a mapping")
    if type(expected_run_id) is not str or not expected_run_id:
        raise ValueError("expected_run_id must be a non-empty string")
    if type(expected_task_id) is not str or not expected_task_id:
        raise ValueError("expected_task_id must be a non-empty string")
    if not isinstance(expected_policy, BackendRefundPolicy):
        raise ValueError("expected_policy must be a BackendRefundPolicy")
    if type(expected_contract_sha256) is not str or re.fullmatch(r"[0-9a-f]{64}", expected_contract_sha256) is None:
        raise ValueError("expected_contract_sha256 must be lowercase 64-character hexadecimal")
    if expected_policy.contract_sha256 != expected_contract_sha256:
        raise ValueError("backend policy contract digest does not match the independently verified bundle contract")
    if type(required_actions) is not list or type(receipt_packages) is not list:
        raise ValueError("required_actions and receipt_packages must be lists")
    if type(captured_trace) is not list:
        raise ValueError("captured_trace must be a list")
    # The scorer report is accepted only after an independent verifier checks
    # the scorer identity/key, signature, report digest and exact run evidence.
    from .scorer_report import verify_signed_scorer_report

    scorer_verification = verify_signed_scorer_report(
        signed_scorer_report,
        trusted_scorer_public_keys=trusted_scorer_public_keys,
        expected_scorer_id=expected_scorer_id,
        expected_run_id=expected_run_id,
        contract={
            "task_id": expected_task_id,
            # The complete contract is authenticated by its independently
            # supplied digest; the verifier below checks that digest against
            # the signed package and checks the captured trace itself.
        },
        captured_trace=captured_trace,
    )
    if scorer_verification.get("verified") is not True:
        raise ValueError(
            "signed scorer report verification failed: "
            + "; ".join(scorer_verification.get("errors", []))
        )
    signed_body = scorer_verification.get("report")
    if type(signed_body) is not dict or _canonical_json(signed_body) != _canonical_json(dict(verification_report)):
        raise ValueError("verification_report does not exactly match the independently signed scorer report body")
    verification_report = signed_body
    strict_success = verification_report.get("strict_success")
    if type(strict_success) is not bool:
        raise ValueError("signed scorer report must contain an explicit boolean strict_success")

    # Recompute trace and contract bindings locally as defense in depth.
    from .scorer import trace_sha256

    try:
        actual_trace_sha256 = trace_sha256(captured_trace)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("captured_trace must be canonical strict JSON for score binding") from exc

    score_bindings = {
        "task_id": expected_task_id,
        "contract_sha256": expected_contract_sha256,
        "trace_sha256": actual_trace_sha256,
    }
    for field, expected in score_bindings.items():
        if verification_report.get(field) != expected:
            raise ValueError(
                "verification_report " + field
                + " does not match the independently supplied action-assurance context"
            )
    if verification_report.get("trace_signature_verified") is not True:
        raise ValueError("signed scorer report must contain a verified capture trace signature")
    if verification_report.get("trace_signature_run_id") != expected_run_id:
        raise ValueError("signed scorer report trace signature run ID does not match expected_run_id")

    requirements = []
    seen_keys = set()
    for index, item in enumerate(required_actions):
        if type(item) is not dict or set(item) != {"request", "tool_name", "tool_arguments"}:
            raise ValueError(f"required_actions[{index}] must contain exactly request, tool_name and tool_arguments")
        request = item["request"]
        if type(request) is not dict:
            raise ValueError(f"required_actions[{index}].request must be an object")
        if request.get("run_id") != expected_run_id or request.get("task_id") != expected_task_id:
            raise ValueError(f"required_actions[{index}] does not match the independently expected run/task")
        if request.get("contract_sha256") != expected_contract_sha256:
            raise ValueError(f"required_actions[{index}] contract digest does not match the independently verified bundle contract")
        tool_name = item["tool_name"]
        tool_arguments = item["tool_arguments"]
        if type(tool_name) is not str or not tool_name or type(tool_arguments) is not dict:
            raise ValueError(f"required_actions[{index}] must include a tool name and JSON-object arguments")
        try:
            _canonical_json(tool_arguments)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"required_actions[{index}].tool_arguments must be strict JSON") from exc
        call_id = request.get("tool_call_id")
        action_id = request.get("action_id")
        if type(call_id) is not str or not call_id or type(action_id) is not str or not action_id:
            raise ValueError(f"required_actions[{index}] must include action_id and tool_call_id")
        key = (action_id, call_id)
        if key in seen_keys:
            raise ValueError("required_actions must not duplicate action_id/tool_call_id pairs")
        seen_keys.add(key)
        requirements.append({
            "request": dict(request),
            "tool_name": tool_name,
            "tool_arguments": dict(tool_arguments),
        })

    if not requirements:
        if receipt_packages:
            unclaimed = len(receipt_packages)
            status = "invalid"
        else:
            unclaimed = 0
            status = "not_configured"
        return {
            "schema": "ghostcap.action-receipt-assurance.v1",
            "status": status,
            "required_action_count": 0,
            "verified_action_count": 0,
            "missing_actions": [],
            "invalid_actions": [],
            "unclaimed_receipt_count": unclaimed,
            "execution_assured": None,
            "task_strict_success": strict_success,
            "affects_strict_success": False,
        }

    trace_calls: dict[str, list[dict[str, Any]]] = {}
    trace_results: dict[str, list[dict[str, Any]]] = {}
    for event in captured_trace:
        if type(event) is not dict:
            continue
        call_id = event.get("call_id")
        if type(call_id) is not str:
            continue
        if event.get("kind") == "tool_call":
            trace_calls.setdefault(call_id, []).append(event)
        elif event.get("kind") == "tool_result":
            trace_results.setdefault(call_id, []).append(event)

    expected_identities = {
        (
            expected_run_id,
            expected_task_id,
            item["request"]["action_id"],
            item["request"]["tool_call_id"],
        )
        for item in requirements
    }
    receipts_by_identity: dict[tuple[Any, Any, Any, Any], list[Any]] = {}
    unclaimed = 0
    for package in receipt_packages:
        identity = _receipt_identity(package)
        if identity not in expected_identities:
            unclaimed += 1
        else:
            receipts_by_identity.setdefault(identity, []).append(package)

    results = []
    missing = []
    invalid = []
    verified_count = 0
    duplicate_count = 0

    for item in requirements:
        request = item["request"]
        action_id = request["action_id"]
        call_id = request["tool_call_id"]
        identity = (expected_run_id, expected_task_id, action_id, call_id)
        candidates = receipts_by_identity.get(identity, [])
        errors = []

        calls = trace_calls.get(call_id, [])
        call_results = trace_results.get(call_id, [])
        if len(calls) != 1:
            errors.append("captured trace must contain exactly one tool_call for the required tool_call_id")
        else:
            call = calls[0]
            if call.get("tool") != item["tool_name"]:
                errors.append("captured tool name does not match the required action")
            try:
                if _canonical_json(call.get("arguments")) != _canonical_json(item["tool_arguments"]):
                    errors.append("captured tool arguments do not match the independently expected arguments")
            except (TypeError, ValueError, OverflowError):
                errors.append("captured tool arguments are not strict JSON")
        if len(call_results) != 1:
            errors.append("captured trace must contain exactly one tool_result for the required tool_call_id")
        elif call_results[0].get("ok") is not True:
            errors.append("captured tool result is not explicitly successful")

        if not candidates:
            missing.append({"action_id": action_id, "tool_call_id": call_id})
            results.append({
                "action_id": action_id,
                "tool_call_id": call_id,
                "status": "missing_receipt",
                "verified": False,
                "errors": errors + ["required backend action receipt is missing"],
            })
            continue
        if len(candidates) > 1:
            duplicate_count += len(candidates) - 1
            errors.append("multiple backend receipts claim the same required run/task/action identity")
            invalid.append({"action_id": action_id, "tool_call_id": call_id, "errors": errors})
            results.append({
                "action_id": action_id,
                "tool_call_id": call_id,
                "status": "duplicate_receipts",
                "verified": False,
                "errors": errors,
            })
            continue

        receipt_report = verify_backend_action_receipt(
            candidates[0],
            expected_request=request,
            expected_policy=expected_policy,
            trusted_issuer_public_keys=trusted_issuer_public_keys,
            trusted_source_systems=trusted_source_systems,
        )
        if receipt_report.get("verified") is not True:
            errors.extend(receipt_report.get("errors", ["backend receipt verification failed"]))
        if errors:
            invalid.append({"action_id": action_id, "tool_call_id": call_id, "errors": errors})
            results.append({
                "action_id": action_id,
                "tool_call_id": call_id,
                "status": "invalid",
                "verified": False,
                "errors": errors,
            })
            continue

        verified_count += 1
        evidence = receipt_report.get("action_receipt", {})
        results.append({
            "action_id": action_id,
            "tool_call_id": call_id,
            "status": "verified",
            "verified": True,
            "outcome": receipt_report.get("outcome"),
            "transaction_id": evidence.get("transaction_id"),
            "resource_version_before": evidence.get("resource_version_before"),
            "resource_version_after": evidence.get("resource_version_after"),
        })

    if invalid or unclaimed or duplicate_count:
        status = "invalid"
    elif missing and verified_count:
        status = "partial"
    elif missing:
        status = "missing"
    else:
        status = "complete"

    return {
        "schema": "ghostcap.action-receipt-assurance.v1",
        "status": status,
        "required_action_count": len(requirements),
        "verified_action_count": verified_count,
        "missing_actions": missing,
        "invalid_actions": invalid,
        "unclaimed_receipt_count": unclaimed,
        "duplicate_receipt_count": duplicate_count,
        "scorer_report_signature_verified": True,
        "scorer_id": scorer_verification.get("scorer_id"),
        "scorer_key_id": scorer_verification.get("key_id"),
        "scorer_report_sha256": scorer_verification.get("report_sha256"),
        "actions": results,
        "execution_assured": bool(strict_success is True and status == "complete"),
        "task_strict_success": strict_success,
        "affects_strict_success": False,
        "interpretation": (
            "Execution assurance requires a passing task-contract score and exactly one "
            "verified backend receipt for every declared write action, correlated to one "
            "successful captured tool call. This report does not mutate strict_success."
        ),
    }


def attach_action_receipt_assurance(
    verification_report: Mapping[str, Any],
    **kwargs: Any,
) -> dict[str, Any]:
    """Attach a separate action-assurance result without changing strict_success."""
    if not isinstance(verification_report, Mapping):
        raise ValueError("verification_report must be a mapping")
    strict_success = verification_report.get("strict_success")
    augmented = dict(verification_report)
    augmented["action_receipt_assurance"] = verify_action_receipt_assurance(
        verification_report=verification_report,
        **kwargs,
    )
    if augmented.get("strict_success") is not strict_success:
        raise AssertionError("action receipt assurance must not mutate strict_success")
    return augmented
