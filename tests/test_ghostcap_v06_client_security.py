"""Security checks for the GHOSTCAP HTTP capture client."""
from __future__ import annotations

import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ghostcap_v06.capture_service import CaptureServiceClient, CaptureServiceError


TOKEN = "x" * 48


class ClientEndpointPolicyTests(unittest.TestCase):
    def test_loopback_http_and_remote_https_are_accepted(self):
        self.assertEqual(CaptureServiceClient("http://127.0.0.1:8765", TOKEN).base_url,
                         "http://127.0.0.1:8765")
        self.assertEqual(CaptureServiceClient("http://[::1]:8765", TOKEN).base_url,
                         "http://[::1]:8765")
        self.assertEqual(CaptureServiceClient("https://capture.example.com", TOKEN).base_url,
                         "https://capture.example.com")

    def test_remote_plain_http_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "must use HTTPS"):
            CaptureServiceClient("http://capture.example.com", TOKEN)

    def test_credentials_query_and_fragment_are_rejected(self):
        invalid_urls = [
            "https://user:secret@capture.example.com",
            "https://capture.example.com?token=secret",
            "https://capture.example.com#fragment",
            "file:///tmp/capture",
            "https:///missing-host",
        ]
        for url in invalid_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    CaptureServiceClient(url, TOKEN)

    def test_timeout_must_be_finite_and_positive(self):
        for timeout in (0, -1, float("nan"), float("inf"), True):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    CaptureServiceClient("http://127.0.0.1:8765", TOKEN, timeout=timeout)

    def test_redirect_is_not_followed(self):
        requested_paths = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requested_paths.append(self.path)
                self.send_response(302 if self.path == "/start" else 200)
                if self.path == "/start":
                    self.send_header("Location", "/target")
                self.end_headers()
                if self.path != "/start":
                    self.wfile.write(b'{"ok":true}')

            def do_GET(self):
                requested_paths.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, format, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = CaptureServiceClient(f"http://127.0.0.1:{server.server_port}", TOKEN)
            with self.assertRaisesRegex(CaptureServiceError, "HTTP 302"):
                client._request("POST", "/start", {})
            self.assertEqual(requested_paths, ["/start"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
