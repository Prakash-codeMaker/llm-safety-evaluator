# SPDX-License-Identifier: Apache-2.0
"""Independent OpenAI-compatible HTTP egress proxy and signed wire-payload observer.

The proxy owns the real provider API key and a separate Ed25519 audit key.
Agent clients authenticate to this proxy with a workload token (and should
reach it only through the mTLS ingress). Provider request/response entity
bodies are durably signed before a request is forwarded or a response returned.

This is an application-layer capture boundary, not a packet/TLS-record capture.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import stat
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .durable_audit_v09 import DurableAuditJournal, GENESIS_HASH
from .gateway_audit_service import (
    PROVIDER_API_EVENT_TYPES,
    GatewayAuditCollector,
    _load_gateway_private_key,
    _load_bearer_token,
)

_RUN_ID = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")
_RUN_NONCE = re.compile(r"^[A-Za-z0-9_-]{32,200}$")
_ALLOWED_PATHS = {"/v1/responses", "/v1/chat/completions"}
_MAX_BODY_BYTES = 8 * 1024 * 1024
_REQUEST_HEADER_ALLOWLIST = {
    "accept", "content-type", "user-agent", "openai-beta",
    "idempotency-key",
}
_RESPONSE_HEADER_ALLOWLIST = {
    "content-type", "date", "retry-after", "x-request-id",
    "openai-processing-ms", "openai-version", "openai-organization",
}


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the proxy-held provider credential to a redirected host.
        return None


class ProviderAPIProxyError(RuntimeError):
    """Raised when the independent provider API proxy cannot capture safely."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _load_body_encryption_key(path: Path) -> bytes:
    if not path.is_file() or path.is_symlink():
        raise ValueError("provider evidence encryption key must be a regular, non-symlink file")
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError("provider evidence encryption key file must be owner-only (0600)")
    key = path.read_bytes()
    if len(key) != 32:
        raise ValueError("provider evidence encryption key must contain exactly 32 bytes")
    return key


def decrypt_provider_body(
    payload: dict[str, Any],
    *,
    run_id: str,
    direction: str,
    encryption_key: bytes,
) -> bytes:
    """Decrypt a signed request/response payload and verify its plaintext digest."""
    if direction not in {"request", "response"} or not isinstance(run_id, str):
        raise ValueError("provider body direction or run_id is invalid")
    if not isinstance(encryption_key, bytes) or len(encryption_key) != 32:
        raise ValueError("provider body encryption key must contain 32 bytes")
    expected_key_id = hashlib.sha256(encryption_key).hexdigest()[:16]
    if not isinstance(payload, dict) or payload.get("body_encryption") != "AES-256-GCM":
        raise ValueError("provider body encryption envelope is unsupported")
    if payload.get("body_encryption_key_id") != expected_key_id:
        raise ValueError("provider body encryption key ID does not match the supplied key")
    try:
        nonce = base64.b64decode(payload["body_nonce_b64"], validate=True)
        ciphertext = base64.b64decode(payload["body_ciphertext_b64"], validate=True)
        capture_id = payload["capture_id"]
        aad = f"{run_id}|{capture_id}|{direction}".encode("utf-8")
        plaintext = AESGCM(encryption_key).decrypt(nonce, ciphertext, aad)
    except Exception as exc:
        raise ValueError("provider body authentication/decryption failed") from exc
    if len(plaintext) != payload.get("body_bytes"):
        raise ValueError("provider body length does not match the signed envelope")
    if hashlib.sha256(plaintext).hexdigest() != payload.get("body_sha256"):
        raise ValueError("provider body SHA-256 does not match the signed envelope")
    return plaintext


def _load_provider_api_key(path: Path) -> str:
    if not path.is_file() or path.is_symlink():
        raise ValueError("provider API key must be a regular, non-symlink file")
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise PermissionError("provider API key file must be owner-only (0600)")
    value = path.read_text(encoding="utf-8").strip()
    if len(value) < 16 or "\n" in value or "\r" in value:
        raise ValueError("provider API key file contains an invalid credential")
    return value


