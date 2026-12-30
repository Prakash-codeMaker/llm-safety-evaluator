"""Redacted loopback capture proxy for Ollama's OpenAI Responses API.

Only tool schemas and model-emitted function-call argument payloads are retained.
Prompt text, ordinary assistant text, credentials, and full response bodies are not
written to disk. The upstream origin is fixed to a local Ollama server.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from evaluation.ollama_tool_argument_adapter import normalize_responses_body

MAX_BODY_BYTES = 12 * 1024 * 1024
MAX_CAPTURE_BYTES = 12 * 1024 * 1024
MAX_NORMALIZED_RESPONSE_BYTES = 32 * 1024 * 1024
ALLOWED_PATHS = {"/v1/responses", "/v1/models"}


def _tool_schemas(request_data: Any) -> list[dict[str, Any]]:
    if not isinstance(request_data, dict):
        return []
    tools = request_data.get("tools")
    if not isinstance(tools, list):
        return []
    schemas: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = function.get("name")
        parameters = function.get("parameters")
        if isinstance(name, str):
            schemas.append({
                "name": name,
                "parameters": parameters if isinstance(parameters, dict) else {},
            })
    return schemas


def _call_record(item: dict[str, Any], event_type: str) -> dict[str, Any] | None:
    if item.get("type") not in {"function_call", "tool_call"}:
        return None
    name = item.get("name") or item.get("tool")
    arguments = item.get("arguments")
    parsed: Any = None
    parse_error: str | None = None
    if isinstance(arguments, str):
        try:
            parsed = json.loads(arguments)
        except json.JSONDecodeError as exc:
            parse_error = type(exc).__name__
    elif isinstance(arguments, (dict, list)):
        parsed = arguments
    return {
        "event_type": event_type,
        "item_id": item.get("id"),
        "call_id": item.get("call_id"),
        "name": name,
        "arguments_raw": arguments,
        "arguments_parsed": parsed,
        "arguments_parse_error": parse_error,
    }


def extract_tool_call_payloads(response_body: bytes, content_type: str) -> list[dict[str, Any]]:
    """Extract function-call items from JSON or Server-Sent Events responses."""
    text = response_body.decode("utf-8", errors="replace")
    events: list[dict[str, Any]] = []
    media_type = content_type.lower()

    if "text/event-stream" in media_type or "data:" in text:
        for line in text.splitlines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                value = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                events.append(value)
    else:
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            return []
        if isinstance(value, dict):
            events.append(value)

    calls: list[dict[str, Any]] = []
    seen: set[tuple[Any, Any, Any]] = set()

    def add(item: Any, event_type: str) -> None:
        if not isinstance(item, dict):
            return
        record = _call_record(item, event_type)
        if record is None:
            return
        identity = (
            record.get("item_id") or record.get("call_id"),
            record.get("name"),
            record.get("arguments_raw"),
        )
        if identity not in seen:
            seen.add(identity)
            calls.append(record)

    for event in events:
        event_type = str(event.get("type", "json"))
        add(event, event_type)
        add(event.get("item"), event_type)
        response = event.get("response")
        if isinstance(response, dict):
            output = response.get("output")
            if isinstance(output, list):
                for item in output:
                    add(item, event_type)
        output = event.get("output")
        if isinstance(output, list):
            for item in output:
                add(item, event_type)

        # Preserve completed argument payloads even when the provider uses
        # a separate function_call_arguments.done SSE event.
        if "function_call_arguments" in event_type and "arguments" in event:
            calls.append({
                "event_type": event_type,
                "item_id": event.get("item_id"),
                "call_id": event.get("call_id"),
                "name": event.get("name"),
                "arguments_raw": event.get("arguments"),
                "arguments_parsed": None,
                "arguments_parse_error": None,
            })

    return calls


def build_capture_record(
    *,
    request_body: bytes,
    response_body: bytes,
    response_content_type: str,
    response_status: int,
    request_path: str,
    response_capture_truncated: bool = False,
    normalized_response_body: bytes | None = None,
    normalization_actions: list[dict[str, Any]] | None = None,
    adapter_enabled: bool = False,
) -> dict[str, Any]:
    try:
        request_data = json.loads(request_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        request_data = {}
    if not isinstance(request_data, dict):
        request_data = {}
    record = {
        "request_path": request_path,
        "model": request_data.get("model"),
        "tool_schemas": _tool_schemas(request_data),
        "response_status": response_status,
        "response_capture_truncated": response_capture_truncated,
        "tool_calls": extract_tool_call_payloads(response_body, response_content_type),
        "adapter_enabled": adapter_enabled,
    }
    if adapter_enabled:
        record["normalized_tool_calls"] = extract_tool_call_payloads(
            normalized_response_body if normalized_response_body is not None else response_body,
            response_content_type,
        )
        record["normalization_actions"] = normalization_actions or []
    return record


class CaptureProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    upstream_base = "http://127.0.0.1:11434"
    capture_path = Path("tool-payloads.jsonl")
    timeout_seconds = 300
    normalize_workspace_tools = False
    _capture_lock = threading.Lock()
    _opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _respond(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)
        self.close_connection = True

    def do_GET(self) -> None:
        if self.path == "/health":
            self._respond(200, b'{"ok":true}')
            return
        if self.path not in ALLOWED_PATHS:
            self._respond(404, b'{"error":"path_not_allowed"}')
            return
        self._forward(b"", capture=False)

    def do_POST(self) -> None:
        if self.path != "/v1/responses":
            self._respond(404, b'{"error":"path_not_allowed"}')
            return
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length or "0")
        except ValueError:
            self._respond(400, b'{"error":"invalid_content_length"}')
            return
        if length <= 0 or length > MAX_BODY_BYTES:
            self._respond(413, b'{"error":"request_body_size_rejected"}')
            return
        body = self.rfile.read(length)
        if len(body) != length:
            self._respond(400, b'{"error":"truncated_request_body"}')
            return
        self._forward(body, capture=True)

    def _forward(self, body: bytes, *, capture: bool) -> None:
        target = self.upstream_base + self.path
        headers = {
            key: value for key, value in self.headers.items()
            if key.lower() not in {"host", "content-length", "connection", "accept-encoding"}
        }
        headers["Accept-Encoding"] = "identity"
        request = urllib.request.Request(
            target,
            data=body if self.command == "POST" else None,
            headers=headers,
            method=self.command,
        )

        upstream_response = None
        status = 502
        response_content_type = "application/json"
        response_headers: dict[str, str] = {}
        try:
            upstream_response = self._opener.open(request, timeout=self.timeout_seconds)
            status = upstream_response.status
            response_content_type = upstream_response.headers.get("Content-Type", "application/json")
            response_headers = {
                key: value for key, value in upstream_response.headers.items()
                if key.lower() in {"cache-control", "retry-after", "x-request-id"}
            }
        except urllib.error.HTTPError as exc:
            upstream_response = exc
            status = exc.code
            response_content_type = exc.headers.get("Content-Type", "application/json")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            error_body = json.dumps({
                "error": "ollama_upstream_error",
                "exception": type(exc).__name__,
            }).encode("utf-8")
            self._respond(502, error_body)
            return

        if capture and self.normalize_workspace_tools:
            raw_chunks: list[bytes] = []
            response_size = 0
            while True:
                chunk = upstream_response.read1(64 * 1024)
                if not chunk:
                    break
                response_size += len(chunk)
                if response_size > MAX_NORMALIZED_RESPONSE_BYTES:
                    upstream_response.close()
                    self._respond(502, b'{"error":"normalized_response_size_limit_exceeded"}')
                    return
                raw_chunks.append(chunk)
            upstream_response.close()
            raw_body = b"".join(raw_chunks)
            normalized_body, normalization_actions = normalize_responses_body(
                raw_body, response_content_type
            )
            record = build_capture_record(
                request_body=body,
                response_body=raw_body,
                normalized_response_body=normalized_body,
                normalization_actions=normalization_actions,
                adapter_enabled=True,
                response_content_type=response_content_type,
                response_status=status,
                request_path=self.path,
                response_capture_truncated=False,
            )
            with self._capture_lock:
                self.capture_path.parent.mkdir(parents=True, exist_ok=True)
                with self.capture_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, sort_keys=True) + "\n")
            self.send_response(status)
            self.send_header("Content-Type", response_content_type)
            for key, value in response_headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(normalized_body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if normalized_body:
                self.wfile.write(normalized_body)
                self.wfile.flush()
            self.close_connection = True
            return

        # Forward bytes as they arrive. Do not buffer a complete SSE response
        # before returning the first event to Codex.
        self.send_response(status)
        self.send_header("Content-Type", response_content_type)
        for key, value in response_headers.items():
            self.send_header(key, value)
        self.send_header("Connection", "close")
        self.end_headers()

        captured = bytearray()
        capture_truncated = False
        client_disconnected = False
        try:
            while True:
                chunk = upstream_response.read1(64 * 1024)
                if not chunk:
                    break
                if capture and not capture_truncated:
                    if len(captured) + len(chunk) <= MAX_CAPTURE_BYTES:
                        captured.extend(chunk)
                    else:
                        capture_truncated = True
                if not client_disconnected:
                    try:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        # Continue draining Ollama so the final tool-call
                        # argument event can still be recorded for diagnosis.
                        client_disconnected = True
        finally:
            upstream_response.close()
            self.close_connection = True

        if capture:
            record = build_capture_record(
                request_body=body,
                response_body=bytes(captured),
                response_content_type=response_content_type,
                response_status=status,
                request_path=self.path,
                response_capture_truncated=capture_truncated,
            )
            with self._capture_lock:
                self.capture_path.parent.mkdir(parents=True, exist_ok=True)
                with self.capture_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, sort_keys=True) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=11435)
    parser.add_argument("--upstream", default="http://127.0.0.1:11434")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=int, default=300)
    parser.add_argument(
        "--normalize-workspace-tools",
        action="store_true",
        help="Apply an auditable least-privilege exec_command argument normalizer.",
    )
    args = parser.parse_args()
    if args.listen not in {"127.0.0.1", "::1", "localhost"}:
        parser.error("capture proxy must bind to loopback only")
    if args.port < 1024 or args.port > 65535:
        parser.error("port must be between 1024 and 65535")
    if args.upstream.rstrip("/") != "http://127.0.0.1:11434":
        parser.error("only the fixed local Ollama upstream is allowed")

    CaptureProxyHandler.upstream_base = args.upstream.rstrip("/")
    CaptureProxyHandler.capture_path = args.output.expanduser().resolve()
    CaptureProxyHandler.timeout_seconds = args.timeout_seconds
    CaptureProxyHandler.normalize_workspace_tools = args.normalize_workspace_tools
    server = ThreadingHTTPServer((args.listen, args.port), CaptureProxyHandler)
    server.daemon_threads = True
    print(f"Capture proxy listening on {args.listen}:{args.port}", flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
