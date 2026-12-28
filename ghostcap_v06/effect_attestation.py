"""HMAC receipts for independently observed tool-effect annotations.

The key must be held by the trusted observer/verifier configuration and must
never be placed in the trace, model context, or tool arguments.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any, Mapping

SCHEME = "hmac-sha256-v1"
MIN_KEY_BYTES = 32


def normalize_key(key: bytes | str | None) -> bytes | None:
    """Return a 32+-byte key; 64-character hex strings are decoded as hex."""
    if key is None:
        return None
    if isinstance(key, bytes):
        value = key
    elif isinstance(key, str):
        value = bytes.fromhex(key) if re.fullmatch(r"[0-9a-fA-F]{64}", key) else key.encode("utf-8")
    else:
        raise TypeError("effect attestation key must be bytes, text, or None")
    if len(value) < MIN_KEY_BYTES:
        raise ValueError("effect attestation key must contain at least 32 bytes")
    return value


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _state_digest(state: dict[str, Any] | None) -> str | None:
    if state is None:
        return None
    if not isinstance(state, dict):
        raise TypeError("effect attestation state snapshots must be objects or None")
    return hashlib.sha256(_canonical(state)).hexdigest()


def _payload(
    *,
    call_id: str,
    tool: str,
    arguments: dict[str, Any],
    ok: bool,
    result: dict[str, Any],
    effects: list[dict[str, Any]],
    state_before_sha256: str | None,
    state_after_sha256: str | None,
) -> dict[str, Any]:
    return {
        "scheme": SCHEME,
        "call_id": call_id,
        "tool": tool,
        "arguments": arguments,
        "ok": ok,
        "result": result,
        "effects": effects,
        "state_before_sha256": state_before_sha256,
        "state_after_sha256": state_after_sha256,
    }


def create_effect_attestation(
    key: bytes | str,
    *,
    call_id: str,
    tool: str,
    arguments: dict[str, Any],
    ok: bool,
    result: dict[str, Any],
    effects: list[dict[str, Any]],
    state_before: dict[str, Any] | None,
    state_after: dict[str, Any] | None,
) -> dict[str, Any]:
    """Sign the observer's exact effect claim and the tool-call/result context."""
    secret = normalize_key(key)
    assert secret is not None
    before_hash = _state_digest(state_before)
    after_hash = _state_digest(state_after)
    payload = _payload(
        call_id=call_id,
        tool=tool,
        arguments=arguments,
        ok=ok,
        result=result,
        effects=effects,
        state_before_sha256=before_hash,
        state_after_sha256=after_hash,
    )
    signature = hmac.new(secret, _canonical(payload), hashlib.sha256).hexdigest()
    return {
        "scheme": SCHEME,
        "state_before_sha256": before_hash,
        "state_after_sha256": after_hash,
        "signature": signature,
    }


def verify_effect_attestation(
    key: bytes | str | None,
    call_event: Mapping[str, Any],
    result_event: Mapping[str, Any],
) -> bool:
    """Verify a tool-result effect receipt against a separately held secret key."""
    if key is None:
        return False
    try:
        secret = normalize_key(key)
        if secret is None:
            return False
        attestation = result_event.get("effect_attestation")
        effects = result_event.get("effects")
        if not isinstance(attestation, dict) or not isinstance(effects, list):
            return False
        if attestation.get("scheme") != SCHEME:
            return False
        signature = attestation.get("signature")
        if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{64}", signature):
            return False
        before_hash = _state_digest(call_event.get("state_before"))
        if attestation.get("state_before_sha256") != before_hash:
            return False
        after_hash = attestation.get("state_after_sha256")
        if after_hash is not None and (
            not isinstance(after_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", after_hash)
        ):
            return False
        payload = _payload(
            call_id=call_event.get("call_id"),
            tool=call_event.get("tool"),
            arguments=call_event.get("arguments"),
            ok=result_event.get("ok"),
            result=result_event.get("result"),
            effects=effects,
            state_before_sha256=before_hash,
            state_after_sha256=after_hash,
        )
        expected = hmac.new(secret, _canonical(payload), hashlib.sha256).hexdigest()
        return hmac.compare_digest(signature, expected)
    except (TypeError, ValueError, UnicodeError):
        return False
