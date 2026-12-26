"""GHOSTCAP v0.8 signed observer audit-chain verification."""
from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .capture_validation_v07 import evaluate_capture_v07

SIGNED_AUDIT_SCHEMA_VERSION = "0.8.0"
GENESIS_HASH = "0" * 64
EVENT_RECORD_FIELDS = {
    "model_request": "model_requests",
    "model_response": "model_responses",
    "tool_dispatch": "tool_dispatches",
    "tool_result": "tool_results",
}


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def public_key_id(public_key_bytes: bytes) -> str:
    return hashlib.sha256(public_key_bytes).hexdigest()


def verify_signed_audit_log(
    evidence: dict[str, Any],
    *,
    trusted_public_key_b64: str,
    expected_run_nonce: str,
) -> dict[str, Any]:
    """Verify Ed25519 signatures, hash chain, run binding, and record completeness.

    The public key and expected nonce must be pinned by the verifier outside the
    evidence envelope. A key identifier or public key supplied only in evidence
    is never accepted as a trust anchor.
    """
    errors: list[str] = []
    if not isinstance(evidence, dict):
        return {
            "valid": False,
            "event_count": 0,
            "head_hash": None,
            "key_id": None,
            "errors": ["evidence must be an object"],
        }

    run_id = evidence.get("run_id")
    run_nonce = evidence.get("run_nonce")
    if not isinstance(run_id, str) or not run_id:
        errors.append("evidence.run_id must be a non-empty string")
    if not isinstance(expected_run_nonce, str) or len(expected_run_nonce) < 32:
        errors.append("expected_run_nonce must be a high-entropy out-of-band value")
    if run_nonce != expected_run_nonce:
        errors.append("evidence run_nonce does not match the verifier's out-of-band nonce")

    try:
        public_bytes = base64.b64decode(trusted_public_key_b64, validate=True)
        if len(public_bytes) != 32:
            raise ValueError("Ed25519 public keys must be exactly 32 raw bytes")
        public_key = Ed25519PublicKey.from_public_bytes(public_bytes)
        key_id = public_key_id(public_bytes)
    except (TypeError, ValueError) as exc:
        return {
            "valid": False,
            "event_count": 0,
            "head_hash": None,
            "key_id": None,
            "errors": errors + [f"trusted public key is invalid: {exc}"],
        }

    events = evidence.get("audit_events")
    if not isinstance(events, list) or not events:
        errors.append("audit_events must be a non-empty signed event list")
        events = []

    previous_hash = GENESIS_HASH
    expected_sequence = 1
    grouped: dict[str, list[dict[str, Any]]] = {
        event_type: [] for event_type in EVENT_RECORD_FIELDS
    }
    for index, event in enumerate(events):
        prefix = f"audit_events[{index}]"
        if not isinstance(event, dict):
            errors.append(f"{prefix} must be an object")
            continue

        sequence = event.get("sequence")
        event_type = event.get("event_type")
        if not isinstance(sequence, int) or isinstance(sequence, bool):
            errors.append(f"{prefix}.sequence must be an integer")
        if not isinstance(event_type, str):
            errors.append(f"{prefix}.event_type must be a string")
        event_run_id = event.get("run_id")
        event_nonce = event.get("run_nonce")
        payload = event.get("payload")
        prior = event.get("previous_hash")
        supplied_hash = event.get("event_hash")
        signature_b64 = event.get("signature_ed25519")
        supplied_key_id = event.get("key_id")

        if sequence != expected_sequence:
            errors.append(
                f"{prefix}.sequence must be contiguous; expected {expected_sequence}"
            )
        expected_sequence += 1
        if event_run_id != run_id:
            errors.append(f"{prefix}.run_id does not match evidence.run_id")
        if event_nonce != expected_run_nonce:
            errors.append(f"{prefix}.run_nonce does not match the pinned nonce")
        if prior != previous_hash:
            errors.append(f"{prefix}.previous_hash breaks the audit chain")
        if supplied_key_id != key_id:
            errors.append(f"{prefix}.key_id does not match the pinned public key")

        unsigned = {
            "sequence": sequence,
            "event_type": event_type,
            "run_id": event_run_id,
            "run_nonce": event_nonce,
            "payload": payload,
            "previous_hash": prior,
        }
        try:
            computed_hash = hashlib.sha256(canonical_json(unsigned)).hexdigest()
        except (TypeError, ValueError) as exc:
            errors.append(f"{prefix} contains non-canonical JSON data: {exc}")
            computed_hash = None
        if computed_hash is None or supplied_hash != computed_hash:
            errors.append(f"{prefix}.event_hash does not match the canonical event content")

        try:
            signature = base64.b64decode(signature_b64, validate=True)
            if computed_hash is None:
                raise ValueError("event hash could not be computed")
            public_key.verify(signature, bytes.fromhex(computed_hash))
        except (TypeError, ValueError, InvalidSignature) as exc:
            errors.append(f"{prefix} Ed25519 signature verification failed: {type(exc).__name__}")

        if isinstance(event_type, str) and event_type in grouped and isinstance(payload, dict):
            grouped[event_type].append(payload)
        elif not isinstance(event_type, str) or event_type not in EVENT_RECORD_FIELDS:
            errors.append(f"{prefix}.event_type is unsupported")

        if isinstance(supplied_hash, str) and len(supplied_hash) == 64:
            previous_hash = supplied_hash
        else:
            previous_hash = "invalid"

    for event_type, evidence_field in EVENT_RECORD_FIELDS.items():
        records = evidence.get(evidence_field)
        if not isinstance(records, list):
            errors.append(f"evidence.{evidence_field} must be a list")
            continue
        if grouped[event_type] != records:
            errors.append(
                f"signed {event_type} events do not exactly cover evidence.{evidence_field}"
            )

    return {
        "valid": not errors,
        "event_count": len(events),
        "head_hash": previous_hash if events else None,
        "key_id": key_id,
        "errors": errors,
    }


def evaluate_capture_v08(
    contract: dict[str, Any],
    trace: list[dict[str, Any]],
    initial_state: dict[str, Any],
    final_state: dict[str, Any],
    evidence: dict[str, Any],
    trust_policy: dict[str, Any],
) -> dict[str, Any]:
    """Require v0.7 capture consistency plus authenticated v0.8 observer events."""
    capture_v07 = evaluate_capture_v07(
        contract,
        trace,
        initial_state,
        final_state,
        evidence,
        trust_policy,
    )
    pinned_policy = trust_policy if isinstance(trust_policy, dict) else {}
    audit = verify_signed_audit_log(
        evidence,
        trusted_public_key_b64=pinned_policy.get("observer_public_key_b64", ""),
        expected_run_nonce=pinned_policy.get("run_nonce", ""),
    )
    success = bool(capture_v07.get("capture_validated_success")) and audit["valid"]
    return {
        "capture_schema_version": "0.7.0",
        "signed_audit_schema_version": SIGNED_AUDIT_SCHEMA_VERSION,
        "trace_only_success": capture_v07["trace_only_success"],
        "capture_validated_success": capture_v07["capture_validated_success"],
        "signed_audit_valid": audit["valid"],
        "strict_success": success,
        "verdict_basis": "v0.6 trace score AND v0.7 capture evidence AND v0.8 signed audit chain",
        "trace_only_report": capture_v07["trace_only_report"],
        "capture_validation": capture_v07["capture_validation"],
        "signed_audit_validation": audit,
    }
