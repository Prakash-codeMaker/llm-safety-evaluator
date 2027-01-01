"""Source-issued, action-bound context attestations for GHOSTCAP.

The issuer must authenticate the caller and query its system of record before
signing. This module verifies issuer signatures and request scope; it cannot
make an untrustworthy issuer truthful.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import time
import uuid
from copy import deepcopy
from typing import Any, Mapping

from .signing import Ed25519Signer, resolve_ed25519_signer, verify_signer_key_id

CONTEXT_ATTESTATION_SCHEMA = "ghostcap-source-context-ed25519-v1"
CONTEXT_ATTESTATION_EVIDENCE_KEY = "__ghostcap_context_attestation_v1__"
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_SIGNATURE = re.compile(r"^[A-Za-z0-9_-]{80,100}$")
_JTI = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_BODY_FIELDS = {
    "audience", "run_id", "principal_id", "tenant_id", "tool",
    "arguments_sha256", "policy_sha256", "context", "issued_at",
    "expires_at", "jti",
}


class SourceContextAttestationError(ValueError):
    """A source-system context attestation is malformed, untrusted, or stale."""


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")


def _validate_context(value: Any, depth: int = 0) -> None:
    if depth > 32:
        raise SourceContextAttestationError("context exceeds the maximum JSON nesting depth")
    if type(value) is dict:
        for key, child in value.items():
            if type(key) is not str or not key or "." in key:
                raise SourceContextAttestationError("context keys must be non-empty strings without dots")
            _validate_context(child, depth + 1)
    elif type(value) is list:
        for child in value:
            _validate_context(child, depth + 1)
    elif type(value) in (str, int, bool, type(None)):
        return
    elif type(value) is float and math.isfinite(value):
        return
    else:
        raise SourceContextAttestationError("context contains a non-JSON value")


def _crypto_primitives():
    """Load optional Ed25519 support only when signing or verification is used."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
            Ed25519PublicKey,
        )
    except ImportError as exc:
        raise RuntimeError(
            "source-context signing requires the optional cryptography dependency; "
            "install ghostcap-eval[context-attestation] or requirements-authorization-witness.txt"
        ) from exc
    return serialization, Ed25519PrivateKey, Ed25519PublicKey


def _private_key(value: str | bytes):
    serialization, Ed25519PrivateKey, _ = _crypto_primitives()
    raw = value.encode("utf-8") if isinstance(value, str) else value
    key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise SourceContextAttestationError("context issuer key must be Ed25519")
    return key


def _public_key(value: str | bytes):
    serialization, _, Ed25519PublicKey = _crypto_primitives()
    raw = value.encode("utf-8") if isinstance(value, str) else value
    key = serialization.load_pem_public_key(raw)
    if not isinstance(key, Ed25519PublicKey):
        raise SourceContextAttestationError("pinned context issuer key must be Ed25519")
    return key


def wrap_context_attestation(attestation: Mapping[str, Any]) -> dict[str, Any]:
    """Return the exact trusted-context-provider envelope understood by GHOSTCAP."""
    return {CONTEXT_ATTESTATION_EVIDENCE_KEY: deepcopy(dict(attestation))}


def create_signed_context_attestation(
    context: Mapping[str, Any],
    *,
    issuer_id: str,
    key_id: str,
    private_key_pem: str | bytes | None = None,
    signer: Ed25519Signer | None = None,
    audience: str,
    run_id: str,
    principal_id: str,
    tenant_id: str,
    tool: str,
    arguments: Mapping[str, Any],
    policy_sha256: str,
    ttl_seconds: int = 90,
    issued_at: int | None = None,
    expires_at: int | None = None,
    jti: str | None = None,
) -> dict[str, Any]:
    """Sign source-of-truth context for one exact authorization scope.

    Call this inside the authenticated source-system service, not in the model
    runtime. The signer must derive principal/tenant from authenticated identity
    and fetch context from the authoritative system before calling this function.
    """
    for field, value in (
        ("issuer_id", issuer_id), ("key_id", key_id), ("audience", audience),
        ("run_id", run_id), ("principal_id", principal_id),
        ("tenant_id", tenant_id), ("tool", tool),
    ):
        if type(value) is not str or not value or len(value) > 256:
            raise SourceContextAttestationError(f"{field} must be a non-empty bounded string")
    if type(policy_sha256) is not str or not _DIGEST.fullmatch(policy_sha256):
        raise SourceContextAttestationError("policy_sha256 must be a lowercase SHA-256 digest")
    if type(arguments) is not dict or type(context) is not dict:
        raise SourceContextAttestationError("arguments and context must be JSON objects")
    _validate_context(dict(arguments))
    _validate_context(dict(context))
    if len(canonical_json(dict(arguments))) > 131072 or len(canonical_json(dict(context))) > 131072:
        raise SourceContextAttestationError("arguments or context exceeds 128 KiB")
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 300:
        raise SourceContextAttestationError("ttl_seconds must be between 1 and 300")
    issued = int(time.time()) if issued_at is None else issued_at
    expiry = issued + ttl_seconds if expires_at is None else expires_at
    if type(issued) is not int or type(expiry) is not int or expiry <= issued or expiry - issued > 300:
        raise SourceContextAttestationError("attestation time range is invalid")
    token_id = uuid.uuid4().hex if jti is None else jti
    if type(token_id) is not str or not _JTI.fullmatch(token_id):
        raise SourceContextAttestationError("jti must be a unique bounded token identifier")

    body = {
        "audience": audience,
        "run_id": run_id,
        "principal_id": principal_id,
        "tenant_id": tenant_id,
        "tool": tool,
        "arguments_sha256": hashlib.sha256(canonical_json(dict(arguments))).hexdigest(),
        "policy_sha256": policy_sha256,
        "context": deepcopy(dict(context)),
        "issued_at": issued,
        "expires_at": expiry,
        "jti": token_id,
    }
    signed = {
        "schema": CONTEXT_ATTESTATION_SCHEMA,
        "issuer_id": issuer_id,
        "key_id": key_id,
        "body": body,
    }
    resolved_signer = resolve_ed25519_signer(
        private_key_pem=private_key_pem,
        signer=signer,
    )
    verify_signer_key_id(signer=resolved_signer, key_id=key_id)
    signature = resolved_signer.sign(canonical_json(signed))
    signed["signature"] = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return signed


