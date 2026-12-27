"""Loopback-only browser handoff for Stripe test-mode 3D Secure challenges.

The PaymentIntent client secret is embedded only in a short-lived page served on
127.0.0.1, never placed in the URL, terminal output, or a persistent file.
"""
from __future__ import annotations

import html
import json
import re
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class Stripe3DSBrowserChallenge:
    """Serve one ephemeral, loopback-only Stripe.js confirmation page."""

    def __init__(
        self,
        *,
        publishable_key: str,
        connected_account_id: str,
        client_secret: str,
        timeout_seconds: int = 180,
        browser_open: Any = webbrowser.open,
    ) -> None:
        if type(publishable_key) is not str or not publishable_key.startswith("pk_test_"):
            raise ValueError("a Stripe test-mode publishable key is required for browser authentication")
        if any(ch.isspace() for ch in publishable_key):
            raise ValueError("Stripe publishable key contains invalid whitespace")
        if type(connected_account_id) is not str or re.fullmatch(r"acct_[A-Za-z0-9]{8,64}", connected_account_id) is None:
            raise ValueError("connected account ID is invalid")
        if (
            type(client_secret) is not str
            or re.fullmatch(r"pi_[A-Za-z0-9]{8,80}_secret_[A-Za-z0-9]+", client_secret) is None
        ):
            raise ValueError("PaymentIntent client secret is malformed")
        if type(timeout_seconds) is not int or not 30 <= timeout_seconds <= 600:
            raise ValueError("authentication timeout must be between 30 and 600 seconds")

        self.publishable_key = publishable_key
        self.connected_account_id = connected_account_id
        self.client_secret = client_secret
        self.timeout_seconds = timeout_seconds
        self.browser_open = browser_open
        self.result_event = threading.Event()
        self.result_status: str | None = None
        self._token = secrets.token_urlsafe(32)
        self._nonce = secrets.token_urlsafe(18)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def _page(self) -> bytes:
        # Values are JSON encoded and additionally escape HTML-sensitive
        # characters before entering an inline script context.
        def js(value: str) -> str:
            return (
                json.dumps(value, ensure_ascii=True)
                .replace("<", "\\u003c")
                .replace(">", "\\u003e")
                .replace("&", "\\u0026")
            )

        nonce = self._nonce
        callback_path = "/_ghostcap/3ds/" + self._token
        script = f"""
        const stripe = Stripe({js(self.publishable_key)}, {{
          stripeAccount: {js(self.connected_account_id)}
        }});
        const clientSecret = {js(self.client_secret)};
        const callbackPath = {js(callback_path)};
        const statusNode = document.getElementById("status");
        const button = document.getElementById("authenticate");

        async function report(status) {{
          try {{
            await fetch(callbackPath, {{
              method: "POST",
              headers: {{ "Content-Type": "application/json" }},
              cache: "no-store",
              body: JSON.stringify({{ status }})
            }});
          }} catch (_) {{
            statusNode.textContent = "Could not notify the local test runner. Check the terminal before retrying.";
          }}
        }}

        button.addEventListener("click", async () => {{
          button.disabled = true;
          statusNode.textContent = "Waiting for Stripe test authentication…";
          try {{
            const result = await stripe.confirmCardPayment(clientSecret);
            if (result.error) {{
              statusNode.textContent = "Authentication did not complete. Check the terminal and Stripe test Dashboard.";
              await report("failed");
              return;
            }}
            const state = result.paymentIntent && result.paymentIntent.status;
            if (state === "succeeded") {{
              statusNode.textContent = "Test payment authenticated successfully. You can return to the terminal.";
              await report("succeeded");
              return;
            }}
            statusNode.textContent = "Stripe returned status: " + String(state || "unknown") + ". The refund will not be attempted.";
            await report(["requires_action", "requires_payment_method", "canceled"].includes(state) ? state : "failed");
          }} catch (_) {{
            statusNode.textContent = "Stripe authentication failed. Check the terminal and Stripe test Dashboard.";
            await report("failed");
          }} finally {{
            button.disabled = true;
          }}
        }});
        """
        page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>GHOSTCAP Stripe test authentication</title>
