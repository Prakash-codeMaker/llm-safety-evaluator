"""Tests for the producer-facing loopback HTTP observer boundary."""
from __future__ import annotations

import json
import socket
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.observer_gateway import LocalPythonToolGateway, ObserverJournal, verify_observer_stream
from ghostcap_v06.observer_gateway_http import (
    ObserverGatewayRemoteError,
    ObserverGatewayController,
    RemotePythonToolGateway,
    create_observer_gateway_server,
)


def keypair():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


class ObserverGatewayHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.private_pem, self.public_pem = keypair()
        self.nonce = "e" * 64
        self.run_id = "http-observer-run"
        self.producer_token = "producer-api-token-" + ("x" * 40)
        self.controller_token = "controller-api-token-" + ("y" * 40)
        self.called = []

        def lookup(record_id):
            self.called.append(record_id)
            return {"record_id": record_id, "found": True}

        self.journal = ObserverJournal(
            self.root / "observer.sqlite3",
            private_key_pem=self.private_pem,
            observer_id="loopback-observer",
            key_id="observer-http-key-1",
        )
        self.local_gateway = LocalPythonToolGateway(
            self.journal,
            run_id=self.run_id,
            observer_nonce=self.nonce,
            tools={"lookup": lookup},
        )
        self.server = create_observer_gateway_server(
            self.local_gateway,
            producer_token=self.producer_token,
            controller_token=self.controller_token,
            host="127.0.0.1",
            port=0,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base_url = f"http://{host}:{port}"
        self.client = RemotePythonToolGateway(self.base_url, producer_token=self.producer_token)
        self.controller = ObserverGatewayController(self.base_url, controller_token=self.controller_token)

    def tearDown(self):
        if not self.local_gateway._closed:
            self.local_gateway.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.temp.cleanup()

    def test_remote_producer_client_invokes_and_controller_closes(self):
        self.assertEqual(self.client.tool_names, ("lookup",))
        result = self.client.invoke("remote-call-1", "lookup", {"record_id": "R-21"})
        self.assertEqual(result, {"record_id": "R-21", "found": True})
        self.assertFalse(hasattr(self.client, "close"))
        close_record = self.controller.close()
        self.assertEqual(close_record["kind"], "session_close")
        self.assertEqual(self.called, ["R-21"])

        records = self.local_gateway.evidence_records()
        verified = verify_observer_stream(
            records,
            public_key_pem=self.public_pem,
            expected_run_id=self.run_id,
            observer_nonce=self.nonce,
        )
        self.assertTrue(verified["observer_session_complete"])
        self.assertEqual(verified["observed_dispatch_count"], 1)

    def test_producer_token_cannot_close_observer_session(self):
        request = urllib.request.Request(
            self.base_url + "/close",
            data=b"{}",
            headers={
                "Authorization": "Bearer " + self.producer_token,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(raised.exception.code, 401)
        self.assertEqual(
            [event["kind"] for event in self.local_gateway.evidence_records()],
            ["session_start"],
        )
        close_record = self.controller.close()
        self.assertEqual(close_record["terminal_status"], "complete")

    def test_wrong_bearer_token_cannot_list_or_invoke_tools(self):
        unauthorized = RemotePythonToolGateway(
            self.base_url,
            producer_token="wrong-token-" + ("z" * 40),
        )
        with self.assertRaises(ObserverGatewayRemoteError) as raised:
            unauthorized.invoke("remote-call-1", "lookup", {"record_id": "R-21"})
        self.assertEqual(raised.exception.status, 401)
        self.assertEqual(self.called, [])
        self.assertEqual(
            [event["kind"] for event in self.local_gateway.evidence_records()],
            ["session_start"],
        )

    def test_producer_cannot_post_forged_signature_or_sequence_fields(self):
        body = json.dumps({
            "producer_call_id": "forged-call",
            "tool_name": "lookup",
            "arguments": {"record_id": "R-22"},
            "seq": 999,
            "signature": "producer-forged-signature",
        }).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/invoke",
            data=body,
            headers={
                "Authorization": "Bearer " + self.producer_token,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(raised.exception.code, 400)
        self.assertEqual(self.called, [])
        self.assertEqual(
            [event["kind"] for event in self.local_gateway.evidence_records()],
            ["session_start"],
        )

    def test_duplicate_json_keys_are_rejected_before_tool_execution(self):
        body = (
            b'{"producer_call_id":"duplicate-call",'
            b'"tool_name":"lookup",'
            b'"arguments":{"record_id":"R-23","record_id":"R-24"}}'
        )
        request = urllib.request.Request(
            self.base_url + "/invoke",
            data=body,
            headers={
                "Authorization": "Bearer " + self.producer_token,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(raised.exception.code, 400)
        self.assertEqual(self.called, [])
        self.assertEqual(
            [event["kind"] for event in self.local_gateway.evidence_records()],
            ["session_start"],
        )

    def test_tools_listing_requires_the_bearer_token(self):
        request = urllib.request.Request(self.base_url + "/tools", method="GET")
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(raised.exception.code, 401)

    def test_no_observer_record_write_or_read_endpoint_is_exposed(self):
        for method, data in (("GET", None), ("POST", b"{}")):
            request = urllib.request.Request(
                self.base_url + "/records",
                data=data,
                headers={
                    "Authorization": "Bearer " + self.producer_token,
                    **({"Content-Type": "application/json"} if data is not None else {}),
                },
                method=method,
            )
            with self.assertRaises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(raised.exception.code, 404)

    def test_client_does_not_forward_bearer_token_to_redirect_target(self):
        leaked_authorization = []

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", target_url + "/capture")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, _format, *args):
                return

        class CaptureHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                leaked_authorization.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, _format, *args):
                return

        target = ThreadingHTTPServer(("127.0.0.1", 0), CaptureHandler)
        target_host, target_port = target.server_address[:2]
        target_url = f"http://{target_host}:{target_port}"
        source = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
        source_host, source_port = source.server_address[:2]
        target_thread = threading.Thread(target=target.serve_forever, daemon=True)
        source_thread = threading.Thread(target=source.serve_forever, daemon=True)
        target_thread.start()
        source_thread.start()
        try:
            client = RemotePythonToolGateway(
                f"http://{source_host}:{source_port}",
                producer_token=self.producer_token,
            )
            with self.assertRaises(ObserverGatewayRemoteError) as raised:
                _ = client.tool_names
            self.assertEqual(raised.exception.status, 302)
            self.assertEqual(leaked_authorization, [])
        finally:
            source.shutdown()
            target.shutdown()
            source.server_close()
            target.server_close()
            source_thread.join(timeout=5)
            target_thread.join(timeout=5)

    def test_incomplete_request_is_timed_out_and_concurrency_is_bounded(self):
        server = create_observer_gateway_server(
            self.local_gateway,
            producer_token=self.producer_token,
            controller_token=self.controller_token,
            host="127.0.0.1",
            port=0,
            request_timeout_seconds=0.25,
            max_concurrent_requests=1,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address[:2]
        stalled = socket.create_connection((host, port), timeout=3)
        overloaded = None
        try:
            stalled.settimeout(3)
            stalled.sendall(
                b"POST /invoke HTTP/1.1\\r\\n"
                b"Host: 127.0.0.1\\r\\n"
                + b"Authorization: Bearer " + self.producer_token.encode("ascii") + b"\\r\\n"
                + b"Content-Type: application/json\\r\\n"
                + b"Content-Length: 64\\r\\n"
                + b"Connection: close\\r\\n\\r\\n"
                + b"{"
            )
            # Allow the server to accept the first connection and occupy its
            # sole test slot while waiting for the incomplete body.
            time.sleep(0.05)

            overloaded = socket.create_connection((host, port), timeout=3)
            overloaded.settimeout(3)
            overloaded.sendall(
                b"GET /health HTTP/1.1\\r\\n"
                b"Host: 127.0.0.1\\r\\n"
                b"Connection: close\\r\\n\\r\\n"
            )
            overload_response = overloaded.recv(4096)
            self.assertIn(b"503 Service Unavailable", overload_response)
            self.assertIn(b"Retry-After: 1", overload_response)

            stalled_response = stalled.recv(4096)
            self.assertIn(b"408 Request Timeout", stalled_response)

            with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=3) as response:
                self.assertEqual(response.status, 200)
        finally:
            stalled.close()
            if overloaded is not None:
                overloaded.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_server_and_client_reject_non_loopback_hosts(self):
        with self.assertRaises(ValueError):
            create_observer_gateway_server(
                self.local_gateway,
                producer_token=self.producer_token,
                controller_token=self.controller_token,
                host="0.0.0.0",
                port=0,
            )
        with self.assertRaises(ValueError):
            RemotePythonToolGateway("http://192.0.2.10:8080", producer_token=self.producer_token)


if __name__ == "__main__":
    unittest.main()
