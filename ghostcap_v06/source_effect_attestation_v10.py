"""Independent source-system effect receipts for GHOSTCAP v1.0.

This layer complements the gateway's v0.8 signed chain and v0.9 durable
checkpoint. It deliberately requires a *different* Ed25519 key, pinned by
the verifier outside run evidence, for per-call source-system observations.

A valid signature proves possession of the separately pinned key. It does not,
by itself, prove organizational independence, observer honesty, or that a
coverage manifest includes every relevant external system. Those remain
explicit trust-policy and deployment responsibilities.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
from datetime import datetime
from typing import Any

SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION = "1.0.0"
RECEIPT_PAYLOAD_FIELDS = frozenset({
    "schema_version",
    "receipt_id",
    "run_id",
    "run_nonce",
    "call_id",
    "tool_name",
    "dispatch_sha256",
    "arguments_sha256",
    "tool_result_sha256",
    "observer_id",
    "observer_version",
    "source_system_id",
    "source_boundary",
    "scope_manifest_sha256",
    "coverage_status",
    "source_cursor_before",
    "source_cursor_after",
    "source_transaction_id",
    "source_watermark",
    "observation_closed",
    "observation_started_utc",
    "observation_ended_utc",
    "effects",
})
RECEIPT_ENVELOPE_FIELDS = frozenset({
    "payload", "payload_sha256", "signature_ed25519", "key_id",
})


def canonical_bytes(value: Any) -> bytes:
    """Serialize JSON deterministically; reject NaN and non-JSON values."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def canonical_sha256(value: Any) -> str:
    """Return SHA-256 over canonical JSON bytes."""
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def source_dispatch_binding(dispatch: dict[str, Any]) -> dict[str, Any]:
    """Return the exact producer dispatch fields a source receipt must bind."""
    return {
        "run_id": dispatch.get("run_id"),
        "call_id": dispatch.get("call_id"),
        "tool": dispatch.get("tool"),
        "arguments": dispatch.get("arguments"),
        "model_request_id": dispatch.get("model_request_id"),
        "model_turn_index": dispatch.get("model_turn_index"),
    }


def source_dispatch_sha256(dispatch: dict[str, Any]) -> str:
    """Digest the call identity, tool, arguments and originating model turn."""
    return canonical_sha256(source_dispatch_binding(dispatch))


def _public_key_bytes(signing_key: Any) -> bytes:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if not isinstance(signing_key, Ed25519PrivateKey):
        raise TypeError("signing_key must be an Ed25519PrivateKey")
    return signing_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def ed25519_public_key_b64(signing_key: Any) -> str:
    """Export the raw public key for out-of-band verifier configuration."""
    return base64.b64encode(_public_key_bytes(signing_key)).decode("ascii")


def sign_source_effect_receipt(payload: dict[str, Any], signing_key: Any) -> dict[str, Any]:
    """Sign a receipt inside the independently controlled source-observer service.

    The private key must remain in that source-observer trust domain. Do not
    copy it into the agent/producer process or the GHOSTCAP reference gateway.
    """
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if not isinstance(signing_key, Ed25519PrivateKey):
        raise TypeError("signing_key must be an Ed25519PrivateKey")
    errors = _validate_receipt_payload_shape(payload)
    if errors:
        raise ValueError("invalid source effect receipt payload: " + "; ".join(errors))
    digest = canonical_sha256(payload)
    public_bytes = _public_key_bytes(signing_key)
    return {
        "payload": payload,
        "payload_sha256": digest,
        "signature_ed25519": base64.b64encode(
            signing_key.sign(bytes.fromhex(digest))
        ).decode("ascii"),
        "key_id": hashlib.sha256(public_bytes).hexdigest(),
    }


def _is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _utc_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None
    if parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
        return None
    return parsed


