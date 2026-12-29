#!/usr/bin/env python3
"""Deterministic fake OpenAI-compatible upstream for provider-proxy CI."""
from __future__ import annotations

import argparse
import base64
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class FakeProviderHandler(BaseHTTPRequestHandler):
    server: "FakeProviderHTTPServer"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        return

    def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._send(200, b'{"status":"ok"}')
        else:
            self._send(404, b'{"error":"not_found"}')

    def do_POST(self) -> None:
        if self.path not in {"/v1/responses", "/v1/chat/completions"}:
            self._send(404, b'{"error":"not_found"}')
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except (TypeError, ValueError):
            self._send(411, b'{"error":"content_length_required"}')
            return
        body = self.rfile.read(length)
        authorization = self.headers.get("Authorization", "")
        record = {
            "method": "POST",
            "path": self.path,
            "authorization_valid": hmac.compare_digest(
                authorization, "Bearer " + self.server.expected_api_key
            ),
            "body_b64": base64.b64encode(body).decode("ascii"),
            "body_bytes": len(body),
        }
        encoded = json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
        with self.server.record_lock:
            with self.server.record_file.open("a", encoding="utf-8") as stream:
                stream.write(encoded)
                stream.flush()
        if not record["authorization_valid"]:
            self._send(401, b'{"error":"invalid_upstream_credential"}')
            return
        response = (
            b'{"id":"resp-ghostcap-ci-0001","object":"response",'
            b'"output_text":"captured-from-fake-provider"}'
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.send_header("x-request-id", "req-ghostcap-ci-0001")
        self.send_header("openai-processing-ms", "5")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(response)
        self.close_connection = True


class FakeProviderHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, expected_api_key: str, record_file: Path):
        super().__init__(address, FakeProviderHandler)
        self.expected_api_key = expected_api_key
        self.record_file = record_file
        self.record_lock = threading.Lock()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--expected-api-key", required=True)
    parser.add_argument("--record-file", type=Path, required=True)
    args = parser.parse_args()
    args.record_file.parent.mkdir(parents=True, exist_ok=True)
    server = FakeProviderHTTPServer(
        (args.host, args.port),
        args.expected_api_key,
        args.record_file,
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
