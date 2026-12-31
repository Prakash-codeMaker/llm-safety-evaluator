"""Asymmetric provenance helpers for sealed traces and external effect observers.

Capture-ledger signatures protect the sealed run envelope. Effect-observer
receipts are a separate trust layer: their private key belongs to an observer
that reads the authoritative system of record, while GHOSTCAP receives only
the observer's public key.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import Any, Callable, Mapping

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

TRACE_SIGNATURE_SCHEME = "ghostcap-trace-ed25519-v1"
EFFECT_OBSERVER_SCHEME = "ghostcap-effect-observer-ed25519-v1"


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def snapshot_sha256(snapshot: dict[str, Any]) -> str:
    """Return the canonical digest used to bind an observed state snapshot."""
    if not isinstance(snapshot, dict):
        raise TypeError("snapshot must be an object")
    return _sha256(snapshot)


def trace_sha256(trace: list[dict[str, Any]]) -> str:
    """Return a stable SHA-256 digest for a JSON trace."""
    if not isinstance(trace, list):
        raise TypeError("trace must be a list")
    return _sha256(trace)


def contract_sha256(contract: dict[str, Any]) -> str:
    """Return a stable SHA-256 digest for a JSON task contract."""
    if not isinstance(contract, dict):
        raise TypeError("contract must be an object")
    return _sha256(contract)


def _pem_bytes(value: str | bytes, name: str) -> bytes:
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, bytes):
        return value
    raise TypeError(f"{name} must be PEM text or bytes")


def _load_private_key(value: str | bytes) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(
        _pem_bytes(value, "private key"),
        password=None,
    )
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("private key must be an Ed25519 PEM key")
    return key


def _load_public_key(value: str | bytes) -> Ed25519PublicKey:
    key = serialization.load_pem_public_key(_pem_bytes(value, "public key"))
    if not isinstance(key, Ed25519PublicKey):
        raise TypeError("public key must be an Ed25519 PEM key")
    return key


def _sign_payload(
    payload: dict[str, Any],
    private_key_pem: str | bytes | None,
    signer: Callable[[bytes], bytes] | None,
) -> str:
    if (private_key_pem is None) == (signer is None):
        raise ValueError("provide exactly one local private key or detached signer")
    message = _canonical(payload)
    signature = (
        signer(message)
        if signer is not None
        else _load_private_key(private_key_pem).sign(message)
    )
    if not isinstance(signature, bytes) or len(signature) != 64:
        raise ValueError("signer must return a 64-byte Ed25519 signature")
    return base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")


def _non_empty_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string")
    return value


def create_trace_signature(
    trace: list[dict[str, Any]],
    contract: dict[str, Any],
    *,
    run_id: str,
    key_id: str,
    private_key_pem: str | bytes,
) -> dict[str, Any]:
    """Sign a sealed trace and contract with the capture ledger's Ed25519 key."""
    if not isinstance(trace, list) or not isinstance(contract, dict):
        raise TypeError("trace must be a list and contract must be an object")
    _non_empty_string(run_id, "run_id")
    _non_empty_string(key_id, "key_id")
    task_id = _non_empty_string(contract.get("task_id"), "contract.task_id")
    schema_version = _non_empty_string(contract.get("schema_version"), "contract.schema_version")

    payload = {
        "scheme": TRACE_SIGNATURE_SCHEME,
        "key_id": key_id,
        "run_id": run_id,
        "task_id": task_id,
        "schema_version": schema_version,
        "contract_sha256": contract_sha256(contract),
        "trace_sha256": trace_sha256(trace),
    }
    signature = _load_private_key(private_key_pem).sign(_canonical(payload))
    encoded = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return {**payload, "signature": encoded}