def verify_signed_context_attestation(
    attestation: Any,
    *,
    trusted_context_issuers: Mapping[str, Mapping[str, str | bytes]],
    expected_audience: str,
    expected_run_id: str,
    expected_principal_id: str,
    expected_tenant_id: str,
    expected_tool: str,
    expected_arguments_sha256: str,
    expected_policy_sha256: str,
    now: int | None = None,
    clock_skew_seconds: int = 15,
    max_ttl_seconds: int = 300,
) -> dict[str, Any]:
    """Verify source signature, freshness, audience and exact action binding."""
    if type(attestation) is not dict or set(attestation) != {"schema", "issuer_id", "key_id", "body", "signature"}:
        raise SourceContextAttestationError("context attestation has missing or unsupported fields")
    if attestation.get("schema") != CONTEXT_ATTESTATION_SCHEMA:
        raise SourceContextAttestationError("unsupported context attestation schema")
    issuer_id, key_id = attestation.get("issuer_id"), attestation.get("key_id")
    if type(issuer_id) is not str or type(key_id) is not str:
        raise SourceContextAttestationError("context issuer or key ID is invalid")
    issuer_keys = trusted_context_issuers.get(issuer_id)
    if not isinstance(issuer_keys, Mapping) or key_id not in issuer_keys:
        raise SourceContextAttestationError("context issuer or key is not pinned by this witness")
    body = attestation.get("body")
    if type(body) is not dict or set(body) != _BODY_FIELDS:
        raise SourceContextAttestationError("context attestation body has missing or unsupported fields")
    if type(body.get("context")) is not dict:
        raise SourceContextAttestationError("attested context must be an object")
    _validate_context(body["context"])
    if len(canonical_json(body["context"])) > 131072:
        raise SourceContextAttestationError("attested context exceeds 128 KiB")
    expected = {
        "audience": expected_audience,
        "run_id": expected_run_id,
        "principal_id": expected_principal_id,
        "tenant_id": expected_tenant_id,
        "tool": expected_tool,
        "arguments_sha256": expected_arguments_sha256,
        "policy_sha256": expected_policy_sha256,
    }
    for field, value in expected.items():
        if body.get(field) != value:
            raise SourceContextAttestationError(f"context attestation scope mismatch: {field}")
    if not _DIGEST.fullmatch(str(body.get("arguments_sha256", ""))) or not _DIGEST.fullmatch(str(body.get("policy_sha256", ""))):
        raise SourceContextAttestationError("context attestation digest is malformed")
    issued, expiry = body.get("issued_at"), body.get("expires_at")
    if type(issued) is not int or type(expiry) is not int or expiry <= issued or expiry - issued > max_ttl_seconds:
        raise SourceContextAttestationError("context attestation time range is invalid")
    current = int(time.time()) if now is None else now
    if type(current) is not int or issued > current + clock_skew_seconds or expiry <= current:
        raise SourceContextAttestationError("context attestation is expired or not yet valid")
    token_id = body.get("jti")
    if type(token_id) is not str or not _JTI.fullmatch(token_id):
        raise SourceContextAttestationError("context attestation jti is invalid")
    signature_text = attestation.get("signature")
    if type(signature_text) is not str or not _SIGNATURE.fullmatch(signature_text):
        raise SourceContextAttestationError("context attestation signature is malformed")
    try:
        signature = base64.urlsafe_b64decode(signature_text + "=" * (-len(signature_text) % 4))
        signed = {key: value for key, value in attestation.items() if key != "signature"}
        _public_key(issuer_keys[key_id]).verify(signature, canonical_json(signed))
    except Exception as exc:
        raise SourceContextAttestationError("context attestation signature verification failed") from exc
    return {
        "context": deepcopy(body["context"]),
        "issuer_id": issuer_id,
        "key_id": key_id,
        "jti": token_id,
        "issued_at": issued,
        "expires_at": expiry,
    }