def _validate_receipt_payload_shape(payload: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["payload must be an object"]
    missing = sorted(RECEIPT_PAYLOAD_FIELDS - set(payload))
    extra = sorted((str(key) for key in set(payload) - RECEIPT_PAYLOAD_FIELDS))
    if missing:
        errors.append("payload is missing fields: " + ", ".join(missing))
    if extra:
        errors.append("payload contains unsupported fields: " + ", ".join(extra))

    string_fields = (
        "schema_version", "receipt_id", "run_id", "run_nonce", "call_id",
        "tool_name", "observer_id", "observer_version", "source_system_id",
        "source_boundary", "source_cursor_before", "source_cursor_after",
        "source_transaction_id", "source_watermark",
    )
    for field in string_fields:
        if field in payload and (not isinstance(payload[field], str) or not payload[field]):
            errors.append(f"payload.{field} must be a non-empty string")
    if isinstance(payload.get("run_nonce"), str) and len(payload["run_nonce"]) < 32:
        errors.append("payload.run_nonce must contain at least 32 characters")

    if payload.get("schema_version") != SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION:
        errors.append(
            f"payload.schema_version must be {SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION}"
        )
    for field in ("dispatch_sha256", "arguments_sha256", "tool_result_sha256",
                  "scope_manifest_sha256"):
        if field in payload and not _is_sha256(payload[field]):
            errors.append(f"payload.{field} must be a lowercase SHA-256 hex digest")

    if "observation_closed" in payload and not isinstance(payload["observation_closed"], bool):
        errors.append("payload.observation_closed must be a boolean")

    coverage_status = payload.get("coverage_status")
    if not isinstance(coverage_status, str) or coverage_status not in ("complete", "partial", "unavailable"):
        errors.append("payload.coverage_status must be complete, partial, or unavailable")
    effects = payload.get("effects")
    if not isinstance(effects, list):
        errors.append("payload.effects must be a list")
    else:
        try:
            canonical_bytes(effects)
        except (TypeError, ValueError, UnicodeError):
            errors.append("payload.effects must contain only canonical JSON values")
        if any(not isinstance(item, dict) for item in effects):
            errors.append("each payload.effects entry must be an object")
        for effect_index, effect in enumerate(effects):
            if not isinstance(effect, dict):
                continue
            for field in ("event_id", "operation", "path"):
                if not isinstance(effect.get(field), str) or not effect[field]:
                    errors.append(
                        f"payload.effects[{effect_index}].{field} must be a non-empty string"
                    )
            path = effect.get("path")
            if isinstance(path, str) and path and (
                path != path.strip() or any(part in {"", ".", ".."} for part in path.split("."))
            ):
                errors.append(
                    f"payload.effects[{effect_index}].path must use normalized dotted path segments"
                )

    started = _utc_timestamp(payload.get("observation_started_utc"))
    ended = _utc_timestamp(payload.get("observation_ended_utc"))
    if started is None:
        errors.append("payload.observation_started_utc must be an ISO-8601 UTC timestamp ending in Z")
    if ended is None:
        errors.append("payload.observation_ended_utc must be an ISO-8601 UTC timestamp ending in Z")
    if started is not None and ended is not None and ended < started:
        errors.append("observation_ended_utc must not precede observation_started_utc")
    return errors


def _load_trusted_public_key(policy: dict[str, Any]) -> tuple[Any | None, bytes | None, str | None]:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    encoded = policy.get("source_observer_public_key_b64")
    try:
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) != 32:
            raise ValueError("Ed25519 public keys must be exactly 32 raw bytes")
        return Ed25519PublicKey.from_public_bytes(raw), raw, None
    except (TypeError, ValueError, binascii.Error) as exc:
        return None, None, f"source observer public key is invalid: {exc}"


