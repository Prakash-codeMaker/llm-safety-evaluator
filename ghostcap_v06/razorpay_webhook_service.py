"""Dedicated, non-dispatching Razorpay webhook staging ingress.

This service validates Razorpay signatures and durably records webhook
deliveries. It intentionally does not expose order mutation, refund dispatch,
or credential-management endpoints. An event that cannot be bound to an
authoritative order/outbox record is quarantined by the shared handler.
"""
from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from .external_effects import SQLITE_EXTERNAL_EFFECT_OUTBOX_DDL
from .razorpay_webhooks import (
    RazorpayRefundWebhookHandler,
    RazorpayWebhookEventIdConflict,
    RazorpayWebhookRequestError,
    RazorpayWebhookSignatureError,
)
from .sqlite_effect_store import SQLiteTransactionalEffectStore


_MAX_DB_PATH_BYTES = 4096


def _initialize_staging_database(database_path: Path) -> None:
    raw_path = str(database_path)
    if (
        not database_path.is_absolute()
        or not raw_path
        or len(raw_path.encode("utf-8")) > _MAX_DB_PATH_BYTES
        or database_path.is_symlink()
    ):
        raise ValueError("GHOSTCAP_EFFECT_DB_PATH must be an absolute, non-symlink path")
    database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if database_path.parent.is_symlink():
        raise ValueError("GHOSTCAP_EFFECT_DB_PATH parent must not be a symlink")
    if os.name == "posix":
        os.chmod(database_path.parent, 0o700)
    connection = sqlite3.connect(raw_path, timeout=10.0)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        SQLiteTransactionalEffectStore.install_schema(connection)
        connection.executescript(SQLITE_EXTERNAL_EFFECT_OUTBOX_DDL)
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                tenant_id TEXT NOT NULL,
                order_id TEXT NOT NULL,
                payment_id TEXT,
                remaining_cents INTEGER NOT NULL CHECK (remaining_cents >= 0),
                status TEXT NOT NULL CHECK (status IN ('authorized', 'refunded')),
                pending_refund_id TEXT,
                provider_refund_id TEXT,
                last_refund_error_code TEXT,
                PRIMARY KEY (tenant_id, order_id)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS ghostcap_razorpay_refund_finalizations (
                outbox_id TEXT PRIMARY KEY,
                terminal_status TEXT NOT NULL CHECK (terminal_status IN ('SUCCEEDED', 'FAILED')),
                finalized_at REAL NOT NULL
            )
            """
        )
        connection.commit()
    finally:
        connection.close()
    if os.name == "posix" and database_path.exists():
        os.chmod(database_path, 0o600)


def create_app(*, database_path: str, webhook_secret: str) -> FastAPI:
    """Create a webhook-only app backed by a durable SQLite file."""
    if type(webhook_secret) is not str or len(webhook_secret.encode("utf-8")) < 32:
        raise ValueError("GHOSTCAP_RAZORPAY_WEBHOOK_SECRET must be at least 32 bytes")
    path = Path(database_path)
    _initialize_staging_database(path)
    handler = RazorpayRefundWebhookHandler(
        database_path=str(path),
        webhook_secret=webhook_secret,
    )
    app = FastAPI(title="GHOSTCAP Razorpay Webhook Staging", docs_url=None, redoc_url=None)
    app.state.webhook_handler = handler
    app.state.database_path = str(path)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        connection = sqlite3.connect(app.state.database_path, timeout=1.0)
        try:
            connection.execute("SELECT 1").fetchone()
        finally:
            connection.close()
        return {"status": "ok"}

    @app.post("/webhooks/razorpay")
    async def receive_razorpay_webhook(request: Request) -> dict[str, Any]:
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise HTTPException(status_code=415, detail="application/json required")
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > handler.max_body_bytes:
                    raise HTTPException(status_code=413, detail="request too large")
            except ValueError:
                raise HTTPException(status_code=400, detail="invalid content length") from None

        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > handler.max_body_bytes:
                raise HTTPException(status_code=413, detail="request too large")

            raw.extend(chunk)

        try:
            result = await run_in_threadpool(
                handler.handle,
                raw_body=bytes(raw),
                signature=request.headers.get("x-razorpay-signature", ""),
                event_id=request.headers.get("x-razorpay-event-id", ""),
            )
        except RazorpayWebhookSignatureError:
            raise HTTPException(status_code=401, detail="invalid webhook signature") from None
        except RazorpayWebhookEventIdConflict:
            raise HTTPException(status_code=409, detail="webhook event ID conflict") from None
        except RazorpayWebhookRequestError:
            raise HTTPException(status_code=400, detail="invalid webhook request") from None
        except Exception:
            raise HTTPException(status_code=503, detail="webhook processing unavailable") from None
        return {
            "status": result.outcome.lower(),
            "duplicate": result.duplicate,
            "event": result.event_type,
        }

    return app


def build_app_from_environment() -> FastAPI:
    os.umask(0o077)
    database_path = os.getenv("GHOSTCAP_EFFECT_DB_PATH", "")
    webhook_secret = os.getenv("GHOSTCAP_RAZORPAY_WEBHOOK_SECRET", "")
    if not database_path:
        raise RuntimeError("GHOSTCAP_EFFECT_DB_PATH is required")
    if not webhook_secret:
        raise RuntimeError("GHOSTCAP_RAZORPAY_WEBHOOK_SECRET is required")
    return create_app(database_path=database_path, webhook_secret=webhook_secret)


# Render imports this object after supplying the generated environment secret.
app = build_app_from_environment()
