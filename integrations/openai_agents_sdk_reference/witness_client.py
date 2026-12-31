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
from cryptography.hazmat.primitives.serialization import load_der_public_key, load_pem_public_key


WITNESS_KEY_ID = "3659ce0398ff5ebb76d45bc790b5aa1cadfd82f452ede4b8e9de878dca568861"
WITNESS_PUBLIC_KEY_PEM = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAGkrfVd8C6cNFNggjbaa3I36MZL3gkU8A7wcGikwJxqI=
-----END PUBLIC KEY-----
"""
WITNESS_AUDIENCE = "ghostcap-witness"
GENESIS_HASH = "0" * 64
# The previous key's private half was exposed in the public Rekor v4
# hashedrekord record. It is revoked and MUST NOT be accepted again.
COMPROMISED_GHOSTCAP_ANCHOR_PUBLIC_KEY_SHA256 = "cb2f71d299dc2474639fafa96638af9af4fd9cf0d20c1828bf1929faa27dcdba"

# Fresh ECDSA P-256 checkpoint key, rotated after the v4 disclosure.
GHOSTCAP_ANCHOR_PUBLIC_KEY_PEM = """-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0DAQcDQgAEk7KsSZLaUAk7OyZ2RegSq45GmWuj
PofPkHor93gCkZVUW5FinY/yKhyvhxBejXEnpNRwIERY7yBKpheuiOD0bw==
-----END PUBLIC KEY-----
"""

# Sigstore's production Rekor v1 trust-root entry from
# sigstore/root-signing/targets/trusted_root.json (TUF-distributed).
# This is the Rekor log key, not the GHOSTCAP checkpoint-signing key.
REKOR_LOG_PUBLIC_KEY_DER_B64 = (
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE2G2Y+2tabdTV5BcGiBIx0a9fAFwrk"
    "BbmLSGtks4L3qX6yYY0zufBnhC8Ur/iy55GhWP/9A/bY2LhC30M9+RYtw=="
)
REKOR_LOG_ID_HEX = "c0d23d6ad406973f9559f3ba2d1ca01f84147d8ffc5b8445c224f98b9591801d"
REKOR_LOG_ORIGIN = "rekor.sigstore.dev"
REKOR_KEY_ID_PREFIX = bytes.fromhex(REKOR_LOG_ID_HEX)[:4]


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



def _rekor_canonical_json(value: Any) -> bytes:
    """RFC 8785-compatible canonical JSON for Rekor v1's signed entry envelope.

    Rekor v1 hashedrekord responses contain ASCII object keys and JSON
    primitives in this envelope. Non-finite and unsafe integer values fail
    closed rather than being serialized differently by Python and JavaScript.
    """
    def validate(item: Any) -> None:
        if item is None or isinstance(item, (str, bool)):
            return
        if isinstance(item, int):
            if abs(item) > (2**53 - 1):
                raise ValueError("Rekor JCS integer exceeds the interoperable safe range")
            return
        if isinstance(item, float):
            if not (float("-inf") < item < float("inf")):
                raise ValueError("Rekor JCS cannot encode non-finite numbers")
            return
        if isinstance(item, list):
            for child in item:
                validate(child)
            return
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str) or not key.isascii():
                    raise ValueError("Rekor v1 signed-envelope keys must be ASCII strings")
                validate(child)
            return
        raise ValueError(f"unsupported Rekor JCS value: {type(item).__name__}")

    validate(value)
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _rekor_log_public_key():
    der = base64.b64decode(REKOR_LOG_PUBLIC_KEY_DER_B64, validate=True)
    if _sha256(der) != REKOR_LOG_ID_HEX:
        raise RuntimeError("pinned Rekor trust-root key does not match its log ID")
    key = load_der_public_key(der)
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
        raise RuntimeError("pinned Rekor production log key is not ECDSA P-256")
    return der, key


def _verify_rekor_signed_entry_timestamp(entry: dict[str, Any], log_key) -> None:
    verification = entry.get("verification")
    if not isinstance(verification, dict):
        raise RuntimeError("Rekor entry omitted its verification envelope")
    timestamp_b64 = verification.get("signedEntryTimestamp")
    if not isinstance(timestamp_b64, str):
        raise RuntimeError("Rekor entry omitted its signed entry timestamp")
    unsigned_entry = {key: value for key, value in entry.items() if key != "verification"}
    payload = _rekor_canonical_json(unsigned_entry)
    try:
        signature = base64.b64decode(timestamp_b64, validate=True)
        log_key.verify(signature, payload, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise RuntimeError("Rekor signed-entry-timestamp signature is invalid") from exc


def _verify_rekor_checkpoint(
    checkpoint_note: str,
    *,
    expected_tree_id: int,
    expected_tree_size: int,
    expected_root_hash_hex: str,
    log_der: bytes,
    log_key,
) -> None:
    if not isinstance(checkpoint_note, str) or len(checkpoint_note) > 16_384:
        raise RuntimeError("Rekor inclusion checkpoint is missing or oversized")
    lines = checkpoint_note.splitlines()
    try:
        separator = lines.index("")
    except ValueError as exc:
        raise RuntimeError("Rekor signed checkpoint has no signature separator") from exc
    note_lines = lines[:separator]
    signature_lines = lines[separator + 1:]
    if len(note_lines) < 3 or not signature_lines:
        raise RuntimeError("Rekor signed checkpoint is incomplete")
    expected_origin = f"{REKOR_LOG_ORIGIN} - {expected_tree_id}"
    if note_lines[0] != expected_origin:
        raise RuntimeError("Rekor checkpoint origin/tree ID does not match the entry UUID")
    try:
        tree_size = int(note_lines[1], 10)
        root_hash = base64.b64decode(note_lines[2], validate=True)
    except (ValueError, TypeError) as exc:
        raise RuntimeError("Rekor checkpoint tree size or root hash is malformed") from exc
    if tree_size != expected_tree_size:
        raise RuntimeError("Rekor checkpoint tree size does not match the inclusion proof")
    if len(root_hash) != 32 or root_hash.hex() != expected_root_hash_hex:
        raise RuntimeError("Rekor checkpoint root hash does not match the inclusion proof")

    # Rekor v1 uses the Go signed-note format: the first four bytes of the
    # base64 signature are SHA256(DER public key)[:4]; the remainder is ECDSA.
    note_payload = ("\n".join(note_lines) + "\n").encode("utf-8")
    expected_key_hint = hashlib.sha256(log_der).digest()[:4]
    signature_verified = False
    for line in signature_lines:
        if not line.startswith("— "):
            continue
        pieces = line.split(" ", 2)
        if len(pieces) != 3 or pieces[1] != REKOR_LOG_ORIGIN:
            continue
        try:
            encoded = base64.b64decode(pieces[2], validate=True)
            if len(encoded) <= 4 or encoded[:4] != expected_key_hint:
                continue
            log_key.verify(encoded[4:], note_payload, ec.ECDSA(hashes.SHA256()))
            signature_verified = True
            break
        except (InvalidSignature, ValueError, TypeError):
            continue
    if not signature_verified:
        raise RuntimeError("Rekor signed checkpoint signature is invalid")


def _verify_rekor_merkle_inclusion(
    entry_uuid: str,
    body_b64: str,
    proof: dict[str, Any],
    *,
    log_der: bytes,
    log_key,
) -> dict[str, Any]:
    if not isinstance(entry_uuid, str) or len(entry_uuid) != 80:
        raise RuntimeError("Rekor v1 entry UUID must contain tree ID plus 32-byte leaf hash")
    try:
        int(entry_uuid, 16)
        body = base64.b64decode(body_b64, validate=True)
    except (ValueError, TypeError) as exc:
        raise RuntimeError("Rekor entry UUID or body encoding is invalid") from exc
    tree_id = int(entry_uuid[:16], 16)
    leaf_hash = hashlib.sha256(b"\x00" + body).digest()
    if leaf_hash.hex() != entry_uuid[16:].lower():
        raise RuntimeError("Rekor UUID leaf hash does not match the canonical entry body")

    if not isinstance(proof, dict):
        raise RuntimeError("Rekor inclusion proof is malformed")
    index = proof.get("logIndex")
    tree_size = proof.get("treeSize")
    root_hash_hex = proof.get("rootHash")
    proof_hashes = proof.get("hashes")
    if (
        isinstance(index, bool) or not isinstance(index, int) or index < 0
        or isinstance(tree_size, bool) or not isinstance(tree_size, int)
        or tree_size < 1 or index >= tree_size
        or not isinstance(root_hash_hex, str) or len(root_hash_hex) != 64
        or not isinstance(proof_hashes, list) or len(proof_hashes) > 64
    ):
        raise RuntimeError("Rekor inclusion proof fields are invalid")
    try:
        expected_root = bytes.fromhex(root_hash_hex)
        siblings = [bytes.fromhex(item) for item in proof_hashes]
    except (ValueError, TypeError) as exc:
        raise RuntimeError("Rekor inclusion proof contains a malformed hash") from exc
    if len(expected_root) != 32 or any(len(item) != 32 for item in siblings):
        raise RuntimeError("Rekor inclusion proof hashes must be SHA-256 digests")

    # RFC 6962 section 2.1.1, using the shard-local inclusionProof.logIndex
    # (not the response's global logIndex) and domain-separated node hashes.
    fn = index
    sn = tree_size - 1
    computed = leaf_hash
    for sibling in siblings:
        if (fn & 1) == 1 or fn == sn:
            computed = hashlib.sha256(b"\x01" + sibling + computed).digest()
            while (fn & 1) == 0 and fn != 0:
                fn >>= 1
                sn >>= 1
        else:
            computed = hashlib.sha256(b"\x01" + computed + sibling).digest()
        fn >>= 1
        sn >>= 1
    if sn != 0 or computed != expected_root:
        raise RuntimeError("Rekor RFC 6962 Merkle inclusion proof is invalid")

    checkpoint_note = proof.get("checkpoint")
    _verify_rekor_checkpoint(
        checkpoint_note,
        expected_tree_id=tree_id,
        expected_tree_size=tree_size,
        expected_root_hash_hex=root_hash_hex.lower(),
        log_der=log_der,
        log_key=log_key,
    )
    return {
        "tree_id": tree_id,
        "tree_local_log_index": index,
        "tree_size": tree_size,
        "root_hash": root_hash_hex.lower(),
        "leaf_hash": leaf_hash.hex(),
    }


def _verify_rekor_public_entry(
    entry_uuid: str,
    entry: dict[str, Any],
    *,
    expected_checkpoint_hash: str,
    expected_anchor_public_key_pem: str,
    expected_anchor_signature_b64: str,
    expected_global_log_index: int | None = None,
    expected_integrated_time: int | None = None,
) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise RuntimeError("Rekor response entry is malformed")
    log_der, log_key = _rekor_log_public_key()
    if entry.get("logID") != REKOR_LOG_ID_HEX:
        raise RuntimeError("Rekor entry log ID does not match the pinned Sigstore trust root")
    global_index = entry.get("logIndex")
    integrated_time = entry.get("integratedTime")
    if (
        isinstance(global_index, bool) or not isinstance(global_index, int) or global_index < 0
        or isinstance(integrated_time, bool) or not isinstance(integrated_time, int) or integrated_time < 0
    ):
        raise RuntimeError("Rekor entry global index or integrated time is malformed")
    if expected_global_log_index is not None and global_index != expected_global_log_index:
        raise RuntimeError("Rekor global log index differs from the stored receipt")
    if expected_integrated_time is not None and integrated_time != expected_integrated_time:
        raise RuntimeError("Rekor integrated time differs from the stored receipt")

    body_b64 = entry.get("body")
    if not isinstance(body_b64, str):
        raise RuntimeError("Rekor entry body is missing")
    try:
        body_bytes = base64.b64decode(body_b64, validate=True)
        body = json.loads(body_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Rekor canonical entry body is invalid") from exc
    if not isinstance(body, dict) or body.get("kind") != "hashedrekord":
        raise RuntimeError("public Rekor entry is not a hashedrekord")
    spec = body.get("spec")
    if not isinstance(spec, dict):
        raise RuntimeError("Rekor hashedrekord spec is missing")
    actual_hash = spec.get("data", {}).get("hash", {}).get("value")
    if actual_hash != expected_checkpoint_hash:
        raise RuntimeError("public Rekor entry contains a different checkpoint digest")
    signature_object = spec.get("signature")
    if not isinstance(signature_object, dict):
        raise RuntimeError("Rekor hashedrekord signature is missing")
    public_key_b64 = signature_object.get("publicKey", {}).get("content")
    signature_b64 = signature_object.get("content")
    if not isinstance(public_key_b64, str) or not isinstance(signature_b64, str):
        raise RuntimeError("Rekor hashedrekord signature material is missing")
    try:
        anchor_key_pem = base64.b64decode(public_key_b64, validate=True).decode("ascii")
    except (ValueError, UnicodeDecodeError) as exc:
        raise RuntimeError("Rekor hashedrekord public key is invalid") from exc
    if anchor_key_pem != expected_anchor_public_key_pem:
        raise RuntimeError("Rekor hashedrekord anchor public key differs from the pinned GHOSTCAP key")
    if signature_b64 != expected_anchor_signature_b64:
        raise RuntimeError("Rekor hashedrekord signature differs from the signed GHOSTCAP checkpoint")

    _verify_rekor_signed_entry_timestamp(entry, log_key)
    proof = entry.get("verification", {}).get("inclusionProof")
    merkle = _verify_rekor_merkle_inclusion(entry_uuid, body_b64, proof, log_der=log_der, log_key=log_key)
    return {
        "rekor_uuid": entry_uuid,
        "log_id": REKOR_LOG_ID_HEX,
        "global_log_index": global_index,
        "integrated_time": integrated_time,
        "signed_entry_timestamp_verified": True,
        "merkle_inclusion_verified": True,
        "signed_checkpoint_verified": True,
        **merkle,
    }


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
        if not isinstance(anchored_count, int) or isinstance(anchored_count, bool) or anchored_count != anchor_event["sequence"] - 1:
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
        public_key = load_pem_public_key(GHOSTCAP_ANCHOR_PUBLIC_KEY_PEM.encode("ascii"))
        if not isinstance(public_key, ec.EllipticCurvePublicKey):
            raise RuntimeError("pinned GHOSTCAP anchor key is not an EC public key")
        if checkpoint.get("ecdsa_anchor_key_sha256") != _sha256(GHOSTCAP_ANCHOR_PUBLIC_KEY_PEM.encode("ascii")):
            raise RuntimeError("GHOSTCAP anchor key ID does not match pinned public key")
        try:
            public_key.verify(
                base64.b64decode(receipt["signature_base64"], validate=True),
                checkpoint_bytes,
                ec.ECDSA(hashes.SHA256()),
            )
        except (InvalidSignature, ValueError, KeyError) as exc:
            raise RuntimeError("GHOSTCAP checkpoint ECDSA signature is invalid") from exc

        rekor_url = receipt.get("rekor_url")
        if not isinstance(rekor_url, str) or not rekor_url.startswith(
            "https://rekor.sigstore.dev/api/v1/log/entries/"
        ):
            raise RuntimeError("Rekor public entry URL is invalid")
        entry_uuid = receipt.get("rekor_uuid")
        if not isinstance(entry_uuid, str) or rekor_url.rsplit("/", 1)[-1] != entry_uuid:
            raise RuntimeError("Rekor public entry URL does not match the receipt UUID")
        request = Request(rekor_url, headers={"Accept": "application/json"})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                entry_envelope = json.loads(response.read(256 * 1024).decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"could not independently retrieve Rekor entry: {type(exc).__name__}") from exc
        if not isinstance(entry_envelope, dict) or set(entry_envelope) != {entry_uuid}:
            raise RuntimeError("Rekor GET response does not contain the exact requested entry")
        verified = _verify_rekor_public_entry(
            entry_uuid,
            entry_envelope[entry_uuid],
            expected_checkpoint_hash=checkpoint_hash,
            expected_anchor_public_key_pem=GHOSTCAP_ANCHOR_PUBLIC_KEY_PEM,
            expected_anchor_signature_b64=receipt["signature_base64"],
            expected_global_log_index=receipt.get("log_index"),
            expected_integrated_time=receipt.get("integrated_time"),
        )
        receipt.update(verified)
        receipt["public_rekor_verified"] = True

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