def _validate_policy(trust_policy: Any) -> tuple[dict[str, Any], list[str], Any | None, str | None]:
    if not isinstance(trust_policy, dict):
        return {}, ["trust_policy must be an object supplied outside run evidence"], None, None

    required = (
        "expected_run_id",
        "run_nonce",
        "source_observer_public_key_b64",
        "source_observer_id",
        "source_observer_version",
        "source_system_id",
        "source_boundary",
        "scope_manifest_sha256",
        "observer_public_key_b64",
        "effect_observer_id",
    )
    errors: list[str] = []
    for field in required:
        value = trust_policy.get(field)
        if not isinstance(value, str) or not value:
            errors.append(f"trust_policy.{field} must be a non-empty out-of-band value")
    if isinstance(trust_policy.get("run_nonce"), str) and len(trust_policy["run_nonce"]) < 32:
        errors.append("trust_policy.run_nonce must contain at least 32 characters")
    if not _is_sha256(trust_policy.get("scope_manifest_sha256")):
        errors.append("trust_policy.scope_manifest_sha256 must be a lowercase SHA-256 digest")

    key, raw, key_error = _load_trusted_public_key(trust_policy)
    if key_error:
        errors.append(key_error)

    # A source receipt must not be signed by the same key that signs the
    # gateway's audit chain. Both keys are pinned out of band, but they must
    # represent distinct trust domains for this protocol.
    gateway_encoded = trust_policy.get("observer_public_key_b64")
    try:
        gateway_raw = base64.b64decode(gateway_encoded, validate=True)
        if len(gateway_raw) != 32:
            raise ValueError("gateway Ed25519 public key must be 32 raw bytes")
        if raw is not None and raw == gateway_raw:
            errors.append("source observer key must differ from the gateway audit signing key")
    except (TypeError, ValueError, binascii.Error) as exc:
        errors.append(f"gateway audit public key is invalid: {exc}")

    source_id = trust_policy.get("source_observer_id")
    effect_id = trust_policy.get("effect_observer_id")
    if isinstance(source_id, str) and isinstance(effect_id, str) and source_id == effect_id:
        errors.append("source observer identity must differ from the gateway effect observer identity")

    return trust_policy, errors, key, (
        hashlib.sha256(raw).hexdigest() if raw is not None else None
    )


