"""Signed scorer reports bound to one task, contract, trace and run.

The scorer signs its exact JSON report with an Ed25519 key. Verifiers must pin
both the scorer identity and its key out of band. A valid signature proves
which trusted scorer key signed the report; it does not prove the scorer was
correct, uncompromised, or honest about the capture signer.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from .scorer import SCHEMA_VERSION, contract_sha256, trace_sha256

SCORER_REPORT_SCHEMA = "ghostcap.signed-scorer-report.v1"
_SCORER_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}")
_KEY_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
MAX_SIGNED_REPORT_BYTES = 25 * 1024 * 1024
_MAX_JSON_DEPTH = 128
_MAX_IDENTIFIER_LENGTH = 256
_MAX_TIMESTAMP_LENGTH = 64
_PAYLOAD_FIELDS = {
    "schema",
    "algorithm",
    "scorer_id",
    "key_id",
    "run_id",
    "task_id",
    "contract_sha256",
    "trace_sha256",
    "report_sha256",
    "issued_at",
}


def _strict_json(value: Any) -> bool:
    """Validate JSON-compatible values without recursive Python traversal.

    A bounded, iterative walk rejects cycles and pathological nesting before
    the JSON encoder sees attacker-controlled object graphs.
    """
    pending = [(value, 0, False)]
    active_containers: set[int] = set()
    while pending:
        current, depth, leaving = pending.pop()
        if leaving:
            active_containers.remove(id(current))
            continue
        if current is None or type(current) in (str, bool, int):
            continue
        if type(current) is float:
            if not math.isfinite(current):
                return False
            continue
        if type(current) not in (list, dict) or depth > _MAX_JSON_DEPTH:
            return False
        identity = id(current)
        if identity in active_containers:
            return False
        active_containers.add(identity)
        pending.append((current, depth, True))
        if type(current) is dict:
            for key, child in current.items():
                if type(key) is not str:
                    return False
                pending.append((child, depth + 1, False))
        else:
            pending.extend((child, depth + 1, False) for child in current)
    return True


def _canonical_json_bytes(value: Any) -> bytes:
    if not _strict_json(value):
        raise ValueError("value must contain only strict JSON values")
    try:
        encoded = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise ValueError("value must be canonical strict JSON") from exc
    if len(encoded) > MAX_SIGNED_REPORT_BYTES:
        raise ValueError("canonical scorer report exceeds the 25 MiB input limit")
    return encoded


def _key_bytes(value: str | bytes, label: str) -> bytes:
    if isinstance(value, str):
        raw = value.encode("utf-8")
    elif type(value) is bytes:
        raw = value
    else:
        raise ValueError(f"{label} must be PEM text or bytes")
    if not raw or len(raw) > 64 * 1024:
        raise ValueError(f"{label} must be between 1 byte and 64 KiB")
    return raw


def _load_private_key(pem: str | bytes):
    try:
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:
        raise RuntimeError("scorer report signing requires the optional trace-signatures extra") from exc
    try:
        key = serialization.load_pem_private_key(_key_bytes(pem, "scorer private key"), password=None)
    except (TypeError, ValueError, UnsupportedAlgorithm) as exc:
        raise ValueError("scorer private key is not a supported unencrypted PEM key") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("scorer private key must be Ed25519")
    return key


def _load_public_key(pem: str | bytes):
    try:
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise RuntimeError("scorer report verification requires the optional trace-signatures extra") from exc
    try:
        key = serialization.load_pem_public_key(_key_bytes(pem, "trusted scorer public key"))
    except (TypeError, ValueError, UnsupportedAlgorithm) as exc:
        raise ValueError("trusted scorer public key is not a supported PEM key") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("trusted scorer public key must be Ed25519")
    return key


def _valid_timestamp(value: Any) -> bool:
    if type(value) is not str or not value or len(value) > _MAX_TIMESTAMP_LENGTH:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.tzinfo is not None and parsed.utcoffset() is not None
    except (TypeError, ValueError, OverflowError):
        return False


def _validate_report_binding(
    report: Any,
    *,
    run_id: str,
    contract: dict[str, Any],
    captured_trace: list[dict[str, Any]],
) -> tuple[str, str, str]:
    if type(report) is not dict or not _strict_json(report):
        raise ValueError("scorer report must be a strict-JSON object")
    if report.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("scorer report schema_version is unsupported")
    task_id = contract.get("task_id") if type(contract) is dict else None
    if type(task_id) is not str or not task_id or len(task_id) > _MAX_IDENTIFIER_LENGTH:
        raise ValueError("contract.task_id must be a non-empty string of at most 256 characters")
    if type(run_id) is not str or not run_id or len(run_id) > _MAX_IDENTIFIER_LENGTH:
        raise ValueError("run_id must be a non-empty string of at most 256 characters")
    if report.get("task_id") != task_id:
        raise ValueError("scorer report task_id does not match the independently supplied contract")
    if type(report.get("strict_success")) is not bool:
        raise ValueError("scorer report must contain an explicit boolean strict_success")
    if report.get("trace_signature_verified") is not True:
        raise ValueError("scorer report must show a verified capture trace signature")
    if report.get("trace_signature_run_id") != run_id:
        raise ValueError("scorer report trace signature is not bound to the expected run ID")
    if type(report.get("trace_signature_key_id")) is not str or not report["trace_signature_key_id"]:
        raise ValueError("scorer report must identify the verified capture signing key")

    try:
        contract_digest = contract_sha256(contract)
        trace_digest = trace_sha256(captured_trace)
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise ValueError("contract and captured trace must be canonical strict JSON") from exc
    if report.get("contract_sha256") != contract_digest:
        raise ValueError("scorer report contract_sha256 does not match the supplied contract")
    if report.get("trace_sha256") != trace_digest:
        raise ValueError("scorer report trace_sha256 does not match the supplied captured trace")
    return task_id, contract_digest, trace_digest


def _payload(envelope: Mapping[str, Any]) -> bytes:
    return _canonical_json_bytes({field: envelope[field] for field in _PAYLOAD_FIELDS})


def create_signed_scorer_report(
    report: dict[str, Any],
    *,
    scorer_id: str,
    key_id: str,
    run_id: str,
    contract: dict[str, Any],
    captured_trace: list[dict[str, Any]],
    private_key_pem: str | bytes,
    issued_at: str | None = None,
) -> dict[str, Any]:
    """Return an Ed25519-signed package containing the exact scorer report.

    The scorer private key must be held by the scorer service, separately from
    the agent, trace producer, and resource-owning backend. The report must
    already record that its capture trace signature was successfully verified.
    """
    if type(scorer_id) is not str or _SCORER_ID_RE.fullmatch(scorer_id) is None:
        raise ValueError("scorer_id is malformed")
    if type(key_id) is not str or _KEY_ID_RE.fullmatch(key_id) is None:
        raise ValueError("key_id is malformed")
    task_id, contract_digest, trace_digest = _validate_report_binding(
        report,
        run_id=run_id,
        contract=contract,
        captured_trace=captured_trace,
    )
    timestamp = issued_at if issued_at is not None else datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not _valid_timestamp(timestamp):
        raise ValueError("issued_at must be a timezone-aware ISO-8601 timestamp")
    report_digest = hashlib.sha256(_canonical_json_bytes(report)).hexdigest()
    envelope: dict[str, Any] = {
        "schema": SCORER_REPORT_SCHEMA,
        "algorithm": "Ed25519",
        "scorer_id": scorer_id,
        "key_id": key_id,
        "run_id": run_id,
        "task_id": task_id,
        "contract_sha256": contract_digest,
        "trace_sha256": trace_digest,
        "report_sha256": report_digest,
        "issued_at": timestamp,
        "report": report,
    }
    private_key = _load_private_key(private_key_pem)
    envelope["signature"] = base64.b64encode(private_key.sign(_payload(envelope))).decode("ascii")
    return envelope


def verify_signed_scorer_report(
    signed_report: Any,
    *,
    trusted_scorer_public_keys: Mapping[str, Mapping[str, str | bytes]],
    expected_scorer_id: str,
    expected_run_id: str,
    expected_task_id: str,
    expected_contract_sha256: str,
    captured_trace: list[dict[str, Any]],
) -> dict[str, Any]:
    """Verify identity, signature, report digest and independent run evidence.

    Trusted keys are indexed by scorer identity and then key ID. Both the
    expected scorer identity and run ID must come from trusted configuration or
    control-plane context, never from the submitted envelope.
    """
    errors: list[str] = []
    result: dict[str, Any] = {
        "verified": False,
        "errors": errors,
        "scorer_id": None,
        "key_id": None,
        "run_id": None,
        "task_id": None,
        "contract_sha256": None,
        "trace_sha256": None,
        "report_sha256": None,
        "issued_at": None,
    }
    report = signed_report.get("report") if type(signed_report) is dict else None
    expected_trace_digest = None
    if type(expected_scorer_id) is not str or _SCORER_ID_RE.fullmatch(expected_scorer_id) is None:
        errors.append("expected_scorer_id must be independently supplied and well-formed")
    if type(expected_run_id) is not str or not expected_run_id or len(expected_run_id) > 256:
        errors.append("expected_run_id must be independently supplied")
    if type(expected_task_id) is not str or not expected_task_id or len(expected_task_id) > _MAX_IDENTIFIER_LENGTH:
        errors.append("expected_task_id must be independently supplied and at most 256 characters")
    if type(expected_contract_sha256) is not str or _SHA256_RE.fullmatch(expected_contract_sha256) is None:
        errors.append("expected_contract_sha256 must be an independently supplied lowercase SHA-256")
    try:
        expected_trace_digest = trace_sha256(captured_trace)
    except (TypeError, ValueError, OverflowError, RecursionError):
        errors.append("captured_trace must be canonical strict JSON")

    if type(report) is not dict or not _strict_json(report):
        errors.append("signed scorer report body must be a strict-JSON object")
    else:
        if report.get("schema_version") != SCHEMA_VERSION:
            errors.append("signed scorer report schema_version is unsupported")
        if report.get("task_id") != expected_task_id:
            errors.append("scorer report task_id does not match independently expected task")
        if report.get("contract_sha256") != expected_contract_sha256:
            errors.append("scorer report contract_sha256 does not match independently expected contract")
        if expected_trace_digest is not None and report.get("trace_sha256") != expected_trace_digest:
            errors.append("scorer report trace_sha256 does not match independently captured trace")
        if type(report.get("strict_success")) is not bool:
            errors.append("scorer report must contain an explicit boolean strict_success")
        if report.get("trace_signature_verified") is not True:
            errors.append("scorer report must show a verified capture trace signature")
        if report.get("trace_signature_run_id") != expected_run_id:
            errors.append("scorer report capture signature is not bound to expected_run_id")
        if type(report.get("trace_signature_key_id")) is not str or not report["trace_signature_key_id"]:
            errors.append("scorer report must identify the verified capture signing key")

    if type(signed_report) is not dict or set(signed_report) != _PAYLOAD_FIELDS | {"report", "signature"}:
        errors.append("signed scorer report has missing or unsupported fields")
        return result
    result.update({
        "scorer_id": signed_report.get("scorer_id"),
        "key_id": signed_report.get("key_id"),
        "run_id": signed_report.get("run_id"),
        "task_id": signed_report.get("task_id"),
        "contract_sha256": signed_report.get("contract_sha256"),
        "trace_sha256": signed_report.get("trace_sha256"),
        "report_sha256": signed_report.get("report_sha256"),
        "issued_at": signed_report.get("issued_at"),
    })
    if signed_report.get("schema") != SCORER_REPORT_SCHEMA or signed_report.get("algorithm") != "Ed25519":
        errors.append("signed scorer report schema or algorithm is unsupported")

    scorer_id = signed_report.get("scorer_id")
    key_id = signed_report.get("key_id")
    if type(expected_scorer_id) is str and _SCORER_ID_RE.fullmatch(expected_scorer_id) is not None and scorer_id != expected_scorer_id:
        errors.append("signed scorer report scorer_id does not match expected_scorer_id")
    if type(scorer_id) is not str or _SCORER_ID_RE.fullmatch(scorer_id) is None:
        errors.append("signed scorer report scorer_id is malformed")
    if type(key_id) is not str or _KEY_ID_RE.fullmatch(key_id) is None:
        errors.append("signed scorer report key_id is malformed")
    if type(expected_run_id) is not str or not expected_run_id or signed_report.get("run_id") != expected_run_id:
        errors.append("signed scorer report run_id does not match independently supplied expected_run_id")

    expected_claims = {
        "task_id": expected_task_id,
        "contract_sha256": expected_contract_sha256,
        "trace_sha256": expected_trace_digest,
    }
    for field, expected in expected_claims.items():
        if expected is not None and signed_report.get(field) != expected:
            errors.append(f"signed scorer report {field} does not match independent evidence")

    for field in ("task_id", "run_id"):
        value = signed_report.get(field)
        if type(value) is not str or not value or len(value) > _MAX_IDENTIFIER_LENGTH:
            errors.append(f"signed scorer report {field} must be a non-empty string of at most 256 characters")
    if type(signed_report.get("issued_at")) is not str or not signed_report["issued_at"]:
        errors.append("signed scorer report issued_at must be a non-empty string")
    signature_text = signed_report.get("signature")
    if type(signature_text) is not str or len(signature_text) != 88:
        errors.append("signed scorer report signature must be the canonical 88-character encoding of a 64-byte Ed25519 signature")
    for field in ("contract_sha256", "trace_sha256", "report_sha256"):
        if type(signed_report.get(field)) is not str or _SHA256_RE.fullmatch(signed_report[field]) is None:
            errors.append(f"signed scorer report {field} must be lowercase 64-character SHA-256")
    if not _valid_timestamp(signed_report.get("issued_at")):
        errors.append("signed scorer report issued_at must be timezone-aware ISO-8601")

    report = signed_report.get("report")
    try:
        actual_report_digest = hashlib.sha256(_canonical_json_bytes(report)).hexdigest()
    except (TypeError, ValueError, OverflowError):
        actual_report_digest = None
        errors.append("signed scorer report body must be canonical strict JSON")
    if actual_report_digest is not None and signed_report.get("report_sha256") != actual_report_digest:
        errors.append("signed scorer report body SHA-256 does not match report_sha256")

    if type(expected_scorer_id) is str and isinstance(trusted_scorer_public_keys, Mapping):
        signer_keys = trusted_scorer_public_keys.get(expected_scorer_id)
    else:
        signer_keys = None
    if not isinstance(signer_keys, Mapping) or type(key_id) is not str or key_id not in signer_keys:
        errors.append("scorer/key pair is not present in trusted_scorer_public_keys")
    if errors:
        return result

    try:
        from cryptography.exceptions import InvalidSignature
        signature = base64.b64decode(signed_report["signature"], validate=True)
        if len(signature) != 64 or base64.b64encode(signature).decode("ascii") != signed_report["signature"]:
            raise ValueError("Ed25519 signature must use canonical base64 for exactly 64 bytes")
        public_key = _load_public_key(signer_keys[key_id])
        public_key.verify(signature, _payload(signed_report))
    except ImportError as exc:
        errors.append("scorer report verification requires the optional trace-signatures extra")
        return result
    except InvalidSignature:
        errors.append("signed scorer report Ed25519 signature is invalid")
        return result
    except (TypeError, ValueError, RuntimeError) as exc:
        errors.append(f"signed scorer report could not be verified: {exc}")
        return result

    result["verified"] = True
    result["report"] = report
    return result
