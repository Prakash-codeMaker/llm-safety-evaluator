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
from .external_effects import install_external_effect_outbox_schema
from .signing import AwsKmsEd25519Signer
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
                remaining_cents INTEGER NOT NULL CHECK (remaining_cents >= 0),
                status TEXT NOT NULL CHECK (status IN ('authorized', 'refunded')),
                PRIMARY KEY (tenant_id, order_id)
            )
            """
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
            "SELECT remaining_cents, status FROM orders WHERE tenant_id = ? AND order_id = ?",
            (identity.tenant_id, arguments["order_id"]),
        ).fetchone()
        if row is None:
            raise RuntimeError("authoritative order was not found")
        return {"remaining_cents": int(row[0]), "status": str(row[1])}

    def execute_refund(
        tx: Any,
        identity: SQLiteEffectIdentity,
        _tool: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        _validate_refund_arguments(arguments)
        amount = arguments["amount_cents"]
        row = tx.execute(
            """
            UPDATE orders
               SET remaining_cents = remaining_cents - ?,
                   status = 'refunded'
             WHERE tenant_id = ?
               AND order_id = ?
               AND status = 'authorized'
               AND remaining_cents >= ?
            RETURNING remaining_cents
            """,
            (amount, identity.tenant_id, arguments["order_id"], amount),
        ).fetchone()
        if row is None:
            raise RuntimeError("order is not refundable or has insufficient remaining value")
        return {
            "order_id": arguments["order_id"],
            "refund_cents": amount,
            "remaining_cents": int(row[0]),
            "status": "refunded",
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
        expected_remaining = before["remaining_cents"] - arguments["amount_cents"]
        if (
            after["remaining_cents"] != expected_remaining
            or after["status"] != "refunded"
            or result["remaining_cents"] != after["remaining_cents"]
        ):
            raise RuntimeError("observed order state does not match the requested refund")
        return [{
            "path": "orders.remaining_cents",
            "before": before["remaining_cents"],
            "after": after["remaining_cents"],
            "status_before": before["status"],
            "status_after": after["status"],
        }]

    service = SQLiteEffectService(
        store=store,
        operations={
            "issue_refund": SQLiteEffectOperation(
                policy_sha256=policy_sha256,
                idempotency_argument="idempotency_key",
                execute=execute_refund,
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
    return create_sqlite_effect_service_app(
        service,
        identity_resolver=identity_resolver,
    )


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
