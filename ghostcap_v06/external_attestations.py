"""Signed, independently sourced attestations for external GHOSTCAP actions.

An attestation authenticates an issuer's statement about an external record.
It does not prove that the issuer is honest or that its source is authoritative;
callers must pin issuer keys and bind issuers to allowed source systems out of band.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import math
import re
import sys
from collections.abc import Collection, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

ATTESTATION_SCHEMA = "ghostcap.external-action-attestation.v1"
MAX_EVIDENCE_BYTES = 1024 * 1024
_ID_RE = re.compile(r"[A-Za-z0-9._:/-]{1,256}")
_KEY_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_TIMESTAMP_SEMANTICS = {
    "provider_event_time",
    "provider_record_time",
    "auditor_observation_time",
    "unknown",
}
_OUTCOMES = {"succeeded", "failed", "rejected", "pending", "canceled", "reversed", "unknown"}
_FIELDS = {
    "schema", "algorithm", "issuer_id", "key_id", "source_system",
    "attestation_id", "source_record_id", "run_id", "task_id", "action_id",
    "source_timestamp", "source_timestamp_semantics", "outcome",
    "evidence_sha256", "issued_at",
}


def _strict_json(value: Any) -> bool:
    if value is None or type(value) in (str, bool, int):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_strict_json(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _strict_json(item) for key, item in value.items())
    return False


def _canonical(value: Any) -> bytes:
    if not _strict_json(value):
        raise ValueError("value must contain only strict JSON values")
    try:
        result = json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("value must be canonical strict JSON") from exc
    if len(result) > MAX_EVIDENCE_BYTES:
        raise ValueError(f"canonical evidence exceeds {MAX_EVIDENCE_BYTES} bytes")
    return result


def _identifier(value: Any, label: str) -> str:
    if type(value) is not str or _ID_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be 1-256 safe identifier characters")
    return value


def _timestamp(value: Any, label: str) -> str:
    if type(value) is not str or not value:
        raise ValueError(f"{label} must be a timezone-aware ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label} must be a timezone-aware ISO-8601 timestamp") from None
    return value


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


def _load_private_key(pem: str | bytes):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:
        raise RuntimeError("attestation signing requires the optional trace-signatures extra") from exc
    try:
        key = serialization.load_pem_private_key(_key_bytes(pem, "private_key_pem"), password=None)
    except (TypeError, ValueError) as exc:
        raise ValueError("private_key_pem is not a supported unencrypted PEM key") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("private_key_pem must contain an Ed25519 private key")
    return key


def _load_public_key(pem: str | bytes):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise RuntimeError("attestation verification requires the optional trace-signatures extra") from exc
    try:
        key = serialization.load_pem_public_key(_key_bytes(pem, "trusted issuer public key"))
    except (TypeError, ValueError) as exc:
        raise ValueError("trusted issuer public key is not a supported PEM key") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("trusted issuer public key must be Ed25519")
    return key


def _payload(envelope: dict[str, Any]) -> bytes:
    return _canonical({field: envelope[field] for field in _FIELDS})


def create_external_attestation(
    evidence: dict[str, Any],
    *,
    issuer_id: str,
    key_id: str,
    source_system: str,
    attestation_id: str,
    source_record_id: str,
    run_id: str,
    task_id: str,
    action_id: str,
    source_timestamp: str,
    source_timestamp_semantics: str,
    outcome: str,
    private_key_pem: str | bytes,
    issued_at: str | None = None,
) -> dict[str, Any]:
    """Create an issuer-signed envelope around one external evidence object.

    The private key must be held by the provider/auditor trust domain, not the
    agent runtime or a process that can freely fabricate the source record.
    """
    if type(evidence) is not dict:
        raise ValueError("evidence must be a JSON object")
    evidence_bytes = _canonical(evidence)
    if type(key_id) is not str or _KEY_ID_RE.fullmatch(key_id) is None:
        raise ValueError("key_id must contain 1-128 safe characters")
    if type(source_timestamp_semantics) is not str or source_timestamp_semantics not in _TIMESTAMP_SEMANTICS:
        raise ValueError("unsupported source_timestamp_semantics")
    if type(outcome) is not str or outcome not in _OUTCOMES:
        raise ValueError("unsupported external outcome")
    issued = _timestamp(
        issued_at if issued_at is not None else datetime.now().astimezone().isoformat(timespec="seconds"),
        "issued_at",
    )
    envelope: dict[str, Any] = {
        "schema": ATTESTATION_SCHEMA,
        "algorithm": "Ed25519",
        "issuer_id": _identifier(issuer_id, "issuer_id"),
        "key_id": key_id,
        "source_system": _identifier(source_system, "source_system"),
        "attestation_id": _identifier(attestation_id, "attestation_id"),
        "source_record_id": _identifier(source_record_id, "source_record_id"),
        "run_id": _identifier(run_id, "run_id"),
        "task_id": _identifier(task_id, "task_id"),
        "action_id": _identifier(action_id, "action_id"),
        "source_timestamp": _timestamp(source_timestamp, "source_timestamp"),
        "source_timestamp_semantics": source_timestamp_semantics,
        "outcome": outcome,
        "evidence_sha256": hashlib.sha256(evidence_bytes).hexdigest(),
        "issued_at": issued,
    }
    signature = _load_private_key(private_key_pem).sign(_payload(envelope))
    envelope["signature"] = base64.b64encode(signature).decode("ascii")
    return {"attestation": envelope, "evidence": evidence}


def verify_external_attestation(
    package: Any,
    *,
    trusted_issuer_public_keys: Mapping[str, Mapping[str, str | bytes]],
    trusted_source_systems: Mapping[str, Collection[str]],
    expected_run_id: str,
    expected_task_id: str,
    expected_action_id: str,
    seen_attestation_ids: Collection[str] | None = None,
    seen_source_record_ids: Collection[str] | None = None,
) -> dict[str, Any]:
    """Verify signature, source authorization, exact action context and replay hints.

    Replay protection is only as durable as the caller's persisted seen-ID sets.
    Timestamps are syntax-checked; they are not trusted timestamps or freshness proof.
    """
    errors: list[str] = []
    result: dict[str, Any] = {
        "verified": False,
        "errors": errors,
        "issuer_id": None,
        "key_id": None,
        "source_system": None,
        "attestation_id": None,
        "source_record_id": None,
        "run_id": None,
        "task_id": None,
        "action_id": None,
        "source_timestamp": None,
        "source_timestamp_semantics": None,
        "outcome": None,
        "evidence_sha256": None,
    }
    if type(package) is not dict or set(package) != {"attestation", "evidence"}:
        errors.append("attestation package must contain exactly attestation and evidence")
        return result
    envelope = package["attestation"]
    evidence = package["evidence"]
    if type(envelope) is not dict or set(envelope) != _FIELDS | {"signature"}:
        errors.append("attestation envelope has missing or unsupported fields")
        return result
    if type(evidence) is not dict or not _strict_json(evidence):
        errors.append("external evidence must be a strict JSON object")
        return result

    string_fields = _FIELDS
    if any(type(envelope.get(name)) is not str or not envelope[name] for name in string_fields):
        errors.append("attestation envelope fields must be non-empty strings")
        return result
    result.update({name: envelope[name] for name in result if name in envelope})
    if envelope["schema"] != ATTESTATION_SCHEMA or envelope["algorithm"] != "Ed25519":
        errors.append("attestation schema or algorithm is unsupported")
    if _KEY_ID_RE.fullmatch(envelope["key_id"]) is None:
        errors.append("attestation key_id is malformed")
    for name in ("issuer_id", "source_system", "attestation_id", "source_record_id",
                 "run_id", "task_id", "action_id"):
        if _ID_RE.fullmatch(envelope[name]) is None:
            errors.append(f"attestation {name} is malformed")
    if envelope["source_timestamp_semantics"] not in _TIMESTAMP_SEMANTICS:
        errors.append("source_timestamp_semantics is unsupported")
    if envelope["outcome"] not in _OUTCOMES:
        errors.append("external outcome is unsupported")
    try:
        _timestamp(envelope["source_timestamp"], "source_timestamp")
        _timestamp(envelope["issued_at"], "issued_at")
    except ValueError as exc:
        errors.append(str(exc))
    if type(expected_run_id) is not str or not expected_run_id or envelope["run_id"] != expected_run_id:
        errors.append("attestation run_id does not match independently supplied expected_run_id")
    if type(expected_task_id) is not str or not expected_task_id or envelope["task_id"] != expected_task_id:
        errors.append("attestation task_id does not match independently supplied expected_task_id")
    if type(expected_action_id) is not str or not expected_action_id or envelope["action_id"] != expected_action_id:
        errors.append("attestation action_id does not match independently supplied expected_action_id")
    if (seen_attestation_ids is not None and envelope["attestation_id"] in seen_attestation_ids):
        errors.append("attestation_id has already been observed")
    if (seen_source_record_ids is not None and envelope["source_record_id"] in seen_source_record_ids):
        errors.append("source_record_id has already been observed")
    if re.fullmatch(r"[0-9a-f]{64}", envelope["evidence_sha256"]) is None:
        errors.append("evidence_sha256 must be lowercase 64-character hexadecimal")
    else:
        try:
            actual_digest = hashlib.sha256(_canonical(evidence)).hexdigest()
            if not hmac.compare_digest(envelope["evidence_sha256"], actual_digest):
                errors.append("external evidence SHA-256 does not match the signed envelope")
        except ValueError as exc:
            errors.append(str(exc))

    issuer_keys = trusted_issuer_public_keys.get(envelope["issuer_id"]) if isinstance(trusted_issuer_public_keys, Mapping) else None
    if not isinstance(issuer_keys, Mapping) or envelope["key_id"] not in issuer_keys:
        errors.append("issuer/key pair is not present in independently trusted issuer keys")
    allowed_sources = trusted_source_systems.get(envelope["issuer_id"]) if isinstance(trusted_source_systems, Mapping) else None
    if (not isinstance(allowed_sources, Collection)
            or isinstance(allowed_sources, (str, bytes))
            or envelope["source_system"] not in allowed_sources):
        errors.append("issuer is not trusted to attest this source_system")
    if type(envelope.get("signature")) is not str or not envelope["signature"]:
        errors.append("attestation signature must be a non-empty base64 string")
    if errors:
        return result

    try:
        from cryptography.exceptions import InvalidSignature
        signature = base64.b64decode(envelope["signature"], validate=True)
        if len(signature) != 64:
            raise ValueError("Ed25519 signatures must decode to exactly 64 bytes")
        _load_public_key(issuer_keys[envelope["key_id"]]).verify(signature, _payload(envelope))
    except (InvalidSignature, ValueError, TypeError) as exc:
        errors.append(f"external attestation signature verification failed: {exc}")
        return result

    result["verified"] = True
    result["timestamp_trust"] = "untrusted_source_clock"
    result["claim_boundary"] = (
        "The pinned issuer signed this source-linked statement; this does not "
        "independently prove issuer honesty or source-system truth."
    )
    return result


def evaluate_external_corroboration(
    required_action_ids: list[str],
    verification_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Summarize coverage and conflicts without changing task-contract success."""
    if type(required_action_ids) is not list or any(
        type(item) is not str or _ID_RE.fullmatch(item) is None for item in required_action_ids
    ):
        raise ValueError("required_action_ids must be a list of safe action identifiers")
    if len(set(required_action_ids)) != len(required_action_ids):
        raise ValueError("required_action_ids must not contain duplicates")
    if type(verification_results) is not list or any(type(item) is not dict for item in verification_results):
        raise ValueError("verification_results must be a list of verification result objects")

    verified_by_action: dict[str, list[dict[str, Any]]] = {item: [] for item in required_action_ids}
    for item in verification_results:
        action_id = item.get("action_id")
        outcome = item.get("outcome")
        if (item.get("verified") is True and type(action_id) is str
                and action_id in verified_by_action and type(outcome) is str
                and outcome in _OUTCOMES):
            verified_by_action[action_id].append(item)

    actions: dict[str, Any] = {}
    missing: list[str] = []
    conflicts: list[str] = []
    for action_id, items in verified_by_action.items():
        outcomes = sorted({item.get("outcome") for item in items})
        if not items:
            status = "missing"
            missing.append(action_id)
        elif len(outcomes) > 1:
            status = "conflict"
            conflicts.append(action_id)
        elif outcomes[0] == "succeeded":
            status = "corroborated_succeeded"
        else:
            status = "corroborated_non_success"
        actions[action_id] = {
            "status": status,
            "verified_attestation_count": len(items),
            "observed_outcomes": outcomes,
        }

    if not required_action_ids:
        overall = "not_configured"
    elif conflicts:
        overall = "conflict"
    elif missing:
        overall = "partial"
    else:
        overall = "complete"
    return {
        "schema": "ghostcap.external-corroboration-report.v1",
        "status": overall,
        "required_action_count": len(required_action_ids),
        "covered_action_count": sum(bool(items) for items in verified_by_action.values()),
        "missing_action_ids": missing,
        "conflicting_action_ids": conflicts,
        "actions": actions,
        "affects_strict_success": False,
        "interpretation": (
            "Coverage describes signed external observations only. A corroborated "
            "non-success is evidence of a failed/rejected/pending/reversed outcome, "
            "not task success. This report never changes the GHOSTCAP strict_success field."
        ),
    }