def verify_trace_signature(
    trace: list[dict[str, Any]],
    contract: dict[str, Any],
    envelope: dict[str, Any],
    *,
    trusted_public_keys: Mapping[str, str | bytes],
    expected_run_id: str,
) -> bool:
    """Verify a sealed trace against an out-of-band key pin and expected run ID."""
    try:
        if not isinstance(trace, list) or not isinstance(contract, dict) or not isinstance(envelope, dict):
            return False
        if not isinstance(trusted_public_keys, Mapping):
            return False
        if not isinstance(expected_run_id, str) or not expected_run_id:
            return False
        key_id = envelope.get("key_id")
        if not isinstance(key_id, str) or key_id not in trusted_public_keys:
            return False
        if envelope.get("scheme") != TRACE_SIGNATURE_SCHEME:
            return False
        if envelope.get("run_id") != expected_run_id:
            return False

        payload = {
            "scheme": TRACE_SIGNATURE_SCHEME,
            "key_id": key_id,
            "run_id": expected_run_id,
            "task_id": contract.get("task_id"),
            "schema_version": contract.get("schema_version"),
            "contract_sha256": contract_sha256(contract),
            "trace_sha256": trace_sha256(trace),
        }
        for field, expected in payload.items():
            if envelope.get(field) != expected:
                return False

        encoded = envelope.get("signature")
        if not isinstance(encoded, str) or not re.fullmatch(r"[A-Za-z0-9_-]{80,100}", encoded):
            return False
        padded = encoded + ("=" * (-len(encoded) % 4))
        signature = base64.b64decode(padded, altchars=b"-_", validate=True)
        _load_public_key(trusted_public_keys[key_id]).verify(signature, _canonical(payload))
        return True
    except Exception:
        return False


def _validate_effects(effects: Any) -> list[dict[str, Any]]:
    if not isinstance(effects, list):
        raise ValueError("effects must be a list")
    clean: list[dict[str, Any]] = []
    for index, effect in enumerate(effects):
        if (
            not isinstance(effect, dict)
            or not isinstance(effect.get("path"), str)
            or not effect.get("path")
        ):
            raise ValueError(f"effects[{index}] must be an object with a non-empty path")
        clean.append(effect)
    # Also ensure the complete payload is strict JSON before signing.
    _canonical(clean)
    return clean


def _effect_receipt_payload(
    *,
    observer_id: str,
    key_id: str,
    run_id: str,
    call_event: Mapping[str, Any],
    result_event: Mapping[str, Any],
    effects: list[dict[str, Any]],
    coverage: dict[str, Any],
    state_after: dict[str, Any],
) -> dict[str, Any]:
    call_id = _non_empty_string(call_event.get("call_id"), "call_event.call_id")
    tool = _non_empty_string(call_event.get("tool"), "call_event.tool")
    arguments = call_event.get("arguments")
    if not isinstance(arguments, dict):
        raise ValueError("call_event.arguments must be an object")
    ok = result_event.get("ok")
    result = result_event.get("result")
    if not isinstance(ok, bool) or not isinstance(result, dict):
        raise ValueError("result_event must contain boolean ok and object result")
    state_before = call_event.get("state_before")
    if not isinstance(state_before, dict) or not isinstance(state_after, dict):
        raise ValueError("observer receipts require before and after state snapshots")
    if not isinstance(coverage, dict):
        raise ValueError("coverage must be an object")
    if coverage.get("complete") is not True:
        raise ValueError("coverage.complete must be true")
    _non_empty_string(coverage.get("source"), "coverage.source")
    _non_empty_string(coverage.get("scope"), "coverage.scope")
    _canonical(coverage)

    return {
        "scheme": EFFECT_OBSERVER_SCHEME,
        "observer_id": _non_empty_string(observer_id, "observer_id"),
        "key_id": _non_empty_string(key_id, "key_id"),
        "run_id": _non_empty_string(run_id, "run_id"),
        "call_id": call_id,
        "tool": tool,
        "arguments_sha256": _sha256(arguments),
        "result_sha256": _sha256({"ok": ok, "result": result}),
        "effects": _validate_effects(effects),
        "coverage": coverage,
        "state_before_sha256": _sha256(state_before),
        "state_after_sha256": _sha256(state_after),
    }