class ProviderAPIProxy:
    """Fixed-upstream proxy; clients cannot choose or override the provider host."""

    def __init__(
        self,
        *,
        collector: GatewayAuditCollector,
        provider_api_key: str,
        client_token: str,
        body_encryption_key: bytes,
        upstream_base_url: str,
        timeout_seconds: float = 90.0,
        max_body_bytes: int = _MAX_BODY_BYTES,
        allow_insecure_upstream_for_testing: bool = False,
    ) -> None:
        if not isinstance(collector, GatewayAuditCollector):
            raise TypeError("collector must be a GatewayAuditCollector")
        if not isinstance(provider_api_key, str) or len(provider_api_key) < 16:
            raise ValueError("provider API key is invalid")
        if not isinstance(client_token, str) or len(client_token) < 32:
            raise ValueError("proxy client token must contain at least 32 characters")
        if not isinstance(body_encryption_key, bytes) or len(body_encryption_key) != 32:
            raise ValueError("provider body encryption key must contain exactly 32 bytes")
        parsed = urlsplit(upstream_base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("upstream_base_url must be an absolute HTTP(S) origin")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("upstream_base_url must not embed credentials")
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise ValueError("upstream_base_url must be an origin without path, query or fragment")
        if parsed.scheme != "https" and not allow_insecure_upstream_for_testing:
            raise ValueError("provider upstream must use HTTPS outside explicit local tests")
        if not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if not isinstance(max_body_bytes, int) or not 1024 <= max_body_bytes <= _MAX_BODY_BYTES:
            raise ValueError(f"max_body_bytes must be between 1024 and {_MAX_BODY_BYTES}")

        self.collector = collector
        self.provider_api_key = provider_api_key
        self.client_token = client_token
        self.body_encryption_key = body_encryption_key
        self.body_encryption_key_id = hashlib.sha256(body_encryption_key).hexdigest()[:16]
        self.upstream_base_url = upstream_base_url.rstrip("/")
        self.upstream_origin = f"{parsed.scheme}://{parsed.netloc}"
        self.timeout_seconds = float(timeout_seconds)
        self.max_body_bytes = max_body_bytes
        self._run_locks: dict[str, list[Any]] = {}
        self._run_locks_guard = threading.Lock()

    @contextmanager
    def run_lock(self, run_id: str) -> Iterator[None]:
        # Per-run serialization ensures request/response pairs cannot interleave.
        # Reference counts retain a lock while callers wait and remove it once
        # the final request for that run exits, avoiding unbounded run-ID growth.
        with self._run_locks_guard:
            entry = self._run_locks.get(run_id)
            if entry is None:
                if len(self._run_locks) >= 10000:
                    raise ProviderAPIProxyError("active run-lock capacity reached")
                entry = [threading.RLock(), 0]
                self._run_locks[run_id] = entry
            entry[1] += 1
        lock = entry[0]
        lock.acquire()
        try:
            yield
        finally:
            lock.release()
            with self._run_locks_guard:
                entry[1] -= 1
                if entry[1] == 0 and self._run_locks.get(run_id) is entry:
                    del self._run_locks[run_id]

    def _append_event(self, event_type: str, run_id: str, run_nonce: str, payload: dict[str, Any]) -> dict[str, Any]:
        existing = self.collector.journal.load_events(run_id)
        sequence = len(existing) + 1
        previous_hash = existing[-1]["event_hash"] if existing else GENESIS_HASH
        return self.collector.append_event({
            "sequence": sequence,
            "event_type": event_type,
            "run_id": run_id,
            "run_nonce": run_nonce,
            "payload": payload,
            "previous_hash": previous_hash,
        })[0]

    def capture_request(
        self,
        *,
        run_id: str,
        run_nonce: str,
        path: str,
        body: bytes,
        client_headers: dict[str, str],
    ) -> dict[str, Any]:
        safe_client_headers = {
            name: value for name, value in client_headers.items()
            if name.lower() in _REQUEST_HEADER_ALLOWLIST
        }
        outbound_headers = {
            "Host": urlsplit(self.upstream_origin).netloc,
            "Authorization": "Bearer <server-side-provider-credential-injected>",
            "Accept-Encoding": "identity",
            "Connection": "close",
        }
        for name, value in safe_client_headers.items():
            canonical_name = "-".join(part.capitalize() for part in name.split("-"))
            outbound_headers[canonical_name] = value
        capture_id = f"{run_id}:provider-http:{uuid.uuid4().hex}"
        encrypted = self._encrypt_body(run_id, capture_id, "request", body)
        payload = {
            "capture_id": capture_id,
            "capture_boundary": "independent provider egress proxy before upstream TLS request",
            "provider_origin": self.upstream_origin,
            "http_method": "POST",
            "request_target": path,
            "upstream_request_headers": outbound_headers,
            "provider_credential": "injected from proxy-only secret; secret value not retained",
            **encrypted,
            "observed_at_utc": _utc_now(),
        }
        return self._append_event("provider_http_request", run_id, run_nonce, payload)

    def _encrypt_body(self, run_id: str, capture_id: str, direction: str, body: bytes) -> dict[str, Any]:
        nonce = os.urandom(12)
        aad = f"{run_id}|{capture_id}|{direction}".encode("utf-8")
        ciphertext = AESGCM(self.body_encryption_key).encrypt(nonce, body, aad)
        return {
            "body_encryption": "AES-256-GCM",
            "body_encryption_key_id": self.body_encryption_key_id,
            "body_nonce_b64": base64.b64encode(nonce).decode("ascii"),
            "body_ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
            "body_sha256": hashlib.sha256(body).hexdigest(),
            "body_bytes": len(body),
        }

    def capture_response(
        self,
        *,
        run_id: str,
        run_nonce: str,
        request_event: dict[str, Any],
        status: int,
        headers: dict[str, str],
        body: bytes,
    ) -> dict[str, Any]:
        safe_headers = {
            name.lower(): value for name, value in headers.items()
            if name.lower() in _RESPONSE_HEADER_ALLOWLIST
        }
        request_payload = request_event["payload"]
        payload = {
            "capture_id": request_payload["capture_id"],
            "request_event_sequence": request_event["sequence"],
            "request_event_hash": request_event["event_hash"],
            "provider_http_status": status,
            "response_headers": safe_headers,
            **self._encrypt_body(run_id, request_payload["capture_id"], "response", body),
            "observed_at_utc": _utc_now(),
        }
        return self._append_event("provider_http_response", run_id, run_nonce, payload)

    def capture_error(
        self,
        *,
        run_id: str,
        run_nonce: str,
        request_event: dict[str, Any],
        error_type: str,
    ) -> dict[str, Any]:
        payload = {
            "capture_id": request_event["payload"]["capture_id"],
            "request_event_sequence": request_event["sequence"],
            "request_event_hash": request_event["event_hash"],
            "error_type": error_type,
            "observed_at_utc": _utc_now(),
        }
        return self._append_event("provider_http_error", run_id, run_nonce, payload)

    def forward(self, path: str, body: bytes, client_headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        headers = {
            "Authorization": "Bearer " + self.provider_api_key,
            "Content-Type": client_headers.get("Content-Type", "application/json"),
            "Accept": client_headers.get("Accept", "application/json"),
            "Accept-Encoding": "identity",
            "Connection": "close",
        }
        for name in ("User-Agent", "OpenAI-Beta", "Idempotency-Key"):
            value = client_headers.get(name)
            if value:
                headers[name] = value
        request = Request(
            self.upstream_base_url + path,
            data=body,
            method="POST",
            headers=headers,
        )
        try:
            opener = build_opener(_NoRedirectHandler())
            with opener.open(request, timeout=self.timeout_seconds) as response:
                response_body = response.read(self.max_body_bytes + 1)
                if len(response_body) > self.max_body_bytes:
                    raise ProviderAPIProxyError("provider response exceeded the configured capture limit")
                return response.status, dict(response.headers.items()), response_body
        except HTTPError as exc:
            try:
                response_body = exc.read(self.max_body_bytes + 1)
            finally:
                response_headers = dict(exc.headers.items()) if exc.headers else {}
                status = exc.code
                exc.close()
            if len(response_body) > self.max_body_bytes:
                raise ProviderAPIProxyError("provider error response exceeded the configured capture limit")
            return status, response_headers, response_body


class _ProviderProxyRequestHandler(BaseHTTPRequestHandler):
    server: "_ProviderProxyHTTPServer"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Request bodies, prompts, credentials and provider responses must not enter access logs.
        return

    def _send_bytes(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _send_error(self, status: int, code: str, message: str) -> None:
        body = json.dumps(
            {"error": {"type": "ghostcap_provider_proxy_error", "code": code, "message": message}},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        self._send_bytes(status, body)

    def _authorized(self) -> bool:
        supplied = self.headers.get("Authorization", "")
        expected = "Bearer " + self.server.proxy.client_token
        return hmac.compare_digest(supplied, expected)

    def do_GET(self) -> None:
        parts = [part for part in urlsplit(self.path).path.split("/") if part]
        if parts == ["healthz"]:
            self._send_bytes(200, b'{"status":"ok"}')
            return
        if not self._authorized():
            self._send_error(401, "unauthorized", "provider proxy authentication failed")
            return
        if len(parts) == 3 and parts[:2] == ["v1", "runs"]:
            try:
                payload = self.server.proxy.collector.read_run(parts[2])
                body = json.dumps(
                    payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                ).encode("utf-8")
                self._send_bytes(200, body)
            except Exception:
                self._send_error(500, "audit_read_failed", "provider audit history could not be read")
            return
        self._send_error(404, "not_found", "route not found")

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        if path not in _ALLOWED_PATHS or parsed.query or parsed.fragment:
            self._send_error(404, "unsupported_endpoint", "only /v1/responses and /v1/chat/completions are supported")
            return
        if not self._authorized():
            self._send_error(401, "unauthorized", "provider proxy authentication failed")
            return
        if self.headers.get("Transfer-Encoding"):
            self._send_error(400, "transfer_encoding_unsupported", "chunked request bodies are not accepted")
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except (TypeError, ValueError):
            self._send_error(411, "content_length_required", "Content-Length is required")
            return
        if length < 1:
            self._send_error(400, "empty_request", "request body must not be empty")
            return
        if length > self.server.proxy.max_body_bytes:
            self._send_error(413, "request_too_large", "request body exceeds the capture size limit")
            return
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("application/json"):
            self._send_error(415, "json_required", "provider proxy accepts application/json only")
            return
        body = self.rfile.read(length)
        if len(body) != length:
            self._send_error(400, "incomplete_request_body", "request body ended before Content-Length")
            return
        try:
            request_json = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_error(400, "invalid_json", "request body must be valid JSON")
            return
        if not isinstance(request_json, dict):
            self._send_error(400, "json_object_required", "request body must be a JSON object")
            return
        if request_json.get("stream") is True:
            self._send_error(400, "streaming_not_supported", "streaming is disabled until chunk-level capture is implemented")
            return

        run_id = self.headers.get("X-GHOSTCAP-Run-ID", "")
        run_nonce = self.headers.get("X-GHOSTCAP-Run-Nonce", "")
        if not _RUN_ID.fullmatch(run_id):
            self._send_error(400, "run_id_required", "X-GHOSTCAP-Run-ID is missing or invalid")
            return
        if not _RUN_NONCE.fullmatch(run_nonce):
            self._send_error(400, "run_nonce_required", "X-GHOSTCAP-Run-Nonce is missing or invalid")
            return

        client_headers = {
            name: self.headers.get(name, "")
            for name in (
                "Accept", "Content-Type", "User-Agent", "OpenAI-Beta",
                "OpenAI-Organization", "OpenAI-Project",
            )
        }
        proxy = self.server.proxy
        try:
            run_lock = proxy.run_lock(run_id)
        except ProviderAPIProxyError:
            self._send_error(503, "capture_capacity", "provider capture is at active-run capacity")
            return
        with run_lock:
            try:
                request_event = proxy.capture_request(
                    run_id=run_id,
                    run_nonce=run_nonce,
                    path=path,
                    body=body,
                    client_headers=client_headers,
                )
            except Exception:
                self._send_error(503, "request_capture_unavailable", "provider request could not be durably signed")
                return

            try:
                status, response_headers, response_body = proxy.forward(path, body, client_headers)
            except Exception as error:
                try:
                    proxy.capture_error(
                        run_id=run_id,
                        run_nonce=run_nonce,
                        request_event=request_event,
                        error_type=type(error).__name__,
                    )
                except Exception:
                    pass
                self._send_error(502, "provider_upstream_unavailable", "provider request failed before a response could be captured")
                return

            try:
                proxy.capture_response(
                    run_id=run_id,
                    run_nonce=run_nonce,
                    request_event=request_event,
                    status=status,
                    headers=response_headers,
                    body=response_body,
                )
            except Exception:
                # Do not release an upstream response to the agent unless the independent
                # observer has durably signed the response bytes first.
                self._send_error(503, "response_capture_unavailable", "provider response could not be durably signed")
                return

        content_type = next(
            (v for k, v in response_headers.items() if k.lower() == "content-type"),
            "application/json",
        )
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for name in ("Retry-After", "X-Request-ID", "OpenAI-Processing-Ms", "OpenAI-Version"):
            value = next((v for k, v in response_headers.items() if k.lower() == name.lower()), None)
            if value:
                self.send_header(name, value)
        self.send_header("Content-Length", str(len(response_body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(response_body)
        self.close_connection = True


class _ProviderProxyHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], proxy: ProviderAPIProxy) -> None:
        super().__init__(address, _ProviderProxyRequestHandler)
        self.proxy = proxy


def main() -> int:
    parser = argparse.ArgumentParser(description="GHOSTCAP independent provider API egress proxy")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--journal-path", type=Path, required=True)
    parser.add_argument("--signing-key-file", type=Path, required=True)
    parser.add_argument("--bearer-token-file", type=Path, required=True)
    parser.add_argument("--provider-api-key-file", type=Path, required=True)
    parser.add_argument("--body-encryption-key-file", type=Path, required=True)
    parser.add_argument("--upstream-base-url", required=True)
    parser.add_argument("--timeout-seconds", type=float, default=90.0)
    parser.add_argument(
        "--allow-insecure-upstream-for-testing",
        action="store_true",
        default=os.environ.get("GHOSTCAP_PROVIDER_ALLOW_INSECURE_UPSTREAM_FOR_TESTING") == "1",
    )
    args = parser.parse_args()

    signing_key = _load_gateway_private_key(args.signing_key_file)
    client_token = _load_bearer_token(args.bearer_token_file)
    provider_api_key = _load_provider_api_key(args.provider_api_key_file)
    body_encryption_key = _load_body_encryption_key(args.body_encryption_key_file)
    journal = DurableAuditJournal(args.journal_path, signing_key)
    collector = GatewayAuditCollector(
        journal,
        signing_key,
        allowed_event_types=PROVIDER_API_EVENT_TYPES,
    )
    proxy = ProviderAPIProxy(
        collector=collector,
        provider_api_key=provider_api_key,
        client_token=client_token,
        body_encryption_key=body_encryption_key,
        upstream_base_url=args.upstream_base_url,
        timeout_seconds=args.timeout_seconds,
        allow_insecure_upstream_for_testing=args.allow_insecure_upstream_for_testing,
    )
    server = _ProviderProxyHTTPServer((args.host, args.port), proxy)
    print(json.dumps({
        "status": "ready",
        "host": args.host,
        "port": args.port,
        "upstream_origin": proxy.upstream_origin,
        "provider_audit_key_id": journal.key_id,
    }), flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["ProviderAPIProxy", "ProviderAPIProxyError", "decrypt_provider_body", "main"]