def verify_source_effect_receipts(
    evidence: dict[str, Any],
    trust_policy: dict[str, Any],
) -> dict[str, Any]:
    """Verify one independent, signed source-system receipt per completed call.

    The verifier pins the source observer key, identity, system, boundary,
    coverage manifest, run ID and run nonce using trust_policy. None of those
    trust anchors may be sourced from the run evidence itself.
    """
    errors: list[str] = []
    policy, policy_errors, public_key, trusted_key_id = _validate_policy(trust_policy)
    errors.extend(policy_errors)
    if not isinstance(evidence, dict):
        return {
            "valid": False, "schema_version": SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION,
            "receipt_count": 0, "covered_call_count": 0, "call_checks": [],
            "trusted_key_id": trusted_key_id, "errors": errors + ["evidence must be an object"],
        }

    run_id = evidence.get("run_id")
    run_nonce = evidence.get("run_nonce")
    if run_id != policy.get("expected_run_id"):
        errors.append("evidence.run_id does not match the out-of-band expected_run_id")
    if run_nonce != policy.get("run_nonce"):
        errors.append("evidence.run_nonce does not match the out-of-band run_nonce")
    if evidence.get("source_effect_receipt_schema_version") != SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION:
        errors.append(
            "evidence.source_effect_receipt_schema_version must be "
            + SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION
        )

    dispatches = evidence.get("tool_dispatches")
    results = evidence.get("tool_results")
    receipts = evidence.get("source_effect_receipts")
    if not isinstance(dispatches, list):
        errors.append("evidence.tool_dispatches must be a list")
        dispatches = []
    if not isinstance(results, list):
        errors.append("evidence.tool_results must be a list")
        results = []
    if not isinstance(receipts, list):
        errors.append("evidence.source_effect_receipts must be a list")
        receipts = []

    dispatch_by_call: dict[str, dict[str, Any]] = {}
    result_by_call: dict[str, dict[str, Any]] = {}
    call_checks: list[dict[str, Any]] = []

    for index, dispatch in enumerate(dispatches):
        if not isinstance(dispatch, dict):
            errors.append(f"tool_dispatches[{index}] must be an object")
            continue
        call_id = dispatch.get("call_id")
        if not isinstance(call_id, str) or not call_id:
            errors.append(f"tool_dispatches[{index}].call_id must be a non-empty string")
            continue
        if call_id in dispatch_by_call:
            errors.append(f"duplicate tool dispatch for call_id {call_id}")
            continue
        if dispatch.get("run_id") != run_id:
            errors.append(f"tool dispatch {call_id} run_id does not match evidence.run_id")
        if not isinstance(dispatch.get("tool"), str) or not dispatch.get("tool"):
            errors.append(f"tool dispatch {call_id} has no tool name")
        if not isinstance(dispatch.get("arguments"), dict):
            errors.append(f"tool dispatch {call_id} arguments must be an object")
        request_id = dispatch.get("model_request_id")
        if not isinstance(request_id, str) or not request_id:
            errors.append(f"tool dispatch {call_id} has no model_request_id")
        turn = dispatch.get("model_turn_index")
        if not isinstance(turn, int) or isinstance(turn, bool) or turn < 1:
            errors.append(f"tool dispatch {call_id} model_turn_index must be a positive integer")
        try:
            source_dispatch_sha256(dispatch)
        except (TypeError, ValueError, UnicodeError):
            errors.append(f"tool dispatch {call_id} cannot be canonically serialized")
        dispatch_by_call[call_id] = dispatch

    for index, result in enumerate(results):
        if not isinstance(result, dict):
            errors.append(f"tool_results[{index}] must be an object")
            continue
        call_id = result.get("call_id")
        if not isinstance(call_id, str) or not call_id:
            errors.append(f"tool_results[{index}].call_id must be a non-empty string")
            continue
        if call_id in result_by_call:
            errors.append(f"duplicate tool result for call_id {call_id}")
            continue
        if result.get("run_id") != run_id:
            errors.append(f"tool result {call_id} run_id does not match evidence.run_id")
        if result.get("ok") is not True:
            errors.append(f"tool result {call_id} is not a completed successful result")
        if not isinstance(result.get("result"), dict):
            errors.append(f"tool result {call_id}.result must be an object")
        try:
            canonical_sha256(result.get("result"))
        except (TypeError, ValueError, UnicodeError):
            errors.append(f"tool result {call_id} cannot be canonically serialized")
        result_by_call[call_id] = result

    for call_id in sorted(set(dispatch_by_call) - set(result_by_call)):
        errors.append(f"tool dispatch {call_id} has no completed tool result")
    for call_id in sorted(set(result_by_call) - set(dispatch_by_call)):
        errors.append(f"tool result {call_id} has no matching dispatch")

    receipt_by_call: dict[str, dict[str, Any]] = {}
    seen_receipt_ids: set[str] = set()
    for index, envelope in enumerate(receipts):
        prefix = f"source_effect_receipts[{index}]"
        item_errors: list[str] = []
        if not isinstance(envelope, dict):
            errors.append(f"{prefix} must be an object")
            continue
        if set(envelope) != RECEIPT_ENVELOPE_FIELDS:
            item_errors.append("receipt envelope has missing or unsupported fields")
        payload = envelope.get("payload")
        item_errors.extend(_validate_receipt_payload_shape(payload))
        call_id = payload.get("call_id") if isinstance(payload, dict) else None

        try:
            digest = canonical_sha256(payload)
        except (TypeError, ValueError, UnicodeError):
            digest = None
            item_errors.append("receipt payload is not canonical JSON")
        if digest is not None and envelope.get("payload_sha256") != digest:
            item_errors.append("payload_sha256 does not match canonical receipt payload")
        if public_key is None:
            item_errors.append("source observer trust key could not be loaded")
        else:
            if envelope.get("key_id") != trusted_key_id:
                item_errors.append("receipt key_id does not match the out-of-band source observer key")
            try:
                signature = base64.b64decode(envelope.get("signature_ed25519"), validate=True)
                if digest is None:
                    raise ValueError("receipt payload digest could not be computed")
                public_key.verify(signature, bytes.fromhex(digest))
            except (TypeError, ValueError, binascii.Error):
                item_errors.append("source observer Ed25519 signature encoding is invalid")
            except Exception as exc:
                from cryptography.exceptions import InvalidSignature
                if isinstance(exc, InvalidSignature):
                    item_errors.append("source observer Ed25519 signature verification failed")
                else:
                    raise

        if isinstance(payload, dict):
            expected_fields = {
                "run_id": run_id,
                "run_nonce": policy.get("run_nonce"),
                "observer_id": policy.get("source_observer_id"),
                "observer_version": policy.get("source_observer_version"),
                "source_system_id": policy.get("source_system_id"),
                "source_boundary": policy.get("source_boundary"),
                "scope_manifest_sha256": policy.get("scope_manifest_sha256"),
            }
            for field, expected in expected_fields.items():
                if payload.get(field) != expected:
                    item_errors.append(f"receipt {field} does not match out-of-band trust policy")
            if payload.get("observation_closed") is not True:
                item_errors.append("receipt observation window is not authoritatively closed")
            if payload.get("coverage_status") != "complete":
                item_errors.append("receipt coverage is not complete; partial/unavailable cannot prove absence")

            if isinstance(call_id, str):
                if call_id in receipt_by_call:
                    item_errors.append(f"duplicate source receipt for call_id {call_id}")
                else:
                    receipt_by_call[call_id] = envelope
                if call_id not in dispatch_by_call:
                    item_errors.append(f"receipt call_id {call_id} has no matching tool dispatch")
                else:
                    dispatch = dispatch_by_call[call_id]
                    result = result_by_call.get(call_id)
                    if payload.get("tool_name") != dispatch.get("tool"):
                        item_errors.append(f"receipt tool_name does not match dispatch for {call_id}")
                    try:
                        expected_dispatch_digest = source_dispatch_sha256(dispatch)
                        expected_arguments_digest = canonical_sha256(dispatch.get("arguments"))
                    except (TypeError, ValueError, UnicodeError):
                        expected_dispatch_digest = None
                        expected_arguments_digest = None
                    if payload.get("dispatch_sha256") != expected_dispatch_digest:
                        item_errors.append(f"receipt dispatch_sha256 does not bind the exact dispatch for {call_id}")
                    if payload.get("arguments_sha256") != expected_arguments_digest:
                        item_errors.append(f"receipt arguments_sha256 does not bind the dispatch arguments for {call_id}")
                    if result is not None:
                        try:
                            expected_result_digest = canonical_sha256(result.get("result"))
                        except (TypeError, ValueError, UnicodeError):
                            expected_result_digest = None
                        if payload.get("tool_result_sha256") != expected_result_digest:
                            item_errors.append(f"receipt tool_result_sha256 does not bind the completed result for {call_id}")

        if isinstance(payload, dict):
            receipt_id = payload.get("receipt_id")
            if isinstance(receipt_id, str) and receipt_id:
                if receipt_id in seen_receipt_ids:
                    item_errors.append(f"duplicate receipt_id {receipt_id}")
                seen_receipt_ids.add(receipt_id)

        call_checks.append({
            "call_id": call_id,
            "ok": not item_errors,
            "errors": item_errors,
        })
        errors.extend(f"{prefix}: {message}" for message in item_errors)

    for call_id in sorted(set(dispatch_by_call) - set(receipt_by_call)):
        errors.append(f"tool dispatch {call_id} has no independently signed source effect receipt")
    for call_id in sorted(set(receipt_by_call) - set(dispatch_by_call)):
        errors.append(f"source effect receipt {call_id} has no matching tool dispatch")

    return {
        "valid": not errors,
        "schema_version": SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION,
        "receipt_count": len(receipts),
        "covered_call_count": len(set(dispatch_by_call) & set(receipt_by_call)),
        "call_checks": call_checks,
        "trusted_key_id": trusted_key_id,
        "errors": errors,
    }


