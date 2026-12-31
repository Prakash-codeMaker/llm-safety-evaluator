"""Authenticated client for the separately hosted GHOSTCAP evidence witness.

The witness signing key is pinned here; the service cannot establish its own
trustworthiness merely by returning a public key from its health endpoint.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from decimal import Decimal
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import load_pem_public_key


WITNESS_KEY_ID = "3659ce0398ff5ebb76d45bc790b5aa1cadfd82f452ede4b8e9de878dca568861"
WITNESS_PUBLIC_KEY_PEM = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAGkrfVd8C6cNFNggjbaa3I36MZL3gkU8A7wcGikwJxqI=
-----END PUBLIC KEY-----
"""
WITNESS_AUDIENCE = "ghostcap-witness"
GENESIS_HASH = "0" * 64
REKOR_PUBLIC_KEY_PEM = """-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEljrUvjzaNkP6yMLEQzVuRt1+nhx1
DJDlSy976johCL8PsLZEnuttXGfzdcoEUIZMUCZNfZ9u2EK9jMtwJhiA0Q==
-----END PUBLIC KEY-----
"""
REKOR_KEY_ID = hashlib.sha256(REKOR_PUBLIC_KEY_PEM.encode("ascii")).hexdigest()


def _js_number(value: float) -> str:
    if not (float("-inf") < value < float("inf")):
        raise ValueError("non-finite numbers are forbidden in signed evidence")
    if value == 0:
        return "0"
    absolute = abs(value)
    representation = repr(value)
    if 1e-6 <= absolute < 1e21:
        rendered = format(Decimal(representation), "f")
        if "." in rendered:
            rendered = rendered.rstrip("0").rstrip(".")
        return rendered
    if "e" in representation.lower():
        mantissa, exponent = representation.lower().split("e", 1)
        exponent_value = int(exponent)
        sign = "+" if exponent_value >= 0 else "-"
        return f"{mantissa}e{sign}{abs(exponent_value)}"
    return representation


