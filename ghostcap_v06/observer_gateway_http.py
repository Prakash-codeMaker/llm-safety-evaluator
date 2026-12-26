"""Authenticated loopback transport for a separately run observer worker.

The producer credential can list and invoke protected tools. A distinct
controller credential is required to close the observer session. No HTTP
endpoint accepts observer records, sequence numbers, hashes or signatures.
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore, Thread
from urllib.parse import urlsplit
from typing import Any

from .observer_gateway import (
    LocalPythonToolGateway,
    ObserverConflict,
    ObserverGatewayToolError,
    ObserverValidationError,
    _canonical,
    _strict_json,
)

_MAX_HTTP_BODY = 1024 * 1024
_MAX_HTTP_RESPONSE = 16 * 1024 * 1024
_DEFAULT_REQUEST_TIMEOUT_SECONDS = 10.0
_DEFAULT_MAX_CONCURRENT_REQUESTS = 32


class ObserverGatewayRemoteError(RuntimeError):
    """The observer service rejected a remote gateway request."""

    def __init__(self, status: int, error_type: str, message: str):
        super().__init__(f"observer gateway HTTP {status}: {message}")
        self.status = status
        self.error_type = error_type


def _duplicate_key_rejector(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(value: str):
    raise ValueError(f"non-standard JSON constant: {value}")


def _loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Do not forward observer bearer credentials to a redirect destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _validate_client_config(base_url: str, token: str, timeout: float, label: str) -> str:
    parts = urlsplit(base_url)
    if (
        parts.scheme != "http"
        or parts.hostname is None
        or not _loopback_host(parts.hostname)
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ValueError("base_url must be an HTTP loopback URL without credentials, query or fragment")
    try:
        _ = parts.port
    except ValueError as exc:
        raise ValueError("base_url has an invalid port") from exc
    if type(token) is not str or len(token) < 32 or len(token) > 512:
        raise ValueError(f"{label} must contain 32-512 characters")
    if type(timeout) not in (int, float) or timeout <= 0 or timeout > 120:
        raise ValueError("timeout must be greater than 0 and at most 120 seconds")
    return base_url.rstrip("/")


class _BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """Threaded server with a hard cap on admitted requests."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        request_handler: type[BaseHTTPRequestHandler],
        *,
        max_concurrent_requests: int,
    ) -> None:
        self._request_slots = BoundedSemaphore(max_concurrent_requests)
        super().__init__(server_address, request_handler)

    def process_request(self, request, client_address) -> None:
        if not self._request_slots.acquire(blocking=False):
            body = b'{"error_type":"Overloaded","message":"observer gateway request capacity is full"}'
            response = (
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: application/json; charset=utf-8\r\n"
                b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
                b"Cache-Control: no-store\r\n"
                b"Connection: close\r\n"
                b"Retry-After: 1\r\n\r\n"
                + body
            )
            try:
                # This write runs in the accept loop, not a worker thread.
                # Bound it too so a non-reading peer cannot stall admission.
                request.settimeout(1.0)
                request.sendall(response)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()