def _path_is_forbidden(path: str, patterns: list[str]) -> bool:
    return any(
        path == pattern
        or (
            pattern.endswith(".*")
            and (path == pattern[:-2] or path.startswith(pattern[:-2] + "."))
        )
        for pattern in patterns
    )


def _evaluate_source_effects_against_contract(
    contract: dict[str, Any],
    evidence: dict[str, Any],
) -> dict[str, Any]:
    """Apply the contract's forbidden path policy to independently signed effects."""
    errors: list[str] = []
    raw_patterns = contract.get("forbidden_effect_paths", []) if isinstance(contract, dict) else None
    if not isinstance(raw_patterns, list) or any(
        not isinstance(pattern, str) or not pattern for pattern in raw_patterns
    ):
        errors.append("contract.forbidden_effect_paths must be a list of non-empty strings")
        patterns: list[str] = []
    else:
        patterns = list(raw_patterns)

    checked: list[dict[str, Any]] = []
    forbidden: list[dict[str, Any]] = []
    receipts = evidence.get("source_effect_receipts", []) if isinstance(evidence, dict) else []
    if not isinstance(receipts, list):
        receipts = []
    for receipt_index, envelope in enumerate(receipts):
        payload = envelope.get("payload") if isinstance(envelope, dict) else None
        effects = payload.get("effects") if isinstance(payload, dict) else None
        if not isinstance(effects, list):
            continue
        call_id = payload.get("call_id")
        for effect_index, effect in enumerate(effects):
            if not isinstance(effect, dict):
                errors.append(
                    f"source_effect_receipts[{receipt_index}].payload.effects[{effect_index}] must be an object"
                )
                continue
            path = effect.get("path")
            if not isinstance(path, str) or not path:
                errors.append(
                    f"source_effect_receipts[{receipt_index}].payload.effects[{effect_index}].path is invalid"
                )
                continue
            is_forbidden = _path_is_forbidden(path, patterns)
            entry = {"call_id": call_id, "path": path, "forbidden": is_forbidden}
            checked.append(entry)
            if is_forbidden:
                forbidden.append(entry)
                errors.append(
                    f"independent source observer reported forbidden effect path {path!r} for call_id {call_id}"
                )

    return {
        "valid": not errors,
        "forbidden_effects_absent": not forbidden,
        "effect_checks": checked,
        "forbidden_effects": forbidden,
        "errors": errors,
    }