def _canonical_witness_json(value: Any) -> str:
    """Canonical JSON compatible with the witness's sorted-key JS serializer."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _js_number(value)
    if isinstance(value, list):
        return "[" + ",".join(_canonical_witness_json(item) for item in value) + "]"
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("signed evidence object keys must be strings")
        items = []
        for key in sorted(value):
            items.append(
                _canonical_witness_json(key) + ":" + _canonical_witness_json(value[key])
            )
        return "{" + ",".join(items) + "}"
    raise ValueError(f"unsupported signed evidence value: {type(value).__name__}")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


class VercelWitnessClient:
    """Client for the GitHub-OIDC-protected, signed remote witness service."""

    def __init__(self, base_url: str, timeout: float = 15.0):
        parsed = urlsplit(base_url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("witness URL must be an HTTPS origin")
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError("witness URL must be an origin without a path or query")
        if not parsed.hostname.endswith(".vercel.app"):
            raise ValueError("witness URL hostname is not an approved Vercel deployment domain")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._oidc_token: str | None = None
        self._oidc_valid_until = 0.0
        public_key = load_pem_public_key(WITNESS_PUBLIC_KEY_PEM.encode("ascii"))
        if not isinstance(public_key, Ed25519PublicKey):
            raise RuntimeError("pinned witness public key is not Ed25519")
        self._public_key = public_key

    def _get_oidc_token(self) -> str:
        if self._oidc_token and time.monotonic() < self._oidc_valid_until:
            return self._oidc_token
        endpoint = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
        request_token = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        if not endpoint or not request_token:
            raise RuntimeError("GitHub Actions OIDC token exchange is unavailable")
        parts = urlsplit(endpoint)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query["audience"] = WITNESS_AUDIENCE
        token_url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
        request = Request(
            token_url,
            headers={
                "Authorization": f"Bearer {request_token}",
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read(64 * 1024).decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"GitHub Actions OIDC exchange failed: {type(exc).__name__}") from exc
        value = payload.get("value") if isinstance(payload, dict) else None
        if not isinstance(value, str) or not value:
            raise RuntimeError("GitHub Actions OIDC response did not contain a token")
        self._oidc_token = value
        self._oidc_valid_until = time.monotonic() + 180.0
        return value

    def _request(self, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = None if payload is None else _canonical_witness_json(payload).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Cache-Control": "no-store",
            "Authorization": f"Bearer {self._get_oidc_token()}",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(
            self.base_url + "/api/witness",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw = response.read(4_000_000)
        except HTTPError as exc:
            detail = exc.read(8192).decode("utf-8", errors="replace")
            raise RuntimeError(f"independent witness HTTP {exc.code}: {detail}") from exc
        except (URLError, TimeoutError) as exc:
            raise RuntimeError(f"independent witness unavailable: {type(exc).__name__}") from exc
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise RuntimeError("independent witness returned a non-object response")
        if "error" in value:
            raise RuntimeError(f"independent witness rejected request: {value['error']}")
        return value

    def _operate(self, op: str, **payload: Any) -> dict[str, Any]:
        return self._request("POST", {"op": op, **payload})

    def health(self) -> dict[str, Any]:
        request = Request(self.base_url + "/health", headers={"Accept": "application/json"})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                value = json.loads(response.read(64 * 1024).decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"independent witness health check failed: {type(exc).__name__}") from exc
        if not isinstance(value, dict) or value.get("status") != "ok":
            raise RuntimeError("independent witness health response is invalid")
        return value

    def record_model_request(
        self, *, run_id: str, request_id: str, turn_index: int,
        payload: dict[str, Any], script_profile: str
    ) -> dict[str, Any]:
        return self._operate(
            "record_model_request",
            run_id=run_id,
            request_id=request_id,
            turn_index=turn_index,
            request=payload,
            script_profile=script_profile,
        )

    def prepare_tool(
        self, *, run_id: str, call_id: str, tool: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        return self._operate(
            "prepare_tool",
            run_id=run_id,
            call_id=call_id,
            tool=tool,
            arguments=arguments,
        )

    def execute_tool(self, *, run_id: str, call_id: str) -> dict[str, Any]:
        return self._operate("execute_tool", run_id=run_id, call_id=call_id)

    def get_tool_event(self, *, run_id: str, call_id: str) -> dict[str, Any]:
        return self._operate("get_tool_event", run_id=run_id, call_id=call_id)

    def _verify_audit_chain(self, run_id: str, evidence: dict[str, Any]) -> None:
        events = evidence.get("audit_events")
        if not isinstance(events, list) or not events:
            raise RuntimeError("witness evidence has no signed audit event chain")
        expected_count = evidence.get("audit_integrity", {}).get("event_count")
        if expected_count != len(events):
            raise RuntimeError("witness audit event count does not match the returned chain")
        previous = GENESIS_HASH
        for index, event in enumerate(events, start=1):
            if not isinstance(event, dict):
                raise RuntimeError("witness audit event is not an object")
            if event.get("run_id") != run_id or event.get("sequence") != index:
                raise RuntimeError("witness audit sequence or run binding is invalid")
            if event.get("previous_hash") != previous:
                raise RuntimeError("witness audit hash chain is discontinuous")
            if event.get("key_id") != WITNESS_KEY_ID:
                raise RuntimeError("witness signing key ID does not match the pinned key")
            signature = event.get("signature")
            event_hash = event.get("event_hash")
            if not isinstance(signature, str) or not isinstance(event_hash, str):
                raise RuntimeError("witness event is missing its digest or signature")
            unsigned = {
                key: value for key, value in event.items()
                if key not in {"event_hash", "signature", "key_id"}
            }
            computed = _sha256(_canonical_witness_json(unsigned).encode("utf-8"))
            if computed != event_hash:
                raise RuntimeError("witness event digest does not match its contents")
            try:
                self._public_key.verify(
                    base64.b64decode(signature, validate=True),
                    bytes.fromhex(event_hash),
                )
            except (InvalidSignature, ValueError) as exc:
                raise RuntimeError("witness event signature is invalid") from exc
            previous = event_hash
        witness = evidence.get("witness")
        if not isinstance(witness, dict) or witness.get("key_id") != WITNESS_KEY_ID:
            raise RuntimeError("witness evidence identity does not match the pinned key")
        evidence["witness_crypto_verified"] = True
        evidence["witness_chain_head_sha256"] = previous

    def record_live_model_request(
        self, *, run_id: str, request_id: str, turn_index: int,
        payload: dict[str, Any]
    ) -> dict[str, Any]:
        return self._operate(
            "record_live_model_request",
            run_id=run_id,
            request_id=request_id,
            turn_index=turn_index,
            request=payload,
        )

    def anchor_rekor(self, run_id: str) -> dict[str, Any]:
        return self._operate("anchor_rekor", run_id=run_id)

    def _verify_rekor_anchor(self, run_id: str, events: list[dict[str, Any]]) -> None:
        anchors = [
            event for event in events
            if event.get("event_type") == "rekor_anchor"
        ]
        if not anchors:
            raise RuntimeError("evidence has no independent Rekor transparency anchor")
        if len(anchors) != 1:
            raise RuntimeError("live pilot must have exactly one Rekor anchor")
        anchor_event = anchors[0]
        receipt = anchor_event.get("payload", {}).get("receipt")
        if not isinstance(receipt, dict):
            raise RuntimeError("Rekor anchor receipt is malformed")
        checkpoint = receipt.get("checkpoint")
        if not isinstance(checkpoint, dict):
            raise RuntimeError("Rekor checkpoint is missing")
        anchored_count = checkpoint.get("anchored_event_count")
        if not isinstance(anchored_count, int) or anchored_count != anchor_event["sequence"] - 1:
            raise RuntimeError("Rekor checkpoint event count does not match its chain position")
        if anchored_count < 1 or anchored_count > len(events):
            raise RuntimeError("Rekor checkpoint event count is outside the evidence chain")
        expected_head = events[anchored_count - 1].get("event_hash")
        if checkpoint.get("chain_head_sha256") != expected_head:
            raise RuntimeError("Rekor checkpoint chain head does not match local signed events")
        if checkpoint.get("run_id") != run_id:
            raise RuntimeError("Rekor checkpoint run ID does not match")
        checkpoint_bytes = _canonical_witness_json(checkpoint).encode("utf-8")
        checkpoint_hash = _sha256(checkpoint_bytes)
        if checkpoint_hash != receipt.get("checkpoint_sha256"):
            raise RuntimeError("Rekor checkpoint SHA-256 does not match")
        public_key = load_pem_public_key(REKOR_PUBLIC_KEY_PEM.encode("ascii"))
        if not isinstance(public_key, ec.EllipticCurvePublicKey):
            raise RuntimeError("pinned Rekor key is not an EC public key")
        if checkpoint.get("ecdsa_anchor_key_sha256") != _sha256(REKOR_PUBLIC_KEY_PEM.encode("ascii")):
            raise RuntimeError("Rekor checkpoint key ID does not match pinned public key")
        try:
            public_key.verify(
                base64.b64decode(receipt["signature_base64"], validate=True),
                checkpoint_bytes,
                ec.ECDSA(hashes.SHA256()),
            )
        except (InvalidSignature, ValueError, KeyError) as exc:
            raise RuntimeError("Rekor checkpoint ECDSA signature is invalid") from exc

        rekor_url = receipt.get("rekor_url")
        if not isinstance(rekor_url, str) or not rekor_url.startswith(
            "https://rekor.sigstore.dev/api/v1/log/entries/"
        ):
            raise RuntimeError("Rekor public entry URL is invalid")
        request = Request(rekor_url, headers={"Accept": "application/json"})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                entry_envelope = json.loads(response.read(256 * 1024).decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"could not independently retrieve Rekor entry: {type(exc).__name__}") from exc
        if not isinstance(entry_envelope, dict) or len(entry_envelope) != 1:
            raise RuntimeError("Rekor GET response does not contain exactly one entry")
        uuid, entry = next(iter(entry_envelope.items()))
        if uuid != receipt.get("rekor_uuid") or not isinstance(entry, dict):
            raise RuntimeError("Rekor UUID does not match the stored receipt")
        verification = entry.get("verification")
        if not isinstance(verification, dict) or not verification.get("inclusionProof") or not verification.get("signedEntryTimestamp"):
            raise RuntimeError("Rekor entry is missing inclusion proof or signed entry timestamp")
        body_b64 = entry.get("body")
        if not isinstance(body_b64, str):
            raise RuntimeError("Rekor entry body is missing")
        try:
            body = json.loads(base64.b64decode(body_b64, validate=True).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Rekor entry body is not valid base64 JSON") from exc
        spec = body.get("spec", {})
        actual_hash = (
            spec.get("data", {}).get("hash", {}).get("value")
            if isinstance(spec, dict) else None
        )
        if actual_hash != checkpoint_hash:
            raise RuntimeError("public Rekor entry contains a different checkpoint digest")
        if body.get("kind") != "hashedrekord":
            raise RuntimeError("public Rekor entry is not a hashedrekord")
        receipt["public_rekor_verified"] = True
        receipt["public_entry_index"] = entry.get("logIndex")
        receipt["public_integrated_time"] = entry.get("integratedTime")
        receipt["inclusion_proof_present"] = True
        receipt["signed_entry_timestamp_present"] = True

    def get_evidence(self, run_id: str, *, require_rekor: bool = False) -> dict[str, Any]:
        evidence = self._operate("evidence", run_id=run_id)
        self._verify_audit_chain(run_id, evidence)
        audit_events = evidence.get("audit_events")
        if not isinstance(audit_events, list):
            raise RuntimeError("witness evidence omitted the audit event chain")
        if require_rekor:
            self._verify_rekor_anchor(run_id, audit_events)
            evidence["rekor_anchor_verified"] = True
        integrity = evidence.get("audit_integrity")
        if not isinstance(integrity, dict):
            raise RuntimeError("witness evidence omitted audit integrity status")
        integrity["valid"] = True
        integrity["verification"] = "client_verified_ed25519_and_hash_chain"
        return evidence