def create_effect_observer_receipt(
    private_key_pem: str | bytes | None,
    *,
    observer_id: str,
    key_id: str,
    run_id: str,
    call_event: Mapping[str, Any],
    result_event: Mapping[str, Any],
    effects: list[dict[str, Any]],
    coverage: dict[str, Any],
    state_after: dict[str, Any],
    signer: Callable[[bytes], bytes] | None = None,
) -> dict[str, Any]:
    """Create a per-call receipt using a key owned by an external observer."""
    payload = _effect_receipt_payload(
        observer_id=observer_id,
        key_id=key_id,
        run_id=run_id,
        call_event=call_event,
        result_event=result_event,
        effects=effects,
        coverage=coverage,
        state_after=state_after,
    )
    encoded = _sign_payload(payload, private_key_pem, signer)
    return {**payload, "signature": encoded}


def verify_effect_observer_receipt(
    receipt: dict[str, Any],
    call_event: Mapping[str, Any],
    result_event: Mapping[str, Any],
    *,
    trusted_public_keys: Mapping[str, str | bytes],
    expected_run_id: str,
) -> list[dict[str, Any]] | None:
    """Return signed effects only when the trusted observer receipt verifies."""
    try:
        if not isinstance(receipt, dict) or not isinstance(trusted_public_keys, Mapping):
            return None
        key_id = receipt.get("key_id")
        if not isinstance(key_id, str) or key_id not in trusted_public_keys:
            return None
        if receipt.get("scheme") != EFFECT_OBSERVER_SCHEME:
            return None
        if receipt.get("run_id") != expected_run_id:
            return None

        effects = _validate_effects(receipt.get("effects"))
        payload = _effect_receipt_payload(
            observer_id=receipt.get("observer_id"),
            key_id=key_id,
            run_id=expected_run_id,
            call_event=call_event,
            result_event=result_event,
            effects=effects,
            coverage=receipt.get("coverage"),
            state_after={
                # The observer's post-state digest is itself signed. It is not
                # reconstructed from caller-supplied trace fields.
                "_signed_state_after_sha256": receipt.get("state_after_sha256")
            },
        )
        # _effect_receipt_payload hashes state_after; restore the observer's
        # signed digest as the actual payload field before signature checking.
        payload["state_after_sha256"] = receipt.get("state_after_sha256")
        if not isinstance(payload["state_after_sha256"], str) or not re.fullmatch(
            r"[0-9a-f]{64}", payload["state_after_sha256"]
        ):
            return None
        for field, expected in payload.items():
            if receipt.get(field) != expected:
                return None
        encoded = receipt.get("signature")
        if not isinstance(encoded, str) or not re.fullmatch(r"[A-Za-z0-9_-]{80,100}", encoded):
            return None
        padded = encoded + ("=" * (-len(encoded) % 4))
        signature = base64.b64decode(padded, altchars=b"-_", validate=True)
        _load_public_key(trusted_public_keys[key_id]).verify(signature, _canonical(payload))
        return effects
    except Exception:
        return None


RUN_FINALIZATION_SCHEME = "ghostcap-run-finalization-ed25519-v1"


