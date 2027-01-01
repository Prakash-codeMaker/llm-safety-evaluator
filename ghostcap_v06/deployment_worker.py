"""Separate Razorpay outbox worker for the reference GHOSTCAP order service."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Mapping

from .external_effects import ExternalEffectWorker, ProviderExecutionResult, ProviderLookupResult, SQLiteExternalEffectOutbox
from .razorpay import RazorpayRefundProvider


_FINALIZATION_DDL = """
CREATE TABLE IF NOT EXISTS ghostcap_razorpay_refund_finalizations (
    outbox_id TEXT PRIMARY KEY,
    terminal_status TEXT NOT NULL CHECK (terminal_status IN ('SUCCEEDED', 'FAILED')),
    finalized_at REAL NOT NULL
)
"""


def _read_secret_file(environment_name: str) -> str:
    value = os.getenv(environment_name)
    if not value:
        raise RuntimeError(f"required environment variable {environment_name} is not configured")
    path = Path(value)
    if not path.is_file() or path.stat().st_size > 8192:
        raise RuntimeError(f"{environment_name} must point to an existing secret file of at most 8 KiB")
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise RuntimeError(f"{environment_name} permissions must be 0400 or 0600")
    try:
        secret = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        raise RuntimeError(f"cannot read {environment_name}") from None
    if not secret:
        raise RuntimeError(f"{environment_name} secret file is empty")
    return secret


class ReferenceRazorpayRefundWorker:
    """Dispatch, reconcile and idempotently finalize reference order refunds."""

    def __init__(
        self,
        *,
        database_path: str,
        providers: Mapping[str, Any],
        worker_id: str | None = None,
        retry_delay_seconds: float = 5,
        reconciliation_delay_seconds: float = 10,
        batch_size: int = 25,
    ) -> None:
        if type(database_path) is not str or not database_path:
            raise ValueError("database_path is required")
        if type(batch_size) is not int or not 1 <= batch_size <= 100:
            raise ValueError("batch_size must be between 1 and 100")
        self.database_path = database_path
        self.batch_size = batch_size
        self.outbox = SQLiteExternalEffectOutbox(database_path)
        self.worker = ExternalEffectWorker(
            outbox=self.outbox,
            worker_id=worker_id or ("razorpay-worker-" + uuid.uuid4().hex),
            providers=providers,
            retry_delay_seconds=retry_delay_seconds,
            reconciliation_delay_seconds=reconciliation_delay_seconds,
        )
        connection = self._connect()
        try:
            connection.executescript(_FINALIZATION_DDL)
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path,
            timeout=10.0,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    def _finalize_terminal_records(self) -> dict[str, int]:
        counts = {"succeeded": 0, "failed": 0, "already_finalized": 0}
        connection = self._connect()
        try:
            rows = connection.execute(
                """
                SELECT e.outbox_id, e.tenant_id, e.payload_json, e.status,
                       e.provider_reference, e.provider_response_json,
                       e.last_error_code
                  FROM ghostcap_external_effect_outbox AS e
                  LEFT JOIN ghostcap_razorpay_refund_finalizations AS f
                    ON f.outbox_id = e.outbox_id
                 WHERE e.provider = 'razorpay'
                   AND e.operation = 'normal_refund'
                   AND e.status IN ('SUCCEEDED', 'FAILED')
                   AND f.outbox_id IS NULL
                 ORDER BY e.created_at, e.outbox_id
                 LIMIT ?
                """,
                (self.batch_size,),
            ).fetchall()
            for record in rows:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    existing = connection.execute(
                        "SELECT terminal_status FROM ghostcap_razorpay_refund_finalizations WHERE outbox_id = ?",
                        (record["outbox_id"],),
                    ).fetchone()
                    if existing is not None:
                        connection.commit()
                        counts["already_finalized"] += 1
                        continue

                    payload = json.loads(record["payload_json"])
                    if type(payload) is not dict:
                        raise ValueError("provider outbox payload is invalid")
                    order_id = payload.get("order_id")
                    payment_id = payload.get("payment_id")
                    amount = payload.get("amount")
                    if (
                        type(order_id) is not str
                        or not order_id
                        or type(payment_id) is not str
                        or not payment_id
                        or type(amount) is not int
                        or amount <= 0
                    ):
                        raise ValueError("provider outbox payload does not identify an order refund")

                    order = connection.execute(
                        """
                        SELECT payment_id, remaining_cents, status,
                               pending_refund_id, provider_refund_id
                          FROM orders
                         WHERE tenant_id = ? AND order_id = ?
                        """,
                        (record["tenant_id"], order_id),
                    ).fetchone()
                    if order is None or order["payment_id"] != payment_id:
                        raise RuntimeError("provider refund no longer matches its authoritative order")

                    if record["status"] == "SUCCEEDED":
                        if not record["provider_reference"]:
                            raise RuntimeError("successful provider effect has no refund reference")
                        response = json.loads(record["provider_response_json"] or "{}")
                        if (
                            type(response) is not dict
                            or response.get("id") != record["provider_reference"]
                            or response.get("payment_id") != payment_id
                            or type(response.get("amount")) is not int
                            or response.get("amount") != amount
                            or response.get("receipt") != record["outbox_id"]
                            or response.get("currency") != "INR"
                            or response.get("status") != "processed"
                        ):
                            raise RuntimeError("successful provider receipt does not match the order refund")
                        if order["status"] == "refunded" and order["provider_refund_id"] == record["provider_reference"]:
                            pass
                        elif (
                            order["status"] == "authorized"
                            and order["pending_refund_id"] == record["outbox_id"]
                            and order["remaining_cents"] >= amount
                        ):
                            updated = connection.execute(
                                """
                                UPDATE orders
                                   SET remaining_cents = remaining_cents - ?,
                                       status = CASE
                                           WHEN remaining_cents = ? THEN 'refunded'
                                           ELSE 'authorized'
                                       END,
                                       pending_refund_id = NULL,
                                       provider_refund_id = ?,
                                       last_refund_error_code = NULL
                                 WHERE tenant_id = ?
                                   AND order_id = ?
                                   AND status = 'authorized'
                                   AND pending_refund_id = ?
                                   AND remaining_cents >= ?
                                """,
                                (
                                    amount,
                                    amount,
                                    record["provider_reference"],
                                    record["tenant_id"],
                                    order_id,
                                    record["outbox_id"],
                                    amount,
                                ),
                            )
                            if updated.rowcount != 1:
                                raise RuntimeError("order changed while finalizing the provider refund")
                        else:
                            raise RuntimeError("order is not waiting for this provider refund")
                        terminal_status = "SUCCEEDED"
                        counts["succeeded"] += 1
                    else:
                        if (
                            order["status"] == "authorized"
                            and order["pending_refund_id"] == record["outbox_id"]
                        ):
                            connection.execute(
                                """
                                UPDATE orders
                                   SET pending_refund_id = NULL,
                                       last_refund_error_code = ?
                                 WHERE tenant_id = ?
                                   AND order_id = ?
                                   AND status = 'authorized'
                                   AND pending_refund_id = ?
                                """,
                                (
                                    record["last_error_code"] or "provider_refund_failed",
                                    record["tenant_id"],
                                    order_id,
                                    record["outbox_id"],
                                ),
                            )
                        elif order["status"] == "refunded":
                            raise RuntimeError("provider reported failure after the order was finalized")
                        terminal_status = "FAILED"
                        counts["failed"] += 1

                    connection.execute(
                        """
                        INSERT INTO ghostcap_razorpay_refund_finalizations
                            (outbox_id, terminal_status, finalized_at)
                        VALUES (?, ?, ?)
                        """,
                        (record["outbox_id"], terminal_status, time.time()),
                    )
                    connection.commit()
                except BaseException:
                    if connection.in_transaction:
                        connection.rollback()
                    raise
            return counts
        finally:
            connection.close()

    def run_once(self) -> dict[str, Any]:
        reconciled = self.worker.reconcile_batch(limit=self.batch_size)
        dispatched = self.worker.dispatch_batch(limit=self.batch_size)
        finalized = self._finalize_terminal_records()
        return {
            "reconciled": reconciled,
            "dispatched": dispatched,
            "finalized": finalized,
        }


def build_worker_from_environment() -> ReferenceRazorpayRefundWorker:
    os.umask(0o077)
    database_path = os.getenv("GHOSTCAP_EFFECT_DB_PATH")
    if not database_path:
        raise RuntimeError("GHOSTCAP_EFFECT_DB_PATH is required")
    key_id = _read_secret_file("GHOSTCAP_RAZORPAY_KEY_ID_FILE")
    key_secret = _read_secret_file("GHOSTCAP_RAZORPAY_KEY_SECRET_FILE")
    provider = RazorpayRefundProvider(
        key_id=key_id,
        key_secret=key_secret,
        base_url=os.getenv("GHOSTCAP_RAZORPAY_BASE_URL", "https://api.razorpay.com"),
        timeout_seconds=float(os.getenv("GHOSTCAP_RAZORPAY_TIMEOUT_SECONDS", "10")),
        max_lookup_pages=int(os.getenv("GHOSTCAP_RAZORPAY_MAX_LOOKUP_PAGES", "100")),
    )
    return ReferenceRazorpayRefundWorker(
        database_path=database_path,
        providers={"razorpay": provider},
        worker_id=os.getenv("GHOSTCAP_RAZORPAY_WORKER_ID") or None,
        retry_delay_seconds=float(os.getenv("GHOSTCAP_RAZORPAY_RETRY_DELAY_SECONDS", "10")),
        reconciliation_delay_seconds=float(os.getenv("GHOSTCAP_RAZORPAY_RECONCILIATION_DELAY_SECONDS", "30")),
        batch_size=int(os.getenv("GHOSTCAP_RAZORPAY_BATCH_SIZE", "25")),
    )


def main() -> int:
    try:
        worker = build_worker_from_environment()
        poll_seconds = float(os.getenv("GHOSTCAP_RAZORPAY_WORKER_POLL_SECONDS", "10"))
        if not 0.2 <= poll_seconds <= 300:
            raise ValueError("GHOSTCAP_RAZORPAY_WORKER_POLL_SECONDS must be between 0.2 and 300")
    except Exception as exc:
        print(f"ghostcap-razorpay-worker: startup failed ({type(exc).__name__})", file=sys.stderr)
        return 2

    while True:
        try:
            print(json.dumps(worker.run_once(), sort_keys=True), flush=True)
        except Exception as exc:
            print(f"ghostcap-razorpay-worker: batch failed ({type(exc).__name__})", file=sys.stderr, flush=True)
        time.sleep(poll_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
