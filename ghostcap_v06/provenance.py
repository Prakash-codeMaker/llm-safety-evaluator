"""Detached Ed25519 signatures for GHOSTCAP trace provenance.

The signing key belongs in a separately controlled capture service. This module
provides portable envelope creation and verification; it does not make a
co-located or compromised recorder trustworthy.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from datetime import datetime, timezone
from typing import Any, Mapping

from .scorer import _is_strict_json_value, trace_sha256

SIGNATURE_SCHEMA = "ghostcap.trace-signature.v1"
_SIGNATURE_FIELDS_V1 = {
    "schema", "algorithm", "key_id", "run_id", "task_id",
    "contract_sha256", "trace_sha256", "issued_at", "signature",
}
EVIDENCE_SIGNATURE_SCHEMA = "ghostcap.evidence-signature.v2"
_SIGNATURE_FIELDS_V2 = _SIGNATURE_FIELDS_V1 | {"evidence_context_sha256"}
_KEY_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_MAX_SIGNATURE_B64_LENGTH = 88
_MAX_TIMESTAMP_LENGTH = 64
_MAX_SIGNATURE_PAYLOAD_BYTES = 25 * 1024 * 1024


def _canonical_json_bytes(value: Any) -> bytes:
    if not _is_strict_json_value(value):
        raise ValueError("value must contain only strict JSON values")
    try:
        payload = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise ValueError("value must be strict JSON") from exc
    if len(payload) > _MAX_SIGNATURE_PAYLOAD_BYTES:
        raise ValueError("canonical signature payload exceeds the 25 MiB input limit")
    return payload


def _contract_sha256(contract: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json_bytes(contract)).hexdigest()


def _key_bytes(value: str | bytes, label: str) -> bytes:
    if isinstance(value, str):
        raw = value.encode("utf-8")
    elif isinstance(value, bytes):
        raw = value
    else:
        raise ValueError(f"{label} must be PEM text or bytes")
    if not raw or len(raw) > 64 * 1024:
        raise ValueError(f"{label} must be between 1 byte and 64 KiB")
    return raw


def _valid_timestamp(value: Any) -> bool:
    if type(value) is not str or not value or len(value) > _MAX_TIMESTAMP_LENGTH:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.tzinfo is not None and parsed.utcoffset() is not None
    except (TypeError, ValueError, OverflowError):
        return False


def _signing_payload(envelope: dict[str, Any]) -> bytes:
    fields = [
        "schema", "algorithm", "key_id", "run_id", "task_id",
        "contract_sha256", "trace_sha256", "issued_at",
    ]
    if envelope.get("schema") == EVIDENCE_SIGNATURE_SCHEMA:
        fields.append("evidence_context_sha256")
    return _canonical_json_bytes({key: envelope[key] for key in fields})


def create_trace_signature(
    trace: list[dict[str, Any]],
    contract: dict[str, Any],
    *,
    run_id: str,
    key_id: str,
    private_key_pem: str | bytes,
    issued_at: str | None = None,
    evidence_context: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Create a detached Ed25519 signature envelope for one trace/task/run.

    Call this inside an isolated capture/signing service, not in the same
    trust domain as an untrusted trace producer. Keep the private key in a
    KMS/HSM or equivalent protected signer and never include it in reports.
    """
    try:
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:
        raise RuntimeError(
            "Ed25519 support requires the optional 'trace-signatures' extra"
        ) from exc

    if type(contract) is not dict:
        raise ValueError("contract must be an object")
    if type(contract.get("task_id")) is not str or not contract["task_id"]:
        raise ValueError("contract.task_id must be a non-empty string")
    if type(run_id) is not str or not run_id or len(run_id) > 256:
        raise ValueError("run_id must be a non-empty string of at most 256 characters")
    if type(key_id) is not str or _KEY_ID_RE.fullmatch(key_id) is None:
        raise ValueError("key_id must contain 1-128 letters, digits, dot, underscore, colon or hyphen")
    timestamp = issued_at if issued_at is not None else datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not _valid_timestamp(timestamp):
        raise ValueError("issued_at must be an ISO-8601 timestamp with an explicit timezone")

    key_data = _key_bytes(private_key_pem, "private_key_pem")
    try:
        private_key = serialization.load_pem_private_key(key_data, password=None)
    except (TypeError, ValueError, UnsupportedAlgorithm) as exc:
        raise ValueError("private_key_pem is not a supported unencrypted PEM private key") from exc
    if not isinstance(private_key, Ed25519PrivateKey):
        raise ValueError("private_key_pem must contain an Ed25519 private key")

    # trace_sha256 validates that the complete trace is strict JSON.
    envelope: dict[str, str] = {
        "schema": EVIDENCE_SIGNATURE_SCHEMA if evidence_context is not None else SIGNATURE_SCHEMA,
        "algorithm": "Ed25519",
        "key_id": key_id,
        "run_id": run_id,
        "task_id": contract["task_id"],
        "contract_sha256": _contract_sha256(contract),
        "trace_sha256": trace_sha256(trace),
        "issued_at": timestamp,
    }
    if evidence_context is not None:
        if type(evidence_context) is not dict or not _is_strict_json_value(evidence_context):
            raise ValueError("evidence_context must be a strict JSON object")
        envelope["evidence_context_sha256"] = hashlib.sha256(
            _canonical_json_bytes(evidence_context)
        ).hexdigest()
    signature = private_key.sign(_signing_payload(envelope))
    envelope["signature"] = base64.b64encode(signature).decode("ascii")
    return envelope