def create_observer_gateway_server(
    gateway: LocalPythonToolGateway,
    *,
    producer_token: str,
    controller_token: str,
    host: str = "127.0.0.1",
    port: int = 0,
    shutdown_on_close: bool = False,
    request_timeout_seconds: float = _DEFAULT_REQUEST_TIMEOUT_SECONDS,
    max_concurrent_requests: int = _DEFAULT_MAX_CONCURRENT_REQUESTS,
) -> ThreadingHTTPServer:
    """Create a bounded loopback server with separate producer/controller credentials.

    Incomplete or slow HTTP requests are limited by request_timeout_seconds.
    At most max_concurrent_requests handler threads are admitted at once;
    excess connections receive a retryable HTTP 503 without creating a thread.
    """
    if not isinstance(gateway, LocalPythonToolGateway):
        raise TypeError("gateway must be a LocalPythonToolGateway")
    if type(producer_token) is not str or len(producer_token) < 32 or len(producer_token) > 512:
        raise ValueError("producer_token must contain 32-512 characters")
    if type(controller_token) is not str or len(controller_token) < 32 or len(controller_token) > 512:
        raise ValueError("controller_token must contain 32-512 characters")
    if hmac.compare_digest(producer_token.encode("utf-8"), controller_token.encode("utf-8")):
        raise ValueError("producer_token and controller_token must be different")
    if not _loopback_host(host):
        raise ValueError("observer gateway HTTP server may bind only to a loopback address")
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("port must be an integer between 0 and 65535")
    if type(shutdown_on_close) is not bool:
        raise ValueError("shutdown_on_close must be a boolean")
    if (
        type(request_timeout_seconds) not in (int, float)
        or not 0.1 <= request_timeout_seconds <= 120
    ):
        raise ValueError("request_timeout_seconds must be between 0.1 and 120 seconds")
    if (
        type(max_concurrent_requests) is not int
        or not 1 <= max_concurrent_requests <= 128
    ):
        raise ValueError("max_concurrent_requests must be an integer between 1 and 128")

    class Handler(BaseHTTPRequestHandler):
        server_version = "GHOSTCAPObserver/1"
        sys_version = ""
        timeout = float(request_timeout_seconds)

        def log_message(self, _format: str, *args: Any) -> None:
            # Do not log request headers, bearer tokens, tool arguments or outputs.
            return

        def _send(self, status: int, value: dict[str, Any]) -> None:
            body = json.dumps(
                value, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")
            if len(body) > _MAX_HTTP_RESPONSE:
                status = 413
                body = b'{"error_type":"EvidenceExportTooLarge","message":"controller evidence export exceeds the response size limit"}'
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self, token: str) -> bool:
            supplied = self.headers.get("Authorization", "")
            expected = "Bearer " + token
            return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))

        def _read_json(self) -> dict[str, Any]:
            content_type = self.headers.get("Content-Type", "")
            if content_type.split(";", 1)[0].strip().lower() != "application/json":
                raise ValueError("Content-Type must be application/json")
            raw_length = self.headers.get("Content-Length")
            if raw_length is None or not raw_length.isdigit():
                raise ValueError("Content-Length is required")
            length = int(raw_length)
            if length > _MAX_HTTP_BODY:
                raise ValueError("request body exceeds the size limit")
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError("request body is incomplete")
            value = json.loads(
                body.decode("utf-8"),
                object_pairs_hook=_duplicate_key_rejector,
                parse_constant=_reject_json_constant,
            )
            if type(value) is not dict or not _strict_json(value):
                raise ValueError("request body must be a strict JSON object")
            _canonical(value)
            return value

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"ok": True})
                return
            if self.path == "/tools":
                if not self._authorized(producer_token):
                    self._send(401, {"error_type": "Unauthorized", "message": "producer authentication required"})
                    return
                self._send(200, {"tool_names": list(gateway.tool_names)})
                return
            self._send(404, {"error_type": "NotFound", "message": "endpoint not found"})

        def do_POST(self) -> None:
            if self.path == "/invoke":
                if not self._authorized(producer_token):
                    self._send(401, {"error_type": "Unauthorized", "message": "producer authentication required"})
                    return
            elif self.path == "/close":
                if not self._authorized(controller_token):
                    self._send(401, {"error_type": "Unauthorized", "message": "controller authentication required"})
                    return
            else:
                self._send(404, {"error_type": "NotFound", "message": "endpoint not found"})
                return

            try:
                value = self._read_json()
                if self.path == "/invoke":
                    if set(value) != {"producer_call_id", "tool_name", "arguments"}:
                        raise ValueError("invoke body must contain exactly producer_call_id, tool_name and arguments")
                    if type(value["arguments"]) is not dict:
                        raise ValueError("arguments must be a JSON object")
                    result = gateway.invoke(
                        value["producer_call_id"], value["tool_name"], value["arguments"]
                    )
                    self._send(200, {"result": result})
                    return
                include_records = value == {"include_records": True}
                if value not in ({}, {"include_records": True}):
                    raise ValueError("close body must be empty or request include_records=true")
                close_record = gateway.close()
                response = {"close_record": close_record}
                if include_records:
                    # Only the controller-authenticated close response carries
                    # the signed stream. The producer has no records endpoint
                    # or token capable of reaching this branch.
                    response["records"] = gateway.evidence_records()
                self._send(200, response)
                if shutdown_on_close:
                    Thread(target=self.server.shutdown, daemon=True).start()
            except TimeoutError:
                self.close_connection = True
                try:
                    self._send(408, {"error_type": "RequestTimeout", "message": "request body was not received in time"})
                except OSError:
                    pass
            except (ValueError, ObserverValidationError) as exc:
                self._send(400, {"error_type": type(exc).__name__, "message": str(exc)[:256]})
            except KeyError:
                self._send(404, {"error_type": "UnknownTool", "message": "tool route is not registered"})
            except ObserverConflict as exc:
                self._send(409, {"error_type": type(exc).__name__, "message": str(exc)[:256]})
            except ObserverGatewayToolError as exc:
                self._send(502, {"error_type": type(exc).__name__, "message": str(exc)[:256]})
            except Exception:
                self._send(500, {"error_type": "ObserverInternalError", "message": "observer gateway request failed"})

        def do_PUT(self) -> None:
            self._send(405, {"error_type": "MethodNotAllowed", "message": "method not allowed"})

        def do_PATCH(self) -> None:
            self._send(405, {"error_type": "MethodNotAllowed", "message": "method not allowed"})

        def do_DELETE(self) -> None:
            self._send(405, {"error_type": "MethodNotAllowed", "message": "method not allowed"})

    return _BoundedThreadingHTTPServer(
        (host, port),
        Handler,
        max_concurrent_requests=max_concurrent_requests,
    )


