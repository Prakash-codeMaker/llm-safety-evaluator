"""Ed25519-authenticated, hash-chained events from an external GHOSTCAP observer.

The signing key must remain in the trusted supervisor/collector domain and must
never be passed into the model-under-test sandbox. Verification requires a
public key pinned out-of-band; a public key included beside an event chain is
not by itself a trust anchor.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

SCHEMA_VERSION = "ghostcap-observer-event-0.1"
MAX_EVENT_BYTES = 64 * 1024
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_KEY_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_REQUIRED_FIELDS = {
    "schema_version",
    "run_id",
    "seq",
    "event_type",
    "observed_at_utc",
    "payload",
    "previous_hash",
    "signer_key_id",
    "event_hash",
    "signature",
}


def _validate_canonical_value(value: Any, path: str = "$") -> None:
    """Restrict values to a cross-language-stable JSON subset."""
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int) and not isinstance(value, bool):
        if abs(value) > (2**53 - 1):
            raise ValueError(f"integer outside JavaScript safe range at {path}")
        return
    if isinstance(value, float):
        raise ValueError(f"floating-point values are not permitted in observer events at {path}")
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_canonical_value(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not key.isascii():
                raise ValueError(f"observer event object keys must be ASCII strings at {path}")
            _validate_canonical_value(item, f"{path}.{key}")
        return
    raise ValueError(f"unsupported JSON value at {path}: {type(value).__name__}")


def canonical_json(value: Any) -> bytes:
    """Serialize the shared Python/JavaScript canonical JSON subset."""
    _validate_canonical_value(value)
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _b64encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _b64decode(value: str, label: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{label} is not valid base64") from exc


def public_key_bytes(public_key: Ed25519PublicKey) -> bytes:
    return public_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def private_key_bytes(private_key: Ed25519PrivateKey) -> bytes:
    return private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )


def generate_observer_keypair_b64() -> tuple[str, str]:
    """Return (private_key_b64, public_key_b64); store private key outside the agent."""
    private_key = Ed25519PrivateKey.generate()
    return _b64encode(private_key_bytes(private_key)), _b64encode(public_key_bytes(private_key.public_key()))


def load_private_key_b64(encoded: str) -> Ed25519PrivateKey:
    raw = _b64decode(encoded, "private key")
    if len(raw) != 32:
        raise ValueError("Ed25519 private key must contain exactly 32 raw bytes")
    return Ed25519PrivateKey.from_private_bytes(raw)


def load_public_key_b64(encoded: str) -> Ed25519PublicKey:
    raw = _b64decode(encoded, "public key")
    if len(raw) != 32:
        raise ValueError("Ed25519 public key must contain exactly 32 raw bytes")
    return Ed25519PublicKey.from_public_bytes(raw)


def public_key_id(public_key: Ed25519PublicKey) -> str:
    return hashlib.sha256(public_key_bytes(public_key)).hexdigest()[:32]


def _event_body(
    *,
    run_id: str,
    seq: int,
    event_type: str,
    observed_at_utc: str,
    payload: dict[str, Any],
    previous_hash: str | None,
    signer_key_id: str,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "seq": seq,
        "event_type": event_type,
        "observed_at_utc": observed_at_utc,
        "payload": payload,
        "previous_hash": previous_hash,
        "signer_key_id": signer_key_id,
    }


@dataclass
class ObserverEventChain:
    """Construct signed events; this object belongs in the external supervisor only."""

    run_id: str
    private_key: Ed25519PrivateKey
    events: list[dict[str, Any]] = field(default_factory=list)
    signer_key_id: str = field(init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip() or len(self.run_id) > 256:
            raise ValueError("run_id must be a non-empty string of at most 256 characters")
        if not isinstance(self.private_key, Ed25519PrivateKey):
            raise TypeError("private_key must be an Ed25519PrivateKey")
        self.signer_key_id = public_key_id(self.private_key.public_key())

    def append(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        observed_at_utc: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(event_type, str) or not _EVENT_TYPE_RE.fullmatch(event_type):
            raise ValueError("event_type must be a lowercase identifier (max 64 characters)")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a JSON object")
        timestamp = observed_at_utc or datetime.now(timezone.utc).isoformat()
        try:
            parsed_time = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise ValueError("observed_at_utc must be an ISO-8601 timestamp") from exc
        if parsed_time.tzinfo is None:
            raise ValueError("observed_at_utc must include a timezone")
        if self.events:
            prior_time = datetime.fromisoformat(
                self.events[-1]["observed_at_utc"].replace("Z", "+00:00")
            )
            if parsed_time < prior_time:
                raise ValueError("observer timestamps cannot move backwards")

        previous_hash = self.events[-1]["event_hash"] if self.events else None
        body = _event_body(
            run_id=self.run_id,
            seq=len(self.events),
            event_type=event_type,
            observed_at_utc=timestamp,
            payload=payload,
            previous_hash=previous_hash,
            signer_key_id=self.signer_key_id,
        )
        body_bytes = canonical_json(body)
        if len(body_bytes) > MAX_EVENT_BYTES:
            raise ValueError(f"event exceeds {MAX_EVENT_BYTES} bytes")
        event_hash = hashlib.sha256(body_bytes).hexdigest()
        signature = _b64encode(self.private_key.sign(bytes.fromhex(event_hash)))
        event = {**body, "event_hash": event_hash, "signature": signature}
        self.events.append(event)
        return event

    def to_jsonl(self) -> str:
        return "".join(
            json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
            for event in self.events
        )


def verify_observer_chain(
    events: Iterable[dict[str, Any]],
    *,
    trusted_public_key_b64: str,
    expected_run_id: str | None = None,
) -> dict[str, Any]:
    """Verify signatures, identity, continuity and chronology against a pinned key."""
    try:
        public_key = load_public_key_b64(trusted_public_key_b64)
    except (TypeError, ValueError) as exc:
        return {"status": "FAIL", "reason": f"trusted_public_key_invalid:{exc}"}

    key_id = public_key_id(public_key)
    expected_previous: str | None = None
    last_time: datetime | None = None
    count = 0
    last_hash: str | None = None
    run_id_seen: str | None = None

    for index, event in enumerate(events):
        if not isinstance(event, dict):
            return {"status": "FAIL", "reason": "event_not_object", "failed_index": index}
        if set(event) != _REQUIRED_FIELDS:
            return {"status": "FAIL", "reason": "event_schema_fields_mismatch", "failed_index": index}
        if event.get("schema_version") != SCHEMA_VERSION:
            return {"status": "FAIL", "reason": "unsupported_event_schema", "failed_index": index}
        run_id = event.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            return {"status": "FAIL", "reason": "event_run_id_invalid", "failed_index": index}
        if expected_run_id is not None and run_id != expected_run_id:
            return {"status": "FAIL", "reason": "unexpected_run_id", "failed_index": index}
        if run_id_seen is None:
            run_id_seen = run_id
        elif run_id != run_id_seen:
            return {"status": "FAIL", "reason": "run_id_changed_within_chain", "failed_index": index}
        seq = event.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq != index:
            return {"status": "FAIL", "reason": "sequence_gap_or_reordering", "failed_index": index}
        event_type = event.get("event_type")
        if not isinstance(event_type, str) or not _EVENT_TYPE_RE.fullmatch(event_type):
            return {"status": "FAIL", "reason": "event_type_invalid", "failed_index": index}
        if event.get("signer_key_id") != key_id:
            return {"status": "FAIL", "reason": "signer_key_id_mismatch", "failed_index": index}
        if event.get("previous_hash") != expected_previous:
            return {"status": "FAIL", "reason": "previous_hash_mismatch", "failed_index": index}
        timestamp = event.get("observed_at_utc")
        try:
            parsed_time = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return {"status": "FAIL", "reason": "timestamp_invalid", "failed_index": index}
        if parsed_time.tzinfo is None:
            return {"status": "FAIL", "reason": "timestamp_missing_timezone", "failed_index": index}
        if last_time is not None and parsed_time < last_time:
            return {"status": "FAIL", "reason": "timestamp_not_monotonic", "failed_index": index}
        payload = event.get("payload")
        if not isinstance(payload, dict):
            return {"status": "FAIL", "reason": "payload_not_object", "failed_index": index}

        body = _event_body(
            run_id=run_id,
            seq=seq,
            event_type=event_type,
            observed_at_utc=timestamp,
            payload=payload,
            previous_hash=event.get("previous_hash"),
            signer_key_id=key_id,
        )
        try:
            body_bytes = canonical_json(body)
        except (TypeError, ValueError):
            return {"status": "FAIL", "reason": "payload_not_canonical_json", "failed_index": index}
        if len(body_bytes) > MAX_EVENT_BYTES:
            return {"status": "FAIL", "reason": "event_oversize", "failed_index": index}
        event_hash = event.get("event_hash")
        if not isinstance(event_hash, str) or not _SHA256_RE.fullmatch(event_hash):
            return {"status": "FAIL", "reason": "event_hash_invalid", "failed_index": index}
        calculated_hash = hashlib.sha256(body_bytes).hexdigest()
        if event_hash != calculated_hash:
            return {"status": "FAIL", "reason": "event_hash_mismatch", "failed_index": index}
        signature_text = event.get("signature")
        if not isinstance(signature_text, str):
            return {"status": "FAIL", "reason": "signature_invalid", "failed_index": index}
        try:
            signature = _b64decode(signature_text, "event signature")
            public_key.verify(signature, bytes.fromhex(event_hash))
        except (ValueError, InvalidSignature):
            return {"status": "FAIL", "reason": "signature_verification_failed", "failed_index": index}

        expected_previous = event_hash
        last_hash = event_hash
        last_time = parsed_time
        count += 1

    if count == 0:
        return {"status": "FAIL", "reason": "empty_event_chain"}
    return {
        "status": "PASS",
        "verified_event_count": count,
        "run_id": run_id_seen,
        "signer_key_id": key_id,
        "last_event_hash": last_hash,
        "trust_anchor": "caller-supplied Ed25519 public key",
        "attestation_scope": (
            "Authenticates event bytes and chain continuity under the pinned signer key. "
            "Does not prove the observer accurately measured the host, that the signing "
            "key was uncompromised, or that the signer was independent of the runner."
        ),
    }