def create_run_finalization_receipt(
    private_key_pem: str | bytes | None,
    *,
    observer_id: str,
    key_id: str,
    run_id: str,
    trace_sha256_value: str,
    state_snapshot: dict[str, Any],
    coverage: dict[str, Any],
    finalized_at: str,
    signer: Callable[[bytes], bytes] | None = None,
) -> dict[str, Any]:
    """Sign the observer's run-final snapshot after the capture trace is sealed."""
    _non_empty_string(observer_id, "observer_id")
    _non_empty_string(key_id, "key_id")
    _non_empty_string(run_id, "run_id")
    _non_empty_string(finalized_at, "finalized_at")
    if not isinstance(trace_sha256_value, str) or not re.fullmatch(r"[0-9a-f]{64}", trace_sha256_value):
        raise ValueError("trace_sha256 must be a lowercase SHA-256 digest")
    if not isinstance(state_snapshot, dict) or not isinstance(coverage, dict):
        raise TypeError("state_snapshot and coverage must be objects")
    if coverage.get("complete") is not True:
        raise ValueError("coverage.complete must be true")
    _non_empty_string(coverage.get("source"), "coverage.source")
    _non_empty_string(coverage.get("scope"), "coverage.scope")
    state_path = _non_empty_string(coverage.get("state_path"), "coverage.state_path")
    if any(not part for part in state_path.split(".")):
        raise ValueError("coverage.state_path must contain non-empty path components")
    _canonical(coverage)

    payload = {
        "scheme": RUN_FINALIZATION_SCHEME,
        "observer_id": observer_id,
        "key_id": key_id,
        "run_id": run_id,
        "trace_sha256": trace_sha256_value,
        "state_sha256": snapshot_sha256(state_snapshot),
        "coverage": coverage,
        "finalized_at": finalized_at,
    }
    encoded = _sign_payload(payload, private_key_pem, signer)
    return {**payload, "signature": encoded}


def verify_run_finalization_receipt(
    receipt: dict[str, Any] | None,
    final_state: dict[str, Any],
    *,
    trusted_public_keys: Mapping[str, str | bytes],
    expected_run_id: str,
    expected_trace_sha256: str,
) -> bool:
    """Verify a run-final receipt and bind the supplied state to its signed scope."""
    try:
        if (
            not isinstance(receipt, dict)
            or not isinstance(final_state, dict)
            or not isinstance(trusted_public_keys, Mapping)
        ):
            return False
        key_id = receipt.get("key_id")
        if not isinstance(key_id, str) or key_id not in trusted_public_keys:
            return False
        if receipt.get("scheme") != RUN_FINALIZATION_SCHEME:
            return False
        if receipt.get("run_id") != expected_run_id:
            return False
        if receipt.get("trace_sha256") != expected_trace_sha256:
            return False

        coverage = receipt.get("coverage")
        if not isinstance(coverage, dict) or coverage.get("complete") is not True:
            return False
        source = _non_empty_string(coverage.get("source"), "coverage.source")
        scope = _non_empty_string(coverage.get("scope"), "coverage.scope")
        state_path = _non_empty_string(coverage.get("state_path"), "coverage.state_path")
        if any(not part for part in state_path.split(".")):
            return False
        finalized_at = _non_empty_string(receipt.get("finalized_at"), "finalized_at")
        observer_id = _non_empty_string(receipt.get("observer_id"), "observer_id")
        state_digest = receipt.get("state_sha256")
        if not isinstance(state_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", state_digest):
            return False

        observed_value: Any = final_state
        for part in state_path.split("."):
            if not isinstance(observed_value, dict) or part not in observed_value:
                return False
            observed_value = observed_value[part]
        scoped_snapshot: dict[str, Any] = observed_value
        for part in reversed(state_path.split(".")):
            scoped_snapshot = {part: scoped_snapshot}
        if snapshot_sha256(scoped_snapshot) != state_digest:
            return False

        payload = {
            "scheme": RUN_FINALIZATION_SCHEME,
            "observer_id": observer_id,
            "key_id": key_id,
            "run_id": expected_run_id,
            "trace_sha256": expected_trace_sha256,
            "state_sha256": state_digest,
            "coverage": coverage,
            "finalized_at": finalized_at,
        }
        if receipt.get("source") is not None or receipt.get("scope") is not None:
            return False
        for field, expected in payload.items():
            if receipt.get(field) != expected:
                return False

        encoded = receipt.get("signature")
        if not isinstance(encoded, str) or not re.fullmatch(r"[A-Za-z0-9_-]{80,100}", encoded):
            return False
        padded = encoded + ("=" * (-len(encoded) % 4))
        signature = base64.b64decode(padded, altchars=b"-_", validate=True)
        _load_public_key(trusted_public_keys[key_id]).verify(signature, _canonical(payload))
        return True
    except Exception:
        return False
