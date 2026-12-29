# SPDX-License-Identifier: Apache-2.0
"""Separate-process gateway signer and durable audit service.

The agent runtime sends captured SDK-boundary events to this service over an
authenticated HTTP channel. The service, not the agent process, owns the
Ed25519 private key and SQLite journal. Production deployments must place TLS
or mTLS at the service boundary and manage the bearer credential out of band.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import stat
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import Request, urlopen

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from .durable_audit_v09 import (
    DurableAuditJournal,
    canonical_json,
    verify_signed_checkpoint,
)

GENESIS_HASH = "0" * 64
_EVENT_INPUT_FIELDS = {
    "sequence", "event_type", "run_id", "run_nonce", "payload", "previous_hash"
}
_RUN_ID = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")
_MAX_BODY_BYTES = 8 * 1024 * 1024
SDK_CAPTURE_EVENT_TYPES = frozenset({
    "model_request", "model_response", "tool_dispatch", "tool_result",
})
PROVIDER_API_EVENT_TYPES = frozenset({
    "provider_http_request", "provider_http_response", "provider_http_error",
})
ALL_GATEWAY_EVENT_TYPES = SDK_CAPTURE_EVENT_TYPES | PROVIDER_API_EVENT_TYPES


class GatewayAuditServiceError(RuntimeError):
    """Raised when the remote gateway audit service rejects an event."""


def _public_key_b64(signing_key: Ed25519PrivateKey) -> str:
    raw = signing_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(raw).decode("ascii")


def _event_unsigned_fields(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "sequence": event.get("sequence"),
        "event_type": event.get("event_type"),
        "run_id": event.get("run_id"),
        "run_nonce": event.get("run_nonce"),
        "payload": event.get("payload"),
        "previous_hash": event.get("previous_hash"),
    }


class GatewayAuditCollector:
    """Signs and durably stores SDK capture events in the gateway process."""

    def __init__(
        self,
        journal: DurableAuditJournal,
        signing_key: Ed25519PrivateKey,
        *,
        allowed_event_types: set[str] | frozenset[str] | None = None,
    ) -> None:
        if not isinstance(journal, DurableAuditJournal):
            raise TypeError("journal must be a DurableAuditJournal")
        if not isinstance(signing_key, Ed25519PrivateKey):
            raise TypeError("signing_key must be an Ed25519PrivateKey")
        selected_event_types = (
            SDK_CAPTURE_EVENT_TYPES
            if allowed_event_types is None
            else frozenset(allowed_event_types)
        )
        if not selected_event_types or not selected_event_types.issubset(ALL_GATEWAY_EVENT_TYPES):
            raise ValueError("collector allowed_event_types contains an unsupported event type")
        self.allowed_event_types = selected_event_types
        self.journal = journal
        self.signing_key = signing_key
        self.public_key_b64 = _public_key_b64(signing_key)
        self.key_id = journal.key_id
        self._lock = threading.RLock()

    def append_event(self, fields: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        if not isinstance(fields, dict) or set(fields) != _EVENT_INPUT_FIELDS:
            raise GatewayAuditServiceError(
                "event must contain exactly sequence, event_type, run_id, "
                "run_nonce, payload and previous_hash"
            )
        run_id = fields.get("run_id")
        nonce = fields.get("run_nonce")
        sequence = fields.get("sequence")
        event_type = fields.get("event_type")
        payload = fields.get("payload")
        previous_hash = fields.get("previous_hash")
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise GatewayAuditServiceError("run_id is invalid")
        if not isinstance(nonce, str) or len(nonce) < 32:
            raise GatewayAuditServiceError("run_nonce must contain at least 32 characters")
        if (
            not isinstance(sequence, int)
            or isinstance(sequence, bool)
            or sequence < 1
        ):
            raise GatewayAuditServiceError("sequence must be a positive integer")
        if event_type not in self.allowed_event_types:
            raise GatewayAuditServiceError("event_type is unsupported")
        if not isinstance(payload, dict):
            raise GatewayAuditServiceError("event payload must be an object")
        if not isinstance(previous_hash, str) or len(previous_hash) != 64:
            raise GatewayAuditServiceError("previous_hash must be a SHA-256 digest")
        try:
            unsigned = {
                "sequence": sequence,
                "event_type": event_type,
                "run_id": run_id,
                "run_nonce": nonce,
                "payload": payload,
                "previous_hash": previous_hash,
            }
            digest = hashlib.sha256(canonical_json(unsigned)).hexdigest()
        except (TypeError, ValueError, UnicodeError) as exc:
            raise GatewayAuditServiceError("event payload is not canonical JSON") from exc

        with self._lock:
            existing = self.journal.load_events(run_id)
            expected_sequence = len(existing) + 1
            if sequence < expected_sequence:
                prior = existing[sequence - 1]
                if _event_unsigned_fields(prior) != unsigned:
                    raise GatewayAuditServiceError(
                        "retry conflicts with the already committed event at this sequence"
                    )
                checkpoint = self.journal.latest_checkpoint(run_id)
                return prior, checkpoint
            if sequence != expected_sequence:
                raise GatewayAuditServiceError(
                    f"event sequence gap; expected {expected_sequence}"
                )
            expected_previous = (
                existing[-1]["event_hash"] if existing else GENESIS_HASH
            )
            if previous_hash != expected_previous:
                raise GatewayAuditServiceError(
                    "event previous_hash does not match the durable gateway head"
                )
            if existing and existing[0]["run_nonce"] != nonce:
                raise GatewayAuditServiceError(
                    "run_nonce changed within the gateway audit run"
                )

            event_hash = digest
            event = {
                **unsigned,
                "event_hash": event_hash,
                "signature_ed25519": base64.b64encode(
                    self.signing_key.sign(bytes.fromhex(event_hash))
                ).decode("ascii"),
                "key_id": self.key_id,
            }
            checkpoint = self.journal.append_event(event)
            return event, checkpoint

    def read_run(self, run_id: str) -> dict[str, Any]:
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise GatewayAuditServiceError("run_id is invalid")
        with self._lock:
            events = self.journal.load_events(run_id)
            checkpoint = self.journal.latest_checkpoint(run_id)
        return {
            "run_id": run_id,
            "gateway_public_key_b64": self.public_key_b64,
            "events": events,
            "recovery_checkpoint": checkpoint,
        }


class _GatewayRequestHandler(BaseHTTPRequestHandler):
    server: "_GatewayHTTPServer"

    def log_message(self, format: str, *args: Any) -> None:
        # Request bodies and authorization material must never enter access logs.
        return

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def _authorized(self) -> bool:
        supplied = self.headers.get("Authorization", "")
        expected = "Bearer " + self.server.bearer_token
        return hmac.compare_digest(supplied, expected)

    def _path_parts(self) -> list[str]:
        return [unquote(part) for part in urlsplit(self.path).path.split("/") if part]

    def do_GET(self) -> None:
        parts = self._path_parts()
        if parts == ["healthz"]:
            self._send(200, {"status": "ok"})
            return
        if not self._authorized():
            self._send(401, {"error": "unauthorized"})
            return
        if len(parts) == 3 and parts[:2] == ["v1", "runs"]:
            try:
                self._send(200, self.server.collector.read_run(parts[2]))
            except GatewayAuditServiceError as exc:
                self._send(400, {"error": str(exc)})
            except Exception:
                self._send(500, {"error": "gateway audit read failed"})
            return
        self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        parts = self._path_parts()
        if not self._authorized():
            self._send(401, {"error": "unauthorized"})
            return
        if len(parts) != 4 or parts[:2] != ["v1", "runs"] or parts[3] != "events":
            self._send(404, {"error": "not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except (TypeError, ValueError):
            self._send(400, {"error": "content_length_required"})
            return
        if length < 1 or length > _MAX_BODY_BYTES:
            self._send(413, {"error": "request_body_too_large_or_empty"})
            return
        try:
            raw = self.rfile.read(length)
            fields = json.loads(raw)
            if not isinstance(fields, dict):
                raise ValueError("body must be an object")
            if fields.get("run_id") != parts[2]:
                raise ValueError("path run_id does not match body run_id")
            event, checkpoint = self.server.collector.append_event(fields)
            self._send(200, {"event": event, "checkpoint": checkpoint})
        except (ValueError, json.JSONDecodeError, GatewayAuditServiceError) as exc:
            self._send(400, {"error": str(exc)})
        except Exception:
            self._send(500, {"error": "gateway audit append failed"})


class _GatewayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        collector: GatewayAuditCollector,
        bearer_token: str,
    ) -> None:
        super().__init__(address, _GatewayRequestHandler)
        self.collector = collector
        self.bearer_token = bearer_token


class GatewayAuditClient:
    """Authenticated client. It holds only a pinned public key, never the signer."""

    def __init__(
        self,
        *,
        base_url: str,
        bearer_token: str,
        trusted_public_key_b64: str,
        timeout_seconds: float = 15.0,
        ca_bundle_file: str | os.PathLike[str] | None = None,
        client_certificate_file: str | os.PathLike[str] | None = None,
        client_private_key_file: str | os.PathLike[str] | None = None,
        allow_insecure_localhost_for_testing: bool = False,
    ) -> None:
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        is_loopback = parsed.hostname in {"127.0.0.1", "::1", "localhost"}
        if parsed.scheme != "https" and not (
            is_loopback and allow_insecure_localhost_for_testing
        ):
            raise ValueError("gateway audit transport must use HTTPS outside local tests")
        if not isinstance(bearer_token, str) or len(bearer_token) < 32:
            raise ValueError("bearer_token must contain at least 32 characters")
        try:
            raw_key = base64.b64decode(trusted_public_key_b64, validate=True)
            if len(raw_key) != 32:
                raise ValueError("Ed25519 public key must contain 32 raw bytes")
            self._public_key = Ed25519PublicKey.from_public_bytes(raw_key)
        except (TypeError, ValueError, binascii.Error) as exc:
            raise ValueError("trusted gateway Ed25519 public key is invalid") from exc
        self.trusted_public_key_b64 = trusted_public_key_b64
        self.key_id = hashlib.sha256(raw_key).hexdigest()
        self.base_url = base_url.rstrip("/")
        self.bearer_token = bearer_token
        self.timeout_seconds = timeout_seconds
        if (client_certificate_file is None) != (client_private_key_file is None):
            raise ValueError(
                "client_certificate_file and client_private_key_file must be supplied together"
            )
        self._ssl_context = ssl.create_default_context(cafile=ca_bundle_file)
        if client_certificate_file is not None and client_private_key_file is not None:
            certificate_path = Path(client_certificate_file)
            private_key_path = Path(client_private_key_file)
            if not certificate_path.is_file() or certificate_path.is_symlink():
                raise ValueError("client certificate must be a regular, non-symlink file")
            if not private_key_path.is_file() or private_key_path.is_symlink():
                raise ValueError("client private key must be a regular, non-symlink file")
            if (
                os.name != "nt"
                and stat.S_IMODE(private_key_path.stat().st_mode) & 0o077
            ):
                raise PermissionError("client private key file must be owner-only (0600)")
            self._ssl_context.load_cert_chain(
                certfile=str(certificate_path),
                keyfile=str(private_key_path),
            )

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None if body is None else json.dumps(
            body,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        request = Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + self.bearer_token,
                "Accept": "application/json",
                **({"Content-Type": "application/json"} if data is not None else {}),
            },
        )
        try:
            if self.base_url.startswith("https://"):
                response_context = self._ssl_context
            else:
                response_context = None
            with urlopen(
                request,
                timeout=self.timeout_seconds,
                context=response_context,
            ) as response:
                payload = json.loads(response.read())
        except HTTPError as exc:
            if exc.code in {400, 401, 403, 404, 409, 413}:
                detail = exc.read(4096).decode("utf-8", errors="replace")
                raise GatewayAuditServiceError(
                    f"gateway audit service returned HTTP {exc.code}: {detail}"
                ) from exc
            raise GatewayAuditServiceError(
                f"gateway audit service returned HTTP {exc.code}"
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise GatewayAuditServiceError("gateway audit service is unavailable") from exc
        if not isinstance(payload, dict):
            raise GatewayAuditServiceError("gateway audit service returned invalid JSON")
        return payload

    def _verify_event(self, event: dict[str, Any]) -> None:
        unsigned = _event_unsigned_fields(event)
        try:
            digest = hashlib.sha256(canonical_json(unsigned)).hexdigest()
            if event.get("event_hash") != digest:
                raise GatewayAuditServiceError("gateway event hash is invalid")
            if event.get("key_id") != self.key_id:
                raise GatewayAuditServiceError("gateway event key identifier is not pinned")
            signature = base64.b64decode(event.get("signature_ed25519"), validate=True)
            self._public_key.verify(signature, bytes.fromhex(digest))
        except (TypeError, ValueError, binascii.Error, InvalidSignature) as exc:
            raise GatewayAuditServiceError("gateway event signature verification failed") from exc

    def append_event(self, fields: dict[str, Any]) -> dict[str, Any]:
        run_id = fields.get("run_id") if isinstance(fields, dict) else None
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise ValueError("event run_id is invalid")
        payload = self._request(
            "POST",
            f"/v1/runs/{quote(run_id, safe='')}/events",
            fields,
        )
        event = payload.get("event")
        checkpoint = payload.get("checkpoint")
        if not isinstance(event, dict) or not isinstance(checkpoint, dict):
            raise GatewayAuditServiceError("gateway append response is incomplete")
        self._verify_event(event)
        checkpoint_result = verify_signed_checkpoint(
            checkpoint,
            trusted_public_key_b64=self.trusted_public_key_b64,
            expected_run_id=run_id,
            expected_run_nonce=event.get("run_nonce", ""),
            expected_head_hash=event.get("event_hash", ""),
            expected_sequence=event.get("sequence", 0),
        )
        if not checkpoint_result["valid"]:
            raise GatewayAuditServiceError(
                "gateway append checkpoint verification failed: "
                + "; ".join(checkpoint_result["errors"])
            )
        return event

    def _read_run(self, run_id: str) -> dict[str, Any]:
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise ValueError("run_id is invalid")
        payload = self._request("GET", f"/v1/runs/{quote(run_id, safe='')}")
        if payload.get("run_id") != run_id:
            raise GatewayAuditServiceError("gateway returned another run")
        if payload.get("gateway_public_key_b64") != self.trusted_public_key_b64:
            raise GatewayAuditServiceError("gateway returned an unexpected signing key")
        events = payload.get("events")
        checkpoint = payload.get("recovery_checkpoint")
        if not isinstance(events, list) or not isinstance(checkpoint, dict):
            raise GatewayAuditServiceError("gateway run evidence is incomplete")
        previous_hash = GENESIS_HASH
        nonce = None
        for sequence, event in enumerate(events, start=1):
            if not isinstance(event, dict):
                raise GatewayAuditServiceError("gateway event is not an object")
            if event.get("sequence") != sequence or event.get("previous_hash") != previous_hash:
                raise GatewayAuditServiceError("gateway event sequence or hash chain is broken")
            if nonce is None:
                nonce = event.get("run_nonce")
            elif event.get("run_nonce") != nonce:
                raise GatewayAuditServiceError("gateway run nonce changed")
            if event.get("run_id") != run_id:
                raise GatewayAuditServiceError("gateway event belongs to another run")
            self._verify_event(event)
            previous_hash = event["event_hash"]
        if not events:
            raise GatewayAuditServiceError("gateway returned an empty audit run")
        checkpoint_result = verify_signed_checkpoint(
            checkpoint,
            trusted_public_key_b64=self.trusted_public_key_b64,
            expected_run_id=run_id,
            expected_run_nonce=nonce or "",
            expected_head_hash=previous_hash,
            expected_sequence=len(events),
        )
        if not checkpoint_result["valid"]:
            raise GatewayAuditServiceError(
                "gateway checkpoint verification failed: "
                + "; ".join(checkpoint_result["errors"])
            )
        return payload

    def load_events(self, run_id: str) -> list[dict[str, Any]]:
        return self._read_run(run_id)["events"]

    def latest_checkpoint(self, run_id: str) -> dict[str, Any]:
        checkpoint = self._read_run(run_id)["recovery_checkpoint"]
        if not isinstance(checkpoint, dict):
            raise GatewayAuditServiceError("gateway checkpoint is missing")
        return checkpoint


def _load_gateway_private_key(path: Path) -> Ed25519PrivateKey:
    if not path.is_file() or path.is_symlink():
        raise ValueError("gateway signing key must be a regular, non-symlink file")
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError("gateway signing key file must be owner-only (0600)")
    key = serialization.load_pem_private_key(
        path.read_bytes(),
        password=None,
    )
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("gateway signing key must be Ed25519")
    return key


def _load_bearer_token(path: Path) -> str:
    if not path.is_file() or path.is_symlink():
        raise ValueError("gateway bearer token must be a regular, non-symlink file")
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError("gateway bearer token file must be owner-only (0600)")
    token = path.read_text(encoding="utf-8").strip()
    if len(token) < 32:
        raise ValueError("gateway bearer token must contain at least 32 characters")
    return token


def main() -> int:
    parser = argparse.ArgumentParser(description="GHOSTCAP separate-process gateway audit signer")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--journal-path", type=Path, required=True)
    parser.add_argument("--signing-key-file", type=Path, required=True)
    parser.add_argument("--bearer-token-file", type=Path, required=True)
    args = parser.parse_args()
    signing_key = _load_gateway_private_key(args.signing_key_file)
    bearer_token = _load_bearer_token(args.bearer_token_file)
    journal = DurableAuditJournal(args.journal_path, signing_key)
    collector = GatewayAuditCollector(journal, signing_key)
    server = _GatewayHTTPServer((args.host, args.port), collector, bearer_token)
    print(
        json.dumps({
            "status": "ready",
            "host": args.host,
            "port": args.port,
            "gateway_key_id": collector.key_id,
        }),
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "GatewayAuditServiceError",
    "GatewayAuditCollector",
    "GatewayAuditClient",
    "main",
]