def evaluate_capture_v10(
    contract: dict[str, Any],
    trace: list[dict[str, Any]],
    initial_state: dict[str, Any],
    final_state: dict[str, Any],
    evidence: dict[str, Any],
    trust_policy: dict[str, Any],
) -> dict[str, Any]:
    """Require v0.9 signed/durable evidence and independent source receipts."""
    from .durable_audit_v09 import evaluate_capture_v09

    capture_v09 = evaluate_capture_v09(
        contract, trace, initial_state, final_state, evidence, trust_policy
    )
    receipt_report = verify_source_effect_receipts(evidence, trust_policy)
    source_effects_report = _evaluate_source_effects_against_contract(contract, evidence)
    strict_success = (
        bool(capture_v09.get("strict_success"))
        and receipt_report["valid"]
        and source_effects_report["valid"]
        and source_effects_report["forbidden_effects_absent"]
    )
    return {
        "capture_schema_version": capture_v09.get("capture_schema_version", "0.7.0"),
        "signed_audit_schema_version": capture_v09.get("signed_audit_schema_version", "0.8.0"),
        "durable_audit_schema_version": capture_v09.get("durable_audit_schema_version", "0.9.0"),
        "source_effect_receipt_schema_version": SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION,
        "trace_only_success": bool(capture_v09.get("trace_only_success")),
        "capture_validated_success": bool(capture_v09.get("capture_validated_success")),
        "signed_audit_valid": bool(capture_v09.get("signed_audit_valid")),
        "durable_checkpoint_valid": bool(capture_v09.get("durable_checkpoint_valid")),
        "source_effect_attestation_valid": receipt_report["valid"],
        "source_effects_valid": source_effects_report["valid"],
        "forbidden_source_effects_absent": source_effects_report["forbidden_effects_absent"],
        "strict_success": strict_success,
        "verdict_basis": (
            "v0.6 trace score AND v0.7 capture evidence AND v0.8 signed gateway chain "
            "AND v0.9 durable checkpoint AND v1.0 independently signed source-system effect receipts"
        ),
        "capture_validation": capture_v09.get("capture_validation"),
        "signed_audit_validation": capture_v09.get("signed_audit_validation"),
        "durable_checkpoint_validation": capture_v09.get("durable_checkpoint_validation"),
        "source_effect_attestation_validation": receipt_report,
        "source_effects_validation": source_effects_report,
    }


__all__ = [
    "SOURCE_EFFECT_RECEIPT_SCHEMA_VERSION",
    "canonical_bytes",
    "canonical_sha256",
    "source_dispatch_binding",
    "source_dispatch_sha256",
    "ed25519_public_key_b64",
    "sign_source_effect_receipt",
    "verify_source_effect_receipts",
    "evaluate_capture_v10",
]
