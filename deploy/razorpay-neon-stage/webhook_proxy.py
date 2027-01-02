"""Neutral public ingress for Razorpay webhook delivery.

This service is intentionally a fixed, narrow relay. It accepts only POST
/hooks/incoming, forwards only the three Razorpay webhook headers plus the raw
body to the fixed GHOSTCAP receiver, and exposes no arbitrary proxy target.
"""
import asyncio
import urllib.error
import urllib.request
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

UPSTREAM_URL = (
    "https://ghostcap-razorpay-neon-stage.onrender.com/webhooks/razorpay"
)
MAX_BODY_BYTES = 1_048_576
UPSTREAM_TIMEOUT_SECONDS = 3.25
MAX_RESPONSE_BYTES = 65_536

app = FastAPI(
    title="GHOSTCAP Public Webhook Ingress",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _forward_to_receiver(
    body: bytes,
    signature: str,
    event_id: str,
) -> tuple[int, str, bytes]:
    """Forward to the one hard-coded receiver; never accept a caller URL."""
    headers = {"Content-Type": "application/json"}
    if signature:
        headers["X-Razorpay-Signature"] = signature
    if event_id:
        headers["X-Razorpay-Event-Id"] = event_id

    outbound = urllib.request.Request(
        UPSTREAM_URL,
        data=body,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            outbound, timeout=UPSTREAM_TIMEOUT_SECONDS
        ) as upstream:
            payload = upstream.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                return 502, "application/json", b'{"error":"upstream_response_too_large"}'
            return (
                upstream.status,
                upstream.headers.get("Content-Type", "application/json"),
                payload,
            )
    except urllib.error.HTTPError as exc:
        # Preserve the receiver's signature / validation status so Razorpay
        # can distinguish rejected events from transient relay failures.
        payload = exc.read(MAX_RESPONSE_BYTES + 1)
        if len(payload) > MAX_RESPONSE_BYTES:
            payload = b'{"error":"upstream_response_too_large"}'
        return exc.code, exc.headers.get("Content-Type", "application/json"), payload
    except (urllib.error.URLError, TimeoutError, OSError):
        return 503, "application/json", b'{"error":"upstream_unavailable"}'


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "ghostcap-public-webhook-ingress",
        "proxy_target": "fixed",
        "financial_mutations_enabled": False,
    }


@app.post("/hooks/incoming")
async def receive_webhook(request: Request) -> Response:
    body_buffer = bytearray()
    async for chunk in request.stream():
        if len(body_buffer) + len(chunk) > MAX_BODY_BYTES:
            return JSONResponse({"error": "body_too_large"}, status_code=413)
        body_buffer.extend(chunk)

    status, content_type, payload = await asyncio.to_thread(
        _forward_to_receiver,
        bytes(body_buffer),
        request.headers.get("x-razorpay-signature", ""),
        request.headers.get("x-razorpay-event-id", ""),
    )
    return Response(
        content=payload,
        status_code=status,
        media_type=content_type.split(";", 1)[0],
        headers={"Cache-Control": "no-store"},
    )
