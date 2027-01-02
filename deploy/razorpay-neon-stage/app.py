import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
from typing import Any

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from poller import RazorpayReadOnlyClient, run_poll_once

DATABASE_URL = os.environ.get("DATABASE_URL", "")
WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
MAX_BODY_BYTES = 1_048_576
EVENT_ID_RE = re.compile(r"^[\x21-\x7e]{1,128}$")
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_\-]{1,200}$")

app = FastAPI(
    title="GHOSTCAP Razorpay Staging Receiver",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _db_connect():
    if not DATABASE_URL:
        raise RuntimeError("database_not_configured")
    return psycopg.connect(DATABASE_URL, connect_timeout=5)


def _ensure_schema() -> None:
    with _db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ghostcap_razorpay_staging_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    refund_id TEXT,
                    payment_id TEXT,
                    receipt TEXT,
                    amount_paise BIGINT,
                    currency TEXT,
                    payload_sha256 CHAR(64) NOT NULL,
                    outcome TEXT NOT NULL
                        CHECK (outcome IN ('QUARANTINED', 'IGNORED')),
                    reason_code TEXT NOT NULL,
                    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS ghostcap_razorpay_staging_received_idx
                ON ghostcap_razorpay_staging_events (received_at DESC)
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS ghostcap_razorpay_staging_refund_idx
                ON ghostcap_razorpay_staging_events (refund_id)
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ghostcap_razorpay_api_observations (
                    entity_type TEXT NOT NULL CHECK (entity_type IN ('payment', 'refund')),
                    entity_id TEXT NOT NULL,
                    payment_id TEXT NOT NULL,
                    receipt TEXT,
                    status TEXT NOT NULL,
                    amount_paise BIGINT NOT NULL CHECK (amount_paise >= 0),
                    currency CHAR(3) NOT NULL,
                    created_at_epoch BIGINT,
                    amount_refunded_paise BIGINT,
                    refund_status TEXT,
                    payload_sha256 CHAR(64) NOT NULL,
                    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    PRIMARY KEY (entity_type, entity_id)
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS ghostcap_razorpay_api_pending_refunds_idx
                ON ghostcap_razorpay_api_observations (last_seen_at ASC, entity_id)
                WHERE entity_type = 'refund' AND status = 'pending'
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS ghostcap_razorpay_api_payment_created_idx
                ON ghostcap_razorpay_api_observations (created_at_epoch DESC)
                WHERE entity_type = 'payment'
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ghostcap_razorpay_api_poll_state (
                    poll_name TEXT PRIMARY KEY,
                    last_success_at BIGINT,
                    last_payment_count INTEGER NOT NULL DEFAULT 0,
                    last_refund_count INTEGER NOT NULL DEFAULT 0,
                    last_pending_refresh_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )


def _polling_configuration() -> tuple[str, str, str]:
    enabled = os.environ.get("RAZORPAY_API_POLLING_ENABLED", "false").lower() == "true"
    key_id = os.environ.get("RAZORPAY_API_KEY_ID", "")
    key_secret = os.environ.get("RAZORPAY_API_KEY_SECRET", "")
    if not enabled:
        return "disabled", "", ""
    if not key_id or not key_secret:
        return "blocked_missing_api_credentials", "", ""
    if not key_id.startswith("rzp_test_"):
        return "blocked_requires_test_mode_key", "", ""
    return "ready", key_id, key_secret


async def _run_read_only_api_poller(key_id: str, key_secret: str) -> None:
    client = RazorpayReadOnlyClient(key_id=key_id, key_secret=key_secret)
    interval = int(os.environ.get("RAZORPAY_API_POLL_INTERVAL_SECONDS", "300"))
    lookback = int(os.environ.get("RAZORPAY_API_LOOKBACK_DAYS", "30"))
    max_pages = int(os.environ.get("RAZORPAY_API_MAX_PAGES", "100"))
    max_pending = int(os.environ.get("RAZORPAY_API_MAX_PENDING_REFRESH_PER_RUN", "100"))
    if not 30 <= interval <= 3600:
        raise ValueError("RAZORPAY_API_POLL_INTERVAL_SECONDS must be 30..3600")
    if not 1 <= lookback <= 90:
        raise ValueError("RAZORPAY_API_LOOKBACK_DAYS must be 1..90")
    backoff = interval
    while True:
        try:
            counts = await asyncio.to_thread(
                run_poll_once,
                db_connect=_db_connect,
                client=client,
                lookback_days=lookback,
                max_pages=max_pages,
                max_pending_refunds=max_pending,
            )
            app.state.razorpay_polling_status = "active"
            logger.info("read_only_api_poll_completed %s", counts)
            backoff = interval
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            app.state.razorpay_polling_status = "degraded"
            # Exception text and provider response bodies may contain secrets.
            logger.warning("read_only_api_poll_failed error_type=%s", type(exc).__name__)
            backoff = min(max(interval, backoff * 2), 1800)
        await asyncio.sleep(backoff)


@app.on_event("startup")
def startup() -> None:
    _ensure_schema()
    status, key_id, key_secret = _polling_configuration()
    app.state.razorpay_polling_status = status
    app.state.razorpay_polling_task = None
    if status == "ready":
        app.state.razorpay_polling_status = "starting"
        app.state.razorpay_polling_task = asyncio.create_task(
            _run_read_only_api_poller(key_id, key_secret)
        )


@app.on_event("shutdown")
async def shutdown() -> None:
    task = getattr(app.state, "razorpay_polling_task", None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "service": "ghostcap-razorpay-neon-stage",
        "status": "ok",
        "mode": "signature-verified-inbox-and-read-only-api-observer",
        "razorpay_api_polling": getattr(app.state, "razorpay_polling_status", "starting"),
        "financial_mutations_enabled": False,
        "webhook_path": "/webhooks/razorpay",
        "health_path": "/healthz",
    }


@app.get("/healthz")
def healthz() -> JSONResponse:
    try:
        with _db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
                cur.execute(
                    "SELECT last_success_at FROM ghostcap_razorpay_api_poll_state WHERE poll_name = %s",
                    ("razorpay_read_only",),
                )
                poll_state = cur.fetchone()
        return JSONResponse(
            {
                "status": "ok",
                "database": "reachable",
                "razorpay_api_polling": getattr(app.state, "razorpay_polling_status", "starting"),
                "last_api_poll_success_epoch": poll_state[0] if poll_state else None,
                "financial_mutations_enabled": False,
            }
        )
    except Exception:
        return JSONResponse(
            {"status": "degraded", "database": "unavailable"},
            status_code=503,
        )


@app.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request) -> JSONResponse:
    if not WEBHOOK_SECRET:
        return JSONResponse(
            {"error": "webhook_secret_not_configured"},
            status_code=503,
        )

    # Enforce the limit while streaming so an oversized body is not buffered
    # completely before the size check.
    body_buffer = bytearray()
    async for chunk in request.stream():
        if len(body_buffer) + len(chunk) > MAX_BODY_BYTES:
            return JSONResponse({"error": "body_too_large"}, status_code=413)
        body_buffer.extend(chunk)
    body = bytes(body_buffer)

    signature = request.headers.get("x-razorpay-signature", "")
    expected = hmac.new(
        WEBHOOK_SECRET.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    if not signature or not hmac.compare_digest(expected, signature):
        return JSONResponse({"error": "invalid_signature"}, status_code=401)

    event_id = request.headers.get("x-razorpay-event-id", "")
    if not EVENT_ID_RE.fullmatch(event_id):
        return JSONResponse({"error": "invalid_event_id"}, status_code=400)

    try:
        payload = json.loads(body, object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return JSONResponse({"error": "invalid_json"}, status_code=400)

    if not isinstance(payload, dict):
        return JSONResponse({"error": "invalid_payload"}, status_code=400)

    event_type = payload.get("event")
    if not isinstance(event_type, str) or not event_type or len(event_type) > 128:
        return JSONResponse({"error": "invalid_event_type"}, status_code=400)

    refund_id = None
    payment_id = None
    receipt = None
    amount_paise = None
    currency = None

    if event_type in ("refund.processed", "refund.failed"):
        try:
            entity = payload["payload"]["refund"]["entity"]
        except (KeyError, TypeError):
            return JSONResponse({"error": "missing_refund_entity"}, status_code=400)

        if not isinstance(entity, dict):
            return JSONResponse({"error": "invalid_refund_entity"}, status_code=400)

        refund_id = entity.get("id")
        payment_id = entity.get("payment_id")
        receipt = entity.get("receipt")
        amount_paise = entity.get("amount")
        currency = entity.get("currency")

        if not isinstance(refund_id, str) or not IDENTIFIER_RE.fullmatch(refund_id):
            return JSONResponse({"error": "invalid_refund_id"}, status_code=400)
        if not isinstance(payment_id, str) or not IDENTIFIER_RE.fullmatch(payment_id):
            return JSONResponse({"error": "invalid_payment_id"}, status_code=400)
        if receipt is not None and (
            not isinstance(receipt, str) or len(receipt) > 200
        ):
            return JSONResponse({"error": "invalid_receipt"}, status_code=400)
        if (
            not isinstance(amount_paise, int)
            or isinstance(amount_paise, bool)
            or amount_paise <= 0
        ):
            return JSONResponse({"error": "invalid_amount"}, status_code=400)
        if not isinstance(currency, str) or len(currency) != 3:
            return JSONResponse({"error": "invalid_currency"}, status_code=400)

        outcome = "QUARANTINED"
        reason_code = (
            "authoritative_order_binding_required"
            if currency == "INR"
            else "unsupported_currency"
        )
    else:
        outcome = "IGNORED"
        reason_code = "unsupported_event_type"

    payload_digest = hashlib.sha256(body).hexdigest()

    try:
        with _db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO ghostcap_razorpay_staging_events (
                        event_id, event_type, refund_id, payment_id, receipt,
                        amount_paise, currency, payload_sha256, outcome, reason_code
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (event_id) DO NOTHING
                    RETURNING event_id
                    """,
                    (
                        event_id,
                        event_type,
                        refund_id,
                        payment_id,
                        receipt,
                        amount_paise,
                        currency,
                        payload_digest,
                        outcome,
                        reason_code,
                    ),
                )
                inserted = cur.fetchone()
                if inserted:
                    return JSONResponse(
                        {
                            "status": "recorded",
                            "event_id": event_id,
                            "outcome": outcome,
                            "reason_code": reason_code,
                            "financial_mutations_enabled": False,
                        },
                        status_code=200,
                    )

                cur.execute(
                    """
                    SELECT payload_sha256
                    FROM ghostcap_razorpay_staging_events
                    WHERE event_id = %s
                    """,
                    (event_id,),
                )
                existing = cur.fetchone()
                if existing and hmac.compare_digest(
                    existing[0].strip(), payload_digest
                ):
                    return JSONResponse(
                        {"status": "duplicate", "event_id": event_id},
                        status_code=200,
                    )
                return JSONResponse(
                    {"error": "event_id_payload_conflict", "event_id": event_id},
                    status_code=409,
                )
    except Exception:
        # Do not expose SQL, credentials, request bodies, or provider data.
        return JSONResponse({"error": "inbox_unavailable"}, status_code=503)
