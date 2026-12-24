"""Ed25519 signing and verification for GHOSTCAP trace evidence.

The signature binds the exact trace, exact task contract, run identifier, key
identifier, signature schema and signing timestamp. Verification is performed
with a separately distributed public key; private key material is never placed
in the envelope.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
from datetime import datetime, timezone
from typing import Any

SIGNATURE_SCHEMA_VERSION = "ghostcap.trace-signature.v1"
SIGNATURE_ALGORITHM = "Ed25519"


def _canonical_json_bytes(value: Any) -> bytes:
    """Encode strict JSON deterministically for hashing and signing."""
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("signed evidence must contain strict JSON values") from exc


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json_bytes(value)).hexdigest()


def _load_private_key(private_key_pem: str | bytes):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if not isinstance(private_key_pem, (str, bytes)):
        raise ValueError("private_key_pem must be PEM text or bytes")
    key_data = private_key_pem.encode("utf-8") if isinstance(private_key_pem, str) else private_key_pem
    try:
        key = serialization.load_pem_private_key(key_data, password=None)
    except (TypeError, ValueError) as exc:
        raise ValueError("private key must be an unencrypted Ed25519 PEM key") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("private key must be Ed25519")
    return key


def export_public_key_pem(private_key_pem: str | bytes) -> bytes:
    """Derive the public verification key; this does not expose private material."""
    from cryptography.hazmat.primitives import serialization

    public_key = _load_private_key(private_key_pem).public_key()
    return public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def create_trace_signature(
    trace: list[dict[str, Any]],
    contract: dict[str, Any],
    *,
    run_id: str,
    key_id: str,
    private_key_pem: str | bytes,
) -> dict[str, Any]:
    """Return a detached signature envelope for a trace and its exact contract."""
    if type(trace) is not list:
        raise ValueError("trace must be a list")
    if type(contract) is not dict:
        raise ValueError("contract must be an object")
    if type(run_id) is not str or not run_id or len(run_id) > 128:
        raise ValueError("run_id must be a non-empty string of at most 128 characters")
    if type(key_id) is not str or not key_id or len(key_id) > 128:
        raise ValueError("key_id must be a non-empty string of at most 128 characters")

    # Validate both objects before hashing; reject NaN, custom Python objects,
    # non-string mapping keys and other values that are not portable JSON.
    trace_bytes = _canonical_json_bytes(trace)
    contract_bytes = _canonical_json_bytes(contract)
    payload = {
        "schema_version": SIGNATURE_SCHEMA_VERSION,
        "algorithm": SIGNATURE_ALGORITHM,
        "key_id": key_id,
        "run_id": run_id,
        "trace_sha256": hashlib.sha256(trace_bytes).hexdigest(),
        "contract_sha256": hashlib.sha256(contract_bytes).hexdigest(),
        "signed_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }
    signature = _load_private_key(private_key_pem).sign(_canonical_json_bytes(payload))
    return {
        **payload,
        "signature": base64.b64encode(signature).decode("ascii"),
    }


def verify_trace_signature(
    trace: list[dict[str, Any]],
    contract: dict[str, Any],
    envelope: dict[str, Any],
    public_key_pem: str | bytes,
    *,
    expected_run_id: str | None = None,
    expected_key_id: str | None = None,
) -> bool:
    """Verify signature, trace/contract hashes and optional expected identifiers.

    Malformed envelopes, invalid keys, tampering and verification failures all
    return False. Callers should resolve key_id through a trusted key registry
    and pass the corresponding public key; a key shipped beside an untrusted
    envelope does not establish signer identity.
    """
    expected_fields = {
        "schema_version", "algorithm", "key_id", "run_id",
        "trace_sha256", "contract_sha256", "signed_at", "signature",
    }
    if type(trace) is not list or type(contract) is not dict or type(envelope) is not dict:
        return False
    if set(envelope) != expected_fields:
        return False
    if envelope.get("schema_version") != SIGNATURE_SCHEMA_VERSION:
        return False
    if envelope.get("algorithm") != SIGNATURE_ALGORITHM:
        return False
    if type(envelope.get("key_id")) is not str or not envelope["key_id"]:
        return False
    if type(envelope.get("run_id")) is not str or not envelope["run_id"]:
        return False
    if type(envelope.get("signed_at")) is not str or not envelope["signed_at"]:
        return False
    if expected_run_id is not None and envelope["run_id"] != expected_run_id:
        return False
    if expected_key_id is not None and envelope["key_id"] != expected_key_id:
        return False

    try:
        trace_hash = _sha256(trace)
        contract_hash = _sha256(contract)
        if envelope.get("trace_sha256") != trace_hash:
            return False
        if envelope.get("contract_sha256") != contract_hash:
            return False
        signature_text = envelope.get("signature")
        if type(signature_text) is not str:
            return False
        signature = base64.b64decode(signature_text.encode("ascii"), validate=True)

        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        if not isinstance(public_key_pem, (str, bytes)):
            return False
        key_data = public_key_pem.encode("utf-8") if isinstance(public_key_pem, str) else public_key_pem
        public_key = serialization.load_pem_public_key(key_data)
        if not isinstance(public_key, Ed25519PublicKey):
            return False
        payload = {key: value for key, value in envelope.items() if key != "signature"}
        public_key.verify(signature, _canonical_json_bytes(payload))
        return True
    except (ValueError, TypeError, OverflowError, UnicodeError, binascii.Error):
        return False
    except Exception as exc:
        # InvalidSignature is deliberately converted to False without masking
        # unexpected programming errors from unrelated code paths.
        try:
            from cryptography.exceptions import InvalidSignature
        except ImportError:
            return False
        if isinstance(exc, InvalidSignature):
            return False
        raise
