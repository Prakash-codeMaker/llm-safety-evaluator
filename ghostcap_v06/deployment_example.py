"""Runnable reference deployment for a tenant-scoped SQLite order service.

This module is an example adapter, not a universal business integration.
Replace the sample orders schema and callbacks with operator-owned business
logic while preserving the authorization verifier, authenticated identity
resolver, transaction boundary and effect receipt verification.
"""
from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path
from typing import Any

from .oidc_identity import OIDCIdentityResolver
from .external_effects import (
    enqueue_external_effect,
    install_external_effect_outbox_schema,
)
from .signing import AwsKmsEd25519Signer
from .razorpay_webhooks import (
    RazorpayRefundWebhookHandler,
    RazorpayWebhookEventIdConflict,
    RazorpayWebhookRequestError,
    RazorpayWebhookSignatureError,
)
from .sqlite_effect_service import (
    AuthorizationWitnessReceiptVerifier,
    SQLiteEffectOperation,
    SQLiteEffectService,
    create_sqlite_effect_service_app,
)
from .sqlite_effect_store import SQLiteEffectIdentity, SQLiteTransactionalEffectStore


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"required environment variable {name} is not configured")
    return value


def _read_key_file(name: str, *, private: bool) -> bytes:
    path = Path(_required(name))
    if not path.is_file() or path.stat().st_size > 64 * 1024:
        raise RuntimeError(f"{name} must point to an existing key file of at most 64 KiB")
    if private and os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise RuntimeError(f"{name} must be readable only by its owning service account (mode 0400 or 0600)")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise RuntimeError(f"cannot read {name}: {type(exc).__name__}") from None


def _read_secret_file(name: str) -> str:
    path = Path(_required(name))
    if not path.is_file() or path.stat().st_size > 20480:
        raise RuntimeError(f"{name} must point to an existing secret file of at most 20 KiB")
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise RuntimeError(f"{name} permissions must be 0400 or 0600")
    try:
        secret = path.read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, UnicodeError):
        raise RuntimeError(f"cannot read {name}") from None
    if not secret:
        raise RuntimeError(f"{name} secret file is empty")
    return secret


def _initialize_reference_schema(database_path: Path) -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        os.chmod(database_path.parent, 0o700)
    connection = sqlite3.connect(str(database_path), timeout=10.0)
    try:
        SQLiteTransactionalEffectStore.install_schema(connection)
        install_external_effect_outbox_schema(connection)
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
        existing_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(orders)").fetchall()
        }
        for column, declaration in (
            ("payment_id", "TEXT"),
            ("pending_refund_id", "TEXT"),
            ("provider_refund_id", "TEXT"),
            ("last_refund_error_code", "TEXT"),
        ):
            if column not in existing_columns:
                connection.execute(f"ALTER TABLE orders ADD COLUMN {column} {declaration}")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS orders_tenant_payment_idx "
            "ON orders (tenant_id, payment_id) WHERE payment_id IS NOT NULL"
        )
        connection.commit()
    finally:
        connection.close()
    if os.name == "posix":
        os.chmod(database_path, 0o600)


def _validate_refund_arguments(arguments: dict[str, Any]) -> None:
    if type(arguments) is not dict or set(arguments) != {
        "order_id", "amount_cents", "idempotency_key"
    }:
        raise ValueError("refund arguments contain missing or unsupported fields")
    order_id = arguments["order_id"]
    if (
        type(order_id) is not str
        or not order_id.strip()
        or order_id != order_id.strip()
        or len(order_id) > 128
    ):
        raise ValueError("order_id must be a non-empty normalized string of at most 128 characters")
    amount = arguments["amount_cents"]
    if type(amount) is not int or not 1 <= amount <= 5000:
        raise ValueError("amount_cents must be an integer between 1 and 5000")
    idempotency_key = arguments["idempotency_key"]
    if (
        type(idempotency_key) is not str
        or not idempotency_key.strip()
        or idempotency_key != idempotency_key.strip()
        or len(idempotency_key) > 128
    ):
        raise ValueError("idempotency_key must be a non-empty normalized string of at most 128 characters")