def attach_external_corroboration(
    verification_report: dict[str, Any],
    required_action_ids: list[str],
    verification_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return a report copy with a separate corroboration section.

    The original strict_success value is carried through unchanged; external
    evidence can expose disagreements but cannot turn a task pass or failure
    into a different scorer result.
    """
    if type(verification_report) is not dict:
        raise ValueError("verification_report must be an object")
    augmented = dict(verification_report)
    strict_success = verification_report.get("strict_success")
    augmented["external_corroboration"] = evaluate_external_corroboration(
        required_action_ids, verification_results,
    )
    if augmented.get("strict_success") is not strict_success:
        raise AssertionError("external corroboration must not mutate strict_success")
    return augmented


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghostcap-verify-attestation",
        description="Verify a signed external-action attestation against pinned issuer/source trust.",
    )
    parser.add_argument("--attestation", required=True, type=Path, help="JSON package containing attestation and evidence")
    parser.add_argument("--expected-run-id", required=True)
    parser.add_argument("--expected-task-id", required=True)
    parser.add_argument("--expected-action-id", required=True)
    parser.add_argument(
        "--trusted-issuer-public-key", action="append", default=[],
        metavar="ISSUER:KEY_ID=PEM_PATH",
    )
    parser.add_argument(
        "--trusted-source-system", action="append", default=[],
        metavar="ISSUER=SOURCE_SYSTEM",
    )
    parser.add_argument("--out", type=Path)
    parser.add_argument("--quiet", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        package = json.loads(
            args.attestation.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"invalid JSON constant: {value}")),
        )
        if type(package) is not dict:
            raise ValueError("attestation package must be a JSON object")
        keys: dict[str, dict[str, bytes]] = {}
        for item in args.trusted_issuer_public_key:
            if "=" not in item or ":" not in item.split("=", 1)[0]:
                raise ValueError("trusted issuer key must use ISSUER:KEY_ID=PEM_PATH")
            identity, path = item.split("=", 1)
            issuer, key_id = identity.split(":", 1)
            if issuer in keys and key_id in keys[issuer]:
                raise ValueError("duplicate trusted issuer key assignment")
            keys.setdefault(issuer, {})[key_id] = Path(path).read_bytes()
        sources: dict[str, set[str]] = {}
        for item in args.trusted_source_system:
            if "=" not in item:
                raise ValueError("trusted source must use ISSUER=SOURCE_SYSTEM")
            issuer, source = item.split("=", 1)
            sources.setdefault(issuer, set()).add(source)
        report = verify_external_attestation(
            package,
            trusted_issuer_public_keys=keys,
            trusted_source_systems=sources,
            expected_run_id=args.expected_run_id,
            expected_task_id=args.expected_task_id,
            expected_action_id=args.expected_action_id,
        )
        encoded = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        if args.out:
            args.out.write_text(encoded, encoding="utf-8")
        if not args.quiet:
            sys.stdout.write(encoded)
        return 0 if report["verified"] else 1
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, RuntimeError) as exc:
        if not args.quiet:
            sys.stderr.write(f"ghostcap-verify-attestation: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
