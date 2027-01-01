"""Verified, idempotent Razorpay refund webhook handling for the reference service.

Signatures are checked over the exact raw request bytes before JSON parsing.
The event inbox, outbox terminal state, order finalization and finalization
ledger are committed in one SQLite transaction. Unmatched or contradictory
signed events are durably quarantined and never mutate an order.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from .context_attestation import canonical_json

_MAX_WEBHOOK_BYTES = 1024 * 1024
_EVENT_ID = re.compile(r"^[\x21-\x7e]{1,128}$")
_PAYMENT_ID = re.compile(r"^pay_[A-Za-z0-9_-]{4,128}$")
_REFUND_ID = re.compile(r"^rfnd_[A-Za-z0-9_-]{4,128}$")
_SIGNATURE = re.compile(r"^[0-9a-fA-F]{64}$")

_WEBHOOK_SCHEMA = """
CREATE TABLE IF NOT EXISTS ghostcap_razorpay_webhook_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    refund_id TEXT,
    payload_sha256 TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('APPLIED', 'QUARANTINED', 'IGNORED')),
    reason_code TEXT,
    received_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ghostcap_razorpay_webhook_events_received_idx
ON ghostcap_razorpay_webhook_events(received_at);
CREATE TABLE IF NOT EXISTS ghostcap_razorpay_refund_finalizations (
    outbox_id TEXT PRIMARY KEY,
    terminal_status TEXT NOT NULL CHECK (terminal_status IN ('SUCCEEDED', 'FAILED')),
    finalized_at REAL NOT NULL
);
"""


class RazorpayWebhookError(RuntimeError):
    """Base class for safe webhook processing errors."""


class RazorpayWebhookSignatureError(RazorpayWebhookError):
    """The webhook signature is absent or does not match the raw body."""


class RazorpayWebhookRequestError(RazorpayWebhookError):
    """The signed webhook request is malformed or exceeds configured bounds."""


class RazorpayWebhookEventIdConflict(RazorpayWebhookError):
    """A previously seen event ID was presented with different signed bytes."""


@dataclass(frozen=True)
class RazorpayWebhookResult:
    outcome: str
    duplicate: bool = False
    event_type: str = ""
    refund_id: str | None = None


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


class RazorpayRefundWebhookHandler:
    """Apply only exact, signature-verified refund terminal events.

    The webhook secret is independent from the Razorpay API key secret. Keep it
    in a secret manager or a protected file mounted only into the effect
    service. The handler never logs the secret, signature, or raw payload.
    """

    def __init__(
        self,
        *,
        database_path: str,
        webhook_secret: str | bytes | tuple[str | bytes, ...] | list[str | bytes],
        max_body_bytes: int = _MAX_WEBHOOK_BYTES,
    ) -> None:
        if type(database_path) is not str or not database_path:
            raise ValueError("database_path is required")
        if type(webhook_secret) is str:
            secrets = (webhook_secret.encode("utf-8"),)
        elif type(webhook_secret) is bytes:
            secrets = (webhook_secret,)
        elif type(webhook_secret) in (tuple, list):
            normalized = []
            for item in webhook_secret:
                if type(item) is str:
                    item = item.encode("utf-8")
                if type(item) is not bytes or not item or len(item) > 4096:
                    raise ValueError("each webhook secret must be non-empty and at most 4 KiB")
                normalized.append(item)
            secrets = tuple(normalized)
        else:
            raise TypeError("webhook_secret must be text, bytes, or a sequence of them")
        if not secrets or len(secrets) > 4:
            raise ValueError("configure between one and four webhook secrets")
        if type(max_body_bytes) is not int or not 1024 <= max_body_bytes <= _MAX_WEBHOOK_BYTES:
            raise ValueError("max_body_bytes must be between 1 KiB and 1 MiB")
        self.database_path = database_path
        self._webhook_secrets = secrets
        self.max_body_bytes = max_body_bytes
        connection = self._connect()
        try:
            connection.executescript(_WEBHOOK_SCHEMA)
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path,
            # Razorpay expects a 2xx webhook acknowledgement within five
            # seconds. Do not wait indefinitely on the shared order DB lock.
            timeout=2.0,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute("PRAGMA busy_timeout = 2000")
        return connection

    def verify_signature(self, raw_body: bytes, signature: str) -> None:
        if type(raw_body) is not bytes or len(raw_body) > self.max_body_bytes:
            raise RazorpayWebhookRequestError("webhook body is invalid or too large")
        if type(signature) is not str or not _SIGNATURE.fullmatch(signature):
            raise RazorpayWebhookSignatureError("invalid webhook signature")
        matched = False
        for secret in self._webhook_secrets:
            expected = hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
            matched = hmac.compare_digest(expected, signature.lower()) or matched
        if not matched:
            raise RazorpayWebhookSignatureError("invalid webhook signature")

    @staticmethod
    def _extract_event(body: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        if type(body) is not dict or body.get("entity") != "event":
            raise RazorpayWebhookRequestError("invalid webhook event envelope")
        event_type = body.get("event")
        if type(event_type) is not str or not event_type or len(event_type) > 128:
            raise RazorpayWebhookRequestError("invalid webhook event type")
        if event_type not in {"refund.processed", "refund.failed"}:
            return event_type, None

        payload = body.get("payload")
        refund_resource = payload.get("refund") if type(payload) is dict else None
        refund = refund_resource.get("entity") if type(refund_resource) is dict else None
        if type(refund) is not dict or refund.get("entity") != "refund":
            raise RazorpayWebhookRequestError("invalid refund event resource")
        expected_status = "processed" if event_type == "refund.processed" else "failed"
        refund_id = refund.get("id")
        payment_id = refund.get("payment_id")
        amount = refund.get("amount")
        receipt = refund.get("receipt")
        status = refund.get("status")
        currency = refund.get("currency")
        if type(currency) is not str or len(currency) != 3:
            raise RazorpayWebhookRequestError("invalid refund currency")
        if type(refund_id) is not str or not _REFUND_ID.fullmatch(refund_id):
            raise RazorpayWebhookRequestError("invalid refund ID")
        if type(payment_id) is not str or not _PAYMENT_ID.fullmatch(payment_id):
            raise RazorpayWebhookRequestError("invalid payment ID")
        if type(amount) is not int or amount <= 0:
            raise RazorpayWebhookRequestError("invalid refund amount")
        if type(receipt) is not str or not receipt or len(receipt) > 256:
            raise RazorpayWebhookRequestError("invalid refund receipt")
        if status != expected_status:
            raise RazorpayWebhookRequestError("refund event and resource status disagree")
        # The reference order service stores INR minor units only.
        if currency != "INR":
            raise RazorpayWebhookRequestError("reference refund service accepts INR refunds only")
        return event_type, {
            "id": refund_id,
            "payment_id": payment_id,
            "amount": amount,
            "receipt": receipt,
            "currency": currency,
            "status": status,
        }

    def handle(
        self,
        *,
        raw_body: bytes,
        signature: str,
        event_id: str,
    ) -> RazorpayWebhookResult:
        """Verify and transactionally apply one Razorpay webhook delivery."""
        self.verify_signature(raw_body, signature)
        if type(event_id) is not str or not _EVENT_ID.fullmatch(event_id):
            raise RazorpayWebhookRequestError("invalid Razorpay event ID")

        try:
            parsed = json.loads(
                raw_body.decode("utf-8"),
                object_pairs_hook=_reject_duplicate_json_keys,
                parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("invalid JSON constant")),
            )
        except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError):
            raise RazorpayWebhookRequestError("invalid webhook JSON") from None
        if type(parsed) is not dict:
            raise RazorpayWebhookRequestError("webhook JSON must be an object")

        event_type, refund = self._extract_event(parsed)
        payload_digest = hashlib.sha256(raw_body).hexdigest()
        refund_id = refund["id"] if refund is not None else None
        now = time.time()

        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                """
                SELECT payload_sha256, outcome, event_type, refund_id, reason_code
                  FROM ghostcap_razorpay_webhook_events
                 WHERE event_id = ?
                """,
                (event_id,),
            ).fetchone()
            if previous is not None:
                if not hmac.compare_digest(previous["payload_sha256"], payload_digest):
                    connection.rollback()
                    raise RazorpayWebhookEventIdConflict("event ID was previously bound to different payload bytes")
                connection.commit()
                return RazorpayWebhookResult(
                    outcome=previous["outcome"],
                    duplicate=True,
                    event_type=previous["event_type"],
                    refund_id=previous["refund_id"],
                )

            if refund is None:
                self._record_event(
                    connection,
                    event_id=event_id,
                    event_type=event_type,
                    refund_id=None,
                    payload_digest=payload_digest,
                    outcome="IGNORED",
                    reason_code="unsupported_event_type",
                    received_at=now,
                )
                connection.commit()
                return RazorpayWebhookResult("IGNORED", event_type=event_type)

            if refund["currency"] != "INR":
                return self._quarantine(
                    connection, event_id, event_type, refund_id,
                    payload_digest, "unsupported_refund_currency", now,
                )

            outbox = connection.execute(
                """
                SELECT outbox_id, tenant_id, payload_json, payload_sha256, status,
                       provider_reference, provider_response_json
                  FROM ghostcap_external_effect_outbox
                 WHERE outbox_id = ?
                   AND provider = 'razorpay'
                   AND operation = 'normal_refund'
                """,
                (refund["receipt"],),
            ).fetchone()
            if outbox is None:
                return self._quarantine(
                    connection, event_id, event_type, refund_id,
                    payload_digest, "outbox_receipt_not_found", now,
                )

            try:
                business_payload = json.loads(outbox["payload_json"])
                if type(business_payload) is not dict:
                    raise ValueError("payload_not_object")
                payload_digest_from_row = hashlib.sha256(
                    canonical_json(business_payload)
                ).hexdigest()
                if not hmac.compare_digest(payload_digest_from_row, outbox["payload_sha256"]):
                    raise ValueError("outbox_payload_digest_mismatch")
            except (UnicodeError, json.JSONDecodeError, TypeError, ValueError, RecursionError):
                return self._quarantine(
                    connection, event_id, event_type, refund_id,
                    payload_digest, "outbox_payload_invalid", now,
                )

            order_id = business_payload.get("order_id")
            expected_payment_id = business_payload.get("payment_id")
            expected_amount = business_payload.get("amount")
            if (
                type(order_id) is not str or not order_id
                or type(expected_payment_id) is not str
                or type(expected_amount) is not int
                or expected_amount <= 0
                or refund["payment_id"] != expected_payment_id
                or refund["amount"] != expected_amount
            ):
                return self._quarantine(
                    connection, event_id, event_type, refund_id,
                    payload_digest, "refund_does_not_match_outbox", now,
                )

            order = connection.execute(
                """
                SELECT payment_id, remaining_cents, status, pending_refund_id,
                       provider_refund_id, last_refund_error_code
                  FROM orders
                 WHERE tenant_id = ? AND order_id = ?
                """,
                (outbox["tenant_id"], order_id),
            ).fetchone()
            if order is None:
                return self._quarantine(
                    connection, event_id, event_type, refund_id,
                    payload_digest, "authoritative_order_not_found", now,
                )
            if order["payment_id"] != expected_payment_id:
                return self._quarantine(
                    connection, event_id, event_type, refund_id,
                    payload_digest, "authoritative_order_payment_id_mismatch", now,
                )
            if (
                outbox["provider_reference"] is not None
                and outbox["provider_reference"] != refund_id
            ):
                return self._quarantine(
                    connection, event_id, event_type, refund_id,
                    payload_digest, "provider_reference_mismatch", now,
                )

            terminal_status = "SUCCEEDED" if event_type == "refund.processed" else "FAILED"
            prior_finalization = connection.execute(
                "SELECT terminal_status FROM ghostcap_razorpay_refund_finalizations WHERE outbox_id = ?",
                (outbox["outbox_id"],),
            ).fetchone()
            if (
                outbox["status"] in {"SUCCEEDED", "FAILED"}
                and outbox["status"] != terminal_status
            ) or (
                prior_finalization is not None
                and prior_finalization["terminal_status"] != terminal_status
            ):
                return self._quarantine(
                    connection, event_id, event_type, refund_id,
                    payload_digest, "contradictory_terminal_provider_event", now,
                )

            if outbox["status"] in {"SUCCEEDED", "FAILED"}:
                if outbox["provider_reference"] != refund_id:
                    return self._quarantine(
                        connection, event_id, event_type, refund_id,
                        payload_digest, "terminal_refund_id_mismatch", now,
                    )

            already_finalized = (
                outbox["status"] == terminal_status
                and prior_finalization is not None
                and outbox["provider_reference"] == refund_id
            )
            if terminal_status == "SUCCEEDED":
                if already_finalized:
                    # A later partial refund may have changed the order's last
                    # provider_refund_id; the exact outbox/finalization pair is
                    # the durable idempotency record for this earlier refund.
                    pass
                elif (
                    order["status"] == "authorized"
                    and order["pending_refund_id"] == outbox["outbox_id"]
                    and type(order["remaining_cents"]) is int
                    and order["remaining_cents"] >= expected_amount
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
                         WHERE tenant_id = ? AND order_id = ?
                           AND status = 'authorized'
                           AND pending_refund_id = ?
                           AND remaining_cents >= ?
                        """,
                        (
                            expected_amount, expected_amount, refund_id,
                            outbox["tenant_id"], order_id, outbox["outbox_id"],
                            expected_amount,
                        ),
                    )
                    if updated.rowcount != 1:
                        return self._quarantine(
                            connection, event_id, event_type, refund_id,
                            payload_digest, "order_changed_during_refund_finalization", now,
                        )
                else:
                    return self._quarantine(
                        connection, event_id, event_type, refund_id,
                        payload_digest, "order_not_waiting_for_this_refund", now,
                    )
            else:
                if already_finalized:
                    pass
                elif (
                    order["status"] == "authorized"
                    and order["pending_refund_id"] == outbox["outbox_id"]
                ):
                    connection.execute(
                        """
                        UPDATE orders
                           SET pending_refund_id = NULL,
                               last_refund_error_code = 'provider_confirmed_failure'
                         WHERE tenant_id = ? AND order_id = ?
                           AND status = 'authorized'
                           AND pending_refund_id = ?
                        """,
                        (outbox["tenant_id"], order_id, outbox["outbox_id"]),
                    )
                else:
                    return self._quarantine(
                        connection, event_id, event_type, refund_id,
                        payload_digest, "order_not_waiting_for_failed_refund", now,
                    )

            normalized_response = canonical_json(refund).decode("utf-8")
            connection.execute(
                """
                UPDATE ghostcap_external_effect_outbox
                   SET status = ?,
                       lease_owner = NULL,
                       lease_until = NULL,
                       provider_reference = ?,
                       provider_response_json = ?,
                       last_error_code = ?,
                       updated_at = ?
                 WHERE outbox_id = ?
                """,
                (
                    terminal_status,
                    refund_id,
                    normalized_response,
                    "provider_confirmed_failure" if terminal_status == "FAILED" else None,
                    now,
                    outbox["outbox_id"],
                ),
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO ghostcap_razorpay_refund_finalizations
                    (outbox_id, terminal_status, finalized_at)
                VALUES (?, ?, ?)
                """,
                (outbox["outbox_id"], terminal_status, now),
            )
            self._record_event(
                connection,
                event_id=event_id,
                event_type=event_type,
                refund_id=refund_id,
                payload_digest=payload_digest,
                outcome="APPLIED",
                reason_code=None,
                received_at=now,
            )
            connection.commit()
            return RazorpayWebhookResult("APPLIED", event_type=event_type, refund_id=refund_id)
        except RazorpayWebhookEventIdConflict:
            if connection.in_transaction:
                connection.rollback()
            raise
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _record_event(
        connection: sqlite3.Connection,
        *,
        event_id: str,
        event_type: str,
        refund_id: str | None,
        payload_digest: str,
        outcome: str,
        reason_code: str | None,
        received_at: float,
    ) -> None:
        connection.execute(
            """
            INSERT INTO ghostcap_razorpay_webhook_events
                (event_id, event_type, refund_id, payload_sha256, outcome, reason_code, received_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (event_id, event_type, refund_id, payload_digest, outcome, reason_code, received_at),
        )

    def _quarantine(
        self,
        connection: sqlite3.Connection,
        event_id: str,
        event_type: str,
        refund_id: str | None,
        payload_digest: str,
        reason_code: str,
        received_at: float,
    ) -> RazorpayWebhookResult:
        self._record_event(
            connection,
            event_id=event_id,
            event_type=event_type,
            refund_id=refund_id,
            payload_digest=payload_digest,
            outcome="QUARANTINED",
            reason_code=reason_code,
            received_at=received_at,
        )
        connection.commit()
        return RazorpayWebhookResult(
            "QUARANTINED",
            event_type=event_type,
            refund_id=refund_id,
        )