def build_app_from_environment() -> Any:
    """Build the reference app using only mounted secret files and explicit pins."""
    os.umask(0o077)
    database_path = Path(_required("GHOSTCAP_EFFECT_DB_PATH"))
    _initialize_reference_schema(database_path)

    witness_public_key = _read_key_file(
        "GHOSTCAP_AUTH_WITNESS_PUBLIC_KEY_FILE",
        private=False,
    )
    effect_kms_key_arn = os.getenv("GHOSTCAP_EFFECT_KMS_KEY_ARN")
    if effect_kms_key_arn:
        effect_signer = AwsKmsEd25519Signer.from_default_credential_chain(
            key_arn=effect_kms_key_arn,
            region_name=os.getenv("AWS_REGION"),
        )
        effect_private_key = None
        if os.getenv("GHOSTCAP_EFFECT_KEY_ID") != effect_kms_key_arn:
            raise RuntimeError("GHOSTCAP_EFFECT_KEY_ID must exactly match GHOSTCAP_EFFECT_KMS_KEY_ARN")
    else:
        effect_signer = None
        effect_private_key = _read_key_file(
            "GHOSTCAP_EFFECT_PRIVATE_KEY_FILE",
            private=True,
        )
    verifier = AuthorizationWitnessReceiptVerifier(
        trusted_public_key=witness_public_key,
        expected_witness_id=_required("GHOSTCAP_AUTH_WITNESS_ID"),
        expected_key_id=_required("GHOSTCAP_AUTH_WITNESS_KEY_ID"),
        require_policy_validation=True,
        max_age_seconds=int(os.getenv("GHOSTCAP_AUTH_WITNESS_MAX_AGE_SECONDS", "300")),
        future_skew_seconds=int(os.getenv("GHOSTCAP_AUTH_WITNESS_FUTURE_SKEW_SECONDS", "30")),
    )
    store = SQLiteTransactionalEffectStore(
        dsn=str(database_path),
        database_id=_required("GHOSTCAP_EFFECT_DATABASE_ID"),
        issuer_id=_required("GHOSTCAP_EFFECT_ISSUER_ID"),
        key_id=_required("GHOSTCAP_EFFECT_KEY_ID"),
        private_key_pem=effect_private_key,
        signer=effect_signer,
        authorization_verifier=verifier,
        timeout_seconds=float(os.getenv("GHOSTCAP_EFFECT_SQLITE_TIMEOUT_SECONDS", "10")),
    )
    policy_sha256 = _required("GHOSTCAP_EFFECT_POLICY_SHA256")

    def state_snapshot(
        tx: Any,
        identity: SQLiteEffectIdentity,
        _tool: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        _validate_refund_arguments(arguments)
        row = tx.execute(
            """
            SELECT remaining_cents, status, payment_id, pending_refund_id,
                   provider_refund_id
              FROM orders
             WHERE tenant_id = ? AND order_id = ?
            """,
            (identity.tenant_id, arguments["order_id"]),
        ).fetchone()
        if row is None:
            raise RuntimeError("authoritative order was not found")
        return {
            "remaining_cents": int(row[0]),
            "status": str(row[1]),
            "payment_id": row[2],
            "pending_refund_id": row[3],
            "provider_refund_id": row[4],
        }

    def execute_refund_with_call_id(
        tx: Any,
        identity: SQLiteEffectIdentity,
        tool: str,
        arguments: dict[str, Any],
        call_id: str,
    ) -> dict[str, Any]:
        _validate_refund_arguments(arguments)
        amount = arguments["amount_cents"]
        row = tx.execute(
            """
            SELECT remaining_cents, status, payment_id, pending_refund_id
              FROM orders
             WHERE tenant_id = ? AND order_id = ?
            """,
            (identity.tenant_id, arguments["order_id"]),
        ).fetchone()
        if row is None:
            raise RuntimeError("authoritative order was not found")
        if (
            row[1] != "authorized"
            or row[3] is not None
            or type(row[2]) is not str
            or not row[2].startswith("pay_")
            or row[0] < amount
        ):
            raise RuntimeError("order is not eligible for a new provider refund")
        outbox_record = enqueue_external_effect(
            tx,
            identity=identity,
            call_id=call_id,
            tool=tool,
            provider="razorpay",
            operation="normal_refund",
            idempotency_key=arguments["idempotency_key"],
            payload={
                "payment_id": row[2],
                "amount": amount,
                "order_id": arguments["order_id"],
            },
        )
        updated = tx.execute(
            """
            UPDATE orders
               SET pending_refund_id = ?,
                   last_refund_error_code = NULL
             WHERE tenant_id = ?
               AND order_id = ?
               AND status = 'authorized'
               AND pending_refund_id IS NULL
               AND remaining_cents >= ?
            """,
            (
                outbox_record.outbox_id,
                identity.tenant_id,
                arguments["order_id"],
                amount,
            ),
        )
        if updated.rowcount != 1:
            raise RuntimeError("order became ineligible while queueing its provider refund")
        return {
            "order_id": arguments["order_id"],
            "payment_id": row[2],
            "refund_cents": amount,
            "outbox_id": outbox_record.outbox_id,
            "status": "refund_pending",
        }

    def observe_refund(
        _tx: Any,
        _identity: SQLiteEffectIdentity,
        _tool: str,
        arguments: dict[str, Any],
        before: dict[str, Any],
        after: dict[str, Any],
        result: dict[str, Any],
    ) -> list[dict[str, Any]]:
        _validate_refund_arguments(arguments)
        if (
            before["status"] != "authorized"
            or before["pending_refund_id"] is not None
            or after["status"] != "authorized"
            or after["pending_refund_id"] != result["outbox_id"]
            or after["payment_id"] != before["payment_id"]
            or after["remaining_cents"] != before["remaining_cents"]
            or result["payment_id"] != before["payment_id"]
        ):
            raise RuntimeError("observed order state does not match the queued provider refund")
        return [{
            "path": "orders.pending_refund_id",
            "before": before["pending_refund_id"],
            "after": after["pending_refund_id"],
            "provider": "razorpay",
            "status": "queued",
        }]

    service = SQLiteEffectService(
        store=store,
        operations={
            "issue_refund": SQLiteEffectOperation(
                policy_sha256=policy_sha256,
                idempotency_argument="idempotency_key",
                execute=None,
                execute_with_call_id=execute_refund_with_call_id,
                state_snapshot=state_snapshot,
                effect_observer=observe_refund,
            )
        },
    )
    identity_resolver = OIDCIdentityResolver(
        issuer=_required("GHOSTCAP_OIDC_ISSUER"),
        audience=_required("GHOSTCAP_OIDC_AUDIENCE"),
        jwks_url=_required("GHOSTCAP_OIDC_JWKS_URL"),
        tenant_id_claim=os.getenv("GHOSTCAP_OIDC_TENANT_CLAIM", "tenant_id"),
        run_id_claim=os.getenv("GHOSTCAP_OIDC_RUN_ID_CLAIM", "ghostcap_run_id"),
        max_token_lifetime_seconds=int(os.getenv("GHOSTCAP_OIDC_MAX_TOKEN_LIFETIME_SECONDS", "300")),
        leeway_seconds=int(os.getenv("GHOSTCAP_OIDC_LEEWAY_SECONDS", "10")),
        jwks_timeout_seconds=float(os.getenv("GHOSTCAP_OIDC_JWKS_TIMEOUT_SECONDS", "5")),
        jwks_cache_seconds=int(os.getenv("GHOSTCAP_OIDC_JWKS_CACHE_SECONDS", "300")),
    )
    webhook_secret_text = _read_secret_file("GHOSTCAP_RAZORPAY_WEBHOOK_SECRET_FILE")
    webhook_secrets = tuple(
        line for line in webhook_secret_text.splitlines() if line
    )
    if not webhook_secrets or len(webhook_secrets) > 4:
        raise RuntimeError("webhook secret file must contain one to four non-empty secret lines")
    webhook_handler = RazorpayRefundWebhookHandler(
        database_path=str(database_path),
        webhook_secret=webhook_secrets,
    )
    app = create_sqlite_effect_service_app(
        service,
        identity_resolver=identity_resolver,
    )

    # Razorpay authenticates this endpoint with its webhook signature, not an
    # OIDC bearer token. Preserve the raw body and bound reads before parsing.
    from fastapi import HTTPException, Request
    from starlette.concurrency import run_in_threadpool

    async def receive_razorpay_webhook(request):
        content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise HTTPException(status_code=415, detail="application/json required")
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > webhook_handler.max_body_bytes:
                    raise HTTPException(status_code=413, detail="request too large")
            except ValueError:
                raise HTTPException(status_code=400, detail="invalid content length") from None

        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > webhook_handler.max_body_bytes:
                raise HTTPException(status_code=413, detail="request too large")
            raw.extend(chunk)

        signature = request.headers.get("x-razorpay-signature", "")
        event_id = request.headers.get("x-razorpay-event-id", "")
        try:
            result = await run_in_threadpool(
                webhook_handler.handle,
                raw_body=bytes(raw),
                signature=signature,
                event_id=event_id,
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

    receive_razorpay_webhook.__annotations__["request"] = Request
    app.post("/webhooks/razorpay")(receive_razorpay_webhook)
    return app


# Uvicorn imports this object in the dedicated effect-service container.
app = build_app_from_environment()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        app,
        host=os.getenv("GHOSTCAP_EFFECT_HOST", "0.0.0.0"),
        port=int(os.getenv("GHOSTCAP_EFFECT_PORT", "8791")),
        log_level=os.getenv("GHOSTCAP_EFFECT_LOG_LEVEL", "info"),
    )