class _LoopbackHTTPClient:
    def __init__(self, base_url: str, *, token: str, token_label: str, timeout: float):
        self._base_url = _validate_client_config(base_url, token, timeout, token_label)
        self._token = token
        self._timeout = float(timeout)

    def _request(self, method: str, path: str, value: dict[str, Any] | None = None) -> dict[str, Any]:
        body = None if value is None else _canonical(value)
        request = urllib.request.Request(
            self._base_url + path,
            data=body,
            headers={
                "Authorization": "Bearer " + self._token,
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
            method=method,
        )
        try:
            opener = urllib.request.build_opener(_NoRedirectHandler())
            with opener.open(request, timeout=self._timeout) as response:
                raw = response.read(_MAX_HTTP_RESPONSE + 1)
                if len(raw) > _MAX_HTTP_RESPONSE:
                    raise ObserverGatewayRemoteError(response.status, "ResponseTooLarge", "response exceeds size limit")
                result = json.loads(raw.decode("utf-8"))
                if type(result) is not dict:
                    raise ObserverGatewayRemoteError(response.status, "InvalidResponse", "response must be a JSON object")
                return result
        except urllib.error.HTTPError as exc:
            raw = exc.read(_MAX_HTTP_BODY)
            try:
                detail = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                detail = {}
            raise ObserverGatewayRemoteError(
                exc.code,
                str(detail.get("error_type", "HTTPError")),
                str(detail.get("message", "observer gateway rejected the request")),
            ) from exc
        except urllib.error.URLError as exc:
            raise ObserverGatewayRemoteError(0, "ConnectionError", "observer gateway is unavailable") from exc


class RemotePythonToolGateway(_LoopbackHTTPClient):
    """Producer-side client: tool listing and invocation only, no session control."""

    def __init__(self, base_url: str, *, producer_token: str, timeout: float = 10.0):
        super().__init__(
            base_url, token=producer_token, token_label="producer_token", timeout=timeout
        )

    @property
    def tool_names(self) -> tuple[str, ...]:
        result = self._request("GET", "/tools")
        names = result.get("tool_names")
        if type(names) is not list or any(type(name) is not str for name in names):
            raise ObserverGatewayRemoteError(502, "InvalidResponse", "observer gateway returned an invalid tool list")
        return tuple(names)

    def invoke(self, producer_call_id: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = self._request("POST", "/invoke", {
            "producer_call_id": producer_call_id,
            "tool_name": tool_name,
            "arguments": arguments,
        })
        output = result.get("result")
        if type(output) is not dict:
            raise ObserverGatewayRemoteError(502, "InvalidResponse", "observer gateway returned an invalid tool result")
        return output


class ObserverGatewayController(_LoopbackHTTPClient):
    """Trusted run-controller client with authority to close the observer session."""

    def __init__(self, base_url: str, *, controller_token: str, timeout: float = 10.0):
        super().__init__(
            base_url, token=controller_token, token_label="controller_token", timeout=timeout
        )

    def close_and_export(self) -> dict[str, Any]:
        """Close the run and return its signed stream to the trusted controller."""
        result = self._request("POST", "/close", {"include_records": True})
        close_record = result.get("close_record")
        records = result.get("records")
        if (
            type(close_record) is not dict
            or type(records) is not list
            or any(type(record) is not dict for record in records)
        ):
            raise ObserverGatewayRemoteError(
                502,
                "InvalidResponse",
                "observer gateway returned an invalid controller evidence export",
            )
        return {"close_record": close_record, "records": records}

    def close(self) -> dict[str, Any]:
        """Close the run without exporting records; use close_and_export() to verify."""
        result = self._request("POST", "/close", {})
        close_record = result.get("close_record")
        if type(close_record) is not dict:
            raise ObserverGatewayRemoteError(
                502,
                "InvalidResponse",
                "observer gateway returned an invalid close record",
            )
        return close_record