<style>
body{{font:16px system-ui,sans-serif;max-width:640px;margin:12vh auto;padding:24px;line-height:1.5;color:#172033}}
main{{border:1px solid #d7deea;border-radius:14px;padding:28px}}
button{{padding:12px 18px;border:0;border-radius:8px;background:#1d4ed8;color:white;font-weight:600;font-size:16px}}
button:disabled{{opacity:.55}}#status{{min-height:3em;margin-top:18px}}
small{{color:#526078}}
</style>
</head>
<body><main>
<h1>GHOSTCAP Stripe test authentication</h1>
<p>This page completes a test-mode PaymentIntent for the connected test account. It does not collect or display card details.</p>
<p><strong>Amount:</strong> the amount configured in your local test command.</p>
<button id="authenticate" type="button">Authenticate test payment</button>
<p id="status" role="status" aria-live="polite">Click the button to open Stripe's test authentication challenge.</p>
<small>Keep this page open until it reports completion. The local runner will not request a refund unless Stripe confirms the PaymentIntent is succeeded.</small>
</main>
<script src="https://js.stripe.com/v3/"></script>
<script nonce="{html.escape(nonce, quote=True)}">{script}</script>
</body></html>"""
        return page.encode("utf-8")

    def start(self) -> str:
        challenge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format: str, *args: Any) -> None:
                # Never log the one-time path, client secret, or browser payload.
                return

            def _headers(self, status: int, content_type: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.send_header("Pragma", "no-cache")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'none'; "
                    + "script-src 'nonce-" + challenge._nonce + "' https://js.stripe.com; "
                    + "frame-src https://*.stripe.com https://*.stripe.network; "
                    + "connect-src 'self' https://api.stripe.com https://*.stripe.com https://*.stripe.network; "
                    + "img-src data: https://*.stripe.com https://*.stripe.network; "
                    + "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; object-src 'none'",
                )
                self.end_headers()

            def do_GET(self) -> None:
                expected_host = f"127.0.0.1:{self.server.server_port}"
                if self.headers.get("Host") != expected_host:
                    self._headers(403, "text/plain; charset=utf-8")
                    self.wfile.write(b"Forbidden")
                    return
                if self.path != "/_ghostcap/3ds/" + challenge._token:
                    self._headers(404, "text/plain; charset=utf-8")
                    self.wfile.write(b"Not found")
                    return
                body = challenge._page()
                self._headers(200, "text/html; charset=utf-8")
                self.wfile.write(body)

            def do_POST(self) -> None:
                if self.path != "/_ghostcap/3ds/" + challenge._token:
                    self._headers(404, "application/json")
                    self.wfile.write(b'{"status":"not_found"}')
                    return
                expected_origin = f"http://127.0.0.1:{self.server.server_port}"
                expected_host = f"127.0.0.1:{self.server.server_port}"
                if self.headers.get("Host") != expected_host or self.headers.get("Origin") != expected_origin:
                    self._headers(403, "application/json")
                    self.wfile.write(b'{"status":"forbidden"}')
                    return
                if self.headers.get_content_type() != "application/json":
                    self._headers(415, "application/json")
                    self.wfile.write(b'{"status":"unsupported_media_type"}')
                    return
                raw_length = self.headers.get("Content-Length", "")
                if not raw_length.isascii() or not raw_length.isdigit() or int(raw_length) > 1024:
                    self._headers(413, "application/json")
                    self.wfile.write(b'{"status":"invalid_length"}')
                    return
                try:
                    payload = json.loads(self.rfile.read(int(raw_length)).decode("utf-8"))
                except (UnicodeError, json.JSONDecodeError):
                    self._headers(400, "application/json")
                    self.wfile.write(b'{"status":"invalid_json"}')
                    return
                if type(payload) is not dict or set(payload) != {"status"}:
                    self._headers(400, "application/json")
                    self.wfile.write(b'{"status":"invalid_payload"}')
                    return
                status = payload.get("status")
                if type(status) is not str or status not in {
                    "succeeded", "failed", "requires_action", "requires_payment_method", "canceled"
                }:
                    self._headers(400, "application/json")
                    self.wfile.write(b'{"status":"invalid_status"}')
                    return
                if challenge.result_event.is_set():
                    self._headers(409, "application/json")
                    self.wfile.write(b'{"status":"already_recorded"}')
                    return
                challenge.result_status = status
                challenge.result_event.set()
                self._headers(200, "application/json")
                self.wfile.write(b'{"status":"recorded"}')

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="ghostcap-stripe-3ds-local",
            daemon=True,
        )
        self._thread.start()
        url = f"http://127.0.0.1:{self._server.server_port}/_ghostcap/3ds/{self._token}"
        if not self.browser_open(url, new=1, autoraise=True):
            self.stop()
            raise RuntimeError(
                "could not open the local Stripe 3DS page; open this one-time URL manually: " + url
            )
        return url

    def wait(self) -> str:
        if not self.result_event.wait(self.timeout_seconds):
            raise TimeoutError(
                "Stripe test authentication was not completed before timeout; "
                "the refund was not attempted. Inspect the Stripe test Dashboard before retrying."
            )
        return self.result_status or "unknown"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None


def run_stripe_3ds_browser_challenge(
    *,
    publishable_key: str,
    connected_account_id: str,
    client_secret: str,
    timeout_seconds: int = 180,
    browser_open: Any = webbrowser.open,
) -> str:
    """Open a local Stripe.js page and wait for an explicit authenticated result."""
    challenge = Stripe3DSBrowserChallenge(
        publishable_key=publishable_key,
        connected_account_id=connected_account_id,
        client_secret=client_secret,
        timeout_seconds=timeout_seconds,
        browser_open=browser_open,
    )
    try:
        challenge.start()
        return challenge.wait()
    finally:
        challenge.stop()