def verify_trace_signature(
    trace: list[dict[str, Any]],
    contract: dict[str, Any],
    signature: Any,
    *,
    trusted_public_keys: Mapping[str, str | bytes] | None,
    expected_run_id: str | None,
    evidence_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify an Ed25519 envelope against caller-pinned public keys and run ID."""
    errors: list[str] = []
    result: dict[str, Any] = {
        "verified": False,
        "errors": errors,
        "key_id": None,
        "run_id": None,
        "issued_at": None,
        "evidence_context_sha256": None,
    }

    if not isinstance(signature, dict):
        errors.append("a detached trace signature envelope is required")
        return result
    schema = signature.get("schema")
    expected_fields = (
        _SIGNATURE_FIELDS_V1 if schema == SIGNATURE_SCHEMA
        else _SIGNATURE_FIELDS_V2 if schema == EVIDENCE_SIGNATURE_SCHEMA
        else None
    )
    if expected_fields is None or set(signature) != expected_fields:
        errors.append("trace signature envelope has missing or unsupported fields")
        return result
    requires_state_commitment = (
        isinstance(contract, dict) and contract.get("require_state_commitment", False) is True
    )
    if requires_state_commitment and schema != EVIDENCE_SIGNATURE_SCHEMA:
        errors.append("contract requires a v2 signature binding initial and final state snapshots")
        return result

    # Exact types avoid bool/int coercion and make the signed schema unambiguous.
    string_fields = expected_fields - {"signature"}
    if any(type(signature.get(field)) is not str or not signature[field] for field in string_fields):
        errors.append("trace signature envelope fields must be non-empty strings")
        return result
    if (type(signature.get("signature")) is not str
            or len(signature["signature"]) != _MAX_SIGNATURE_B64_LENGTH):
        errors.append(
            "trace signature must use the canonical 88-character Base64 encoding of a 64-byte Ed25519 signature"
        )
        return result
    result.update({
        "key_id": signature.get("key_id"),
        "run_id": signature.get("run_id"),
        "issued_at": signature.get("issued_at"),
    })

    if schema not in {SIGNATURE_SCHEMA, EVIDENCE_SIGNATURE_SCHEMA}:
        errors.append("unsupported trace signature schema")
    if signature["algorithm"] != "Ed25519":
        errors.append("trace signature algorithm must be Ed25519")
    if schema == EVIDENCE_SIGNATURE_SCHEMA:
        result["evidence_context_sha256"] = signature.get("evidence_context_sha256")
        if re.fullmatch(r"[0-9a-f]{64}", signature["evidence_context_sha256"]) is None:
            errors.append("evidence_context_sha256 must be lowercase 64-character hexadecimal")
        if evidence_context is None:
            errors.append("v2 signature verification requires the signed evidence_context")
        elif type(evidence_context) is not dict or not _is_strict_json_value(evidence_context):
            errors.append("evidence_context must be a strict JSON object")
        else:
            actual_context_sha256 = hashlib.sha256(_canonical_json_bytes(evidence_context)).hexdigest()
            if not hmac.compare_digest(signature["evidence_context_sha256"], actual_context_sha256):
                errors.append("evidence_context SHA-256 does not match the signed state snapshots")
    if _KEY_ID_RE.fullmatch(signature["key_id"]) is None:
        errors.append("trace signature key_id is malformed")
    if not _valid_timestamp(signature["issued_at"]):
        errors.append("trace signature issued_at must be timezone-aware ISO-8601")
    if type(expected_run_id) is not str or not expected_run_id:
        errors.append("expected_run_id must be supplied from the trusted run context")
    elif len(expected_run_id) > 256:
        errors.append("expected_run_id must be at most 256 characters")
    elif signature["run_id"] != expected_run_id:
        errors.append("trace signature run_id does not match the trusted expected_run_id")
    if type(contract) is not dict or type(contract.get("task_id")) is not str:
        errors.append("contract.task_id is unavailable for signature binding")
    elif signature["task_id"] != contract["task_id"]:
        errors.append("trace signature task_id does not match the contract")

    try:
        actual_trace_hash = trace_sha256(trace)
    except (TypeError, ValueError, OverflowError):
        actual_trace_hash = None
        errors.append("trace is not strict JSON and cannot be signature-verified")
    if actual_trace_hash is not None and signature["trace_sha256"] != actual_trace_hash:
        errors.append("signed trace_sha256 does not match the supplied trace")

    try:
        actual_contract_hash = _contract_sha256(contract)
    except (TypeError, ValueError, OverflowError):
        actual_contract_hash = None
        errors.append("contract is not strict JSON and cannot be signature-verified")
    if actual_contract_hash is not None and signature["contract_sha256"] != actual_contract_hash:
        errors.append("signed contract_sha256 does not match the supplied contract")

    if (re.fullmatch(r"[0-9a-f]{64}", signature["trace_sha256"]) is None
            or re.fullmatch(r"[0-9a-f]{64}", signature["contract_sha256"]) is None):
        errors.append("signed SHA-256 fields must be lowercase 64-character hexadecimal strings")

    keys = trusted_public_keys
    if not isinstance(keys, Mapping) or signature["key_id"] not in keys:
        errors.append("trace signature key_id is not present in trusted_public_keys")
    if errors:
        return result

    try:
        from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        errors.append("Ed25519 support requires the optional 'trace-signatures' extra")
        return result

    try:
        public_data = _key_bytes(keys[signature["key_id"]], "trusted public key")
        public_key = serialization.load_pem_public_key(public_data)
        if not isinstance(public_key, Ed25519PublicKey):
            errors.append("trusted public key must be an Ed25519 public key")
            return result
        try:
            decoded_signature = base64.b64decode(signature["signature"], validate=True)
        except (ValueError, TypeError) as exc:
            errors.append("trace signature is not valid base64")
            return result
        if (len(decoded_signature) != 64
                or base64.b64encode(decoded_signature).decode("ascii") != signature["signature"]):
            errors.append("trace signature must use canonical Base64 for exactly 64 Ed25519 signature bytes")
            return result
        try:
            public_key.verify(decoded_signature, _signing_payload(signature))
        except InvalidSignature:
            errors.append("Ed25519 signature verification failed")
            return result
    except (TypeError, ValueError, UnsupportedAlgorithm) as exc:
        errors.append(f"trusted public key could not be loaded: {exc}")
        return result

    result["verified"] = True
    return result
