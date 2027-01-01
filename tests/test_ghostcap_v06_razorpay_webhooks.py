"""Deterministic tests for signed, deduplicated Razorpay refund webhooks."""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ghostcap_v06.context_attestation import canonical_json
from ghostcap_v06.external_effects import (
    SQLITE_EXTERNAL_EFFECT_OUTBOX_DDL,
    ProviderExecutionResult,
    ProviderLookupResult,
)
from ghostcap_v06.deployment_worker import ReferenceRazorpayRefundWorker
from ghostcap_v06.razorpay_webhooks import (
    RazorpayRefundWebhookHandler,
    RazorpayWebhookEventIdConflict,
    RazorpayWebhookRequestError,
    RazorpayWebhookSignatureError,
)


class RazorpayRefundWebhookHandlerTests(unittest.TestCase):
    SECRET = b"test-only-webhook-secret"
    EVENT_ID = "evt_TEST000001"
    OUTBOX_ID = "refund-outbox-0001"
    REFUND_ID = "rfnd_TEST000001"
    PAYMENT_ID = "pay_TEST000001"
    AMOUNT = 2500

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ghostcap-rzp-webhook-")
        self.database = str(Path(self.temp.name) / "orders.sqlite3")
        self.connection = sqlite3.connect(self.database)
        self.connection.executescript(SQLITE_EXTERNAL_EFFECT_OUTBOX_DDL)
        self.connection.execute(
            """
            CREATE TABLE orders (
                tenant_id TEXT NOT NULL,
                order_id TEXT NOT NULL,
                payment_id TEXT,
                remaining_cents INTEGER NOT NULL,
                status TEXT NOT NULL,
                pending_refund_id TEXT,
                provider_refund_id TEXT,
                last_refund_error_code TEXT,
                PRIMARY KEY (tenant_id, order_id)
            )
            """
        )
        self.payload = {
            "payment_id": self.PAYMENT_ID,
            "amount": self.AMOUNT,
            "order_id": "ORD-0001",
        }
        payload_bytes = canonical_json(self.payload)
        self.connection.execute(
            """
            INSERT INTO orders
                (tenant_id, order_id, payment_id, remaining_cents, status, pending_refund_id)
            VALUES ('tenant-1', 'ORD-0001', ?, 10000, 'authorized', ?)
            """,
            (self.PAYMENT_ID, self.OUTBOX_ID),
        )
        self.connection.execute(
            """
            INSERT INTO ghostcap_external_effect_outbox (
                outbox_id, tenant_id, run_id, principal_id, call_id, tool,
                provider, operation, idempotency_key_sha256, payload_json,
                payload_sha256, status, attempt_count, next_attempt_at,
                created_at, updated_at
            ) VALUES (?, 'tenant-1', 'run-1', 'support-agent', 'call-1',
                      'issue_refund', 'razorpay', 'normal_refund', ?, ?, ?,
                      'PENDING', 0, 0, 1, 1)
            """,
            (
                self.OUTBOX_ID,
                hashlib.sha256(self.OUTBOX_ID.encode()).hexdigest(),
                payload_bytes.decode("utf-8"),
                hashlib.sha256(payload_bytes).hexdigest(),
            ),
        )
        self.connection.commit()
        self.connection.close()
        self.handler = RazorpayRefundWebhookHandler(
            database_path=self.database,
            webhook_secret=self.SECRET,
        )

    def tearDown(self):
        self.temp.cleanup()

    def event_body(
        self,
        event_type="refund.processed",
        *,
        refund_id=None,
        payment_id=None,
        amount=None,
        receipt=None,
        status=None,
        currency="INR",
    ):
        expected_status = "processed" if event_type == "refund.processed" else "failed"
        refund = {
            "id": refund_id or self.REFUND_ID,
            "entity": "refund",
            "payment_id": payment_id or self.PAYMENT_ID,
            "amount": self.AMOUNT if amount is None else amount,
            "receipt": self.OUTBOX_ID if receipt is None else receipt,
            "status": status or expected_status,
            "currency": currency,
        }
        return {
            "entity": "event",
            "event": event_type,
            "contains": ["refund", "payment"],
            "payload": {"refund": {"entity": refund}},
        }

    def signed(self, body, *, event_id=None, raw_body=None):
        raw = raw_body if raw_body is not None else json.dumps(
            body, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        signature = hmac.new(self.SECRET, raw, hashlib.sha256).hexdigest()
        return self.handler.handle(
            raw_body=raw,
            signature=signature,
            event_id=event_id or self.EVENT_ID,
        )

    def order(self):
        connection = sqlite3.connect(self.database)
        try:
            return connection.execute(
                """
                SELECT remaining_cents, status, pending_refund_id,
                       provider_refund_id, last_refund_error_code
                  FROM orders WHERE tenant_id = 'tenant-1' AND order_id = 'ORD-0001'
                """
            ).fetchone()
        finally:
            connection.close()

    def outbox(self):
        connection = sqlite3.connect(self.database)
        try:
            return connection.execute(
                """
                SELECT status, provider_reference, provider_response_json,
                       lease_owner, lease_until, last_error_code
                  FROM ghostcap_external_effect_outbox WHERE outbox_id = ?
                """,
                (self.OUTBOX_ID,),
            ).fetchone()
        finally:
            connection.close()

    def test_processed_event_atomically_finalizes_order_outbox_and_event_ledger(self):
        result = self.signed(self.event_body())
        self.assertEqual(result.outcome, "APPLIED")
        self.assertFalse(result.duplicate)
        self.assertEqual(self.order(), (7500, "authorized", None, self.REFUND_ID, None))
        outbox = self.outbox()
        self.assertEqual(outbox[0], "SUCCEEDED")
        self.assertEqual(outbox[1], self.REFUND_ID)
        self.assertIsNone(outbox[3])
        self.assertIsNone(outbox[4])
        self.assertEqual(json.loads(outbox[2])["receipt"], self.OUTBOX_ID)

        connection = sqlite3.connect(self.database)
        try:
            self.assertEqual(
                connection.execute(
                    "SELECT terminal_status FROM ghostcap_razorpay_refund_finalizations WHERE outbox_id = ?",
                    (self.OUTBOX_ID,),
                ).fetchone()[0],
                "SUCCEEDED",
            )
            self.assertEqual(
                connection.execute(
                    "SELECT outcome FROM ghostcap_razorpay_webhook_events WHERE event_id = ?",
                    (self.EVENT_ID,),
                ).fetchone()[0],
                "APPLIED",
            )
        finally:
            connection.close()

    def test_full_refund_marks_order_refunded_only_when_remaining_reaches_zero(self):
        payload = {**self.payload, "amount": 10000}
        payload_bytes = canonical_json(payload)
        connection = sqlite3.connect(self.database)
        try:
            connection.execute(
                "UPDATE orders SET remaining_cents = 10000 WHERE tenant_id = 'tenant-1' AND order_id = 'ORD-0001'"
            )
            connection.execute(
                "UPDATE ghostcap_external_effect_outbox SET payload_json = ?, payload_sha256 = ? WHERE outbox_id = ?",
                (
                    payload_bytes.decode("utf-8"),
                    hashlib.sha256(payload_bytes).hexdigest(),
                    self.OUTBOX_ID,
                ),
            )
            connection.commit()
        finally:
            connection.close()
        result = self.signed(self.event_body(amount=10000))
        self.assertEqual(result.outcome, "APPLIED")
        self.assertEqual(self.order(), (0, "refunded", None, self.REFUND_ID, None))

    def test_same_event_id_and_same_raw_payload_is_deduplicated(self):
        body = self.event_body()
        first = self.signed(body)
        second = self.signed(body)
        self.assertEqual(first.outcome, "APPLIED")
        self.assertTrue(second.duplicate)
        self.assertEqual(second.outcome, "APPLIED")
        self.assertEqual(self.order(), (7500, "authorized", None, self.REFUND_ID, None))

    def test_distinct_delivery_ids_for_same_processed_refund_do_not_double_debit(self):
        body = self.event_body()
        self.assertEqual(self.signed(body, event_id="evt_TEST000001").outcome, "APPLIED")
        result = self.signed(body, event_id="evt_TEST000002")
        self.assertEqual(result.outcome, "APPLIED")
        self.assertEqual(self.order(), (7500, "authorized", None, self.REFUND_ID, None))

    def test_two_partial_refunds_then_old_webhook_redelivery_do_not_double_debit(self):
        first = self.signed(self.event_body(), event_id="evt_PARTIAL0001")
        self.assertEqual(first.outcome, "APPLIED")
        self.assertEqual(self.order(), (7500, "authorized", None, self.REFUND_ID, None))

        second_outbox_id = "refund-outbox-0002"
        second_refund_id = "rfnd_SECOND0001"
        second_payload = {
            "payment_id": self.PAYMENT_ID,
            "amount": 7500,
            "order_id": "ORD-0001",
        }
        second_payload_bytes = canonical_json(second_payload)
        connection = sqlite3.connect(self.database)
        try:
            connection.execute(
                """
                INSERT INTO ghostcap_external_effect_outbox (
                    outbox_id, tenant_id, run_id, principal_id, call_id, tool,
                    provider, operation, idempotency_key_sha256, payload_json,
                    payload_sha256, status, attempt_count, next_attempt_at,
                    created_at, updated_at
                ) VALUES (?, 'tenant-1', 'run-2', 'support-agent', 'call-2',
                          'issue_refund', 'razorpay', 'normal_refund', ?, ?, ?,
                          'PENDING', 0, 0, 2, 2)
                """,
                (
                    second_outbox_id,
                    hashlib.sha256(second_outbox_id.encode()).hexdigest(),
                    second_payload_bytes.decode("utf-8"),
                    hashlib.sha256(second_payload_bytes).hexdigest(),
                ),
            )
            connection.execute(
                """
                UPDATE orders
                   SET pending_refund_id = ?
                 WHERE tenant_id = 'tenant-1' AND order_id = 'ORD-0001'
                   AND status = 'authorized' AND pending_refund_id IS NULL
                """,
                (second_outbox_id,),
            )
            connection.commit()
        finally:
            connection.close()

        second_event = self.event_body(
            refund_id=second_refund_id,
            amount=7500,
            receipt=second_outbox_id,
        )
        self.assertEqual(
            self.signed(second_event, event_id="evt_PARTIAL0002").outcome,
            "APPLIED",
        )
        self.assertEqual(self.order(), (0, "refunded", None, second_refund_id, None))

        # A newly delivered event ID for the already finalized first refund
        # must not re-apply its old 2,500-cent debit or replace refund #2.
        old_redelivery = self.signed(
            self.event_body(),
            event_id="evt_PARTIAL0001_RETRY",
        )
        self.assertEqual(old_redelivery.outcome, "APPLIED")
        self.assertEqual(self.order(), (0, "refunded", None, second_refund_id, None))

    def test_failed_event_releases_pending_marker_without_debit(self):
        result = self.signed(self.event_body("refund.failed"))
        self.assertEqual(result.outcome, "APPLIED")
        self.assertEqual(
            self.order(),
            (10000, "authorized", None, None, "provider_confirmed_failure"),
        )
        self.assertEqual(self.outbox()[0:2], ("FAILED", self.REFUND_ID))

    def test_contradictory_terminal_event_is_quarantined_without_regressing_order(self):
        self.assertEqual(self.signed(self.event_body()).outcome, "APPLIED")
        result = self.signed(self.event_body("refund.failed"), event_id="evt_TEST000002")
        self.assertEqual(result.outcome, "QUARANTINED")
        self.assertEqual(self.order(), (7500, "authorized", None, self.REFUND_ID, None))
        connection = sqlite3.connect(self.database)
        try:
            reason = connection.execute(
                "SELECT reason_code FROM ghostcap_razorpay_webhook_events WHERE event_id = ?",
                ("evt_TEST000002",),
            ).fetchone()[0]
            self.assertEqual(reason, "contradictory_terminal_provider_event")
        finally:
            connection.close()

    def test_wrong_payment_or_amount_is_quarantined_without_order_mutation(self):
        result = self.signed(
            self.event_body(payment_id="pay_DIFFERENT0001"),
            event_id="evt_TEST000002",
        )
        self.assertEqual(result.outcome, "QUARANTINED")
        self.assertEqual(self.order(), (10000, "authorized", self.OUTBOX_ID, None, None))

    def test_unknown_receipt_is_quarantined_without_order_mutation(self):
        result = self.signed(
            self.event_body(receipt="refund-outbox-not-found"),
            event_id="evt_TEST000002",
        )
        self.assertEqual(result.outcome, "QUARANTINED")
        self.assertEqual(self.order(), (10000, "authorized", self.OUTBOX_ID, None, None))

    def test_authoritative_order_payment_id_must_still_match_outbox(self):
        connection = sqlite3.connect(self.database)
        try:
            connection.execute(
                "UPDATE orders SET payment_id = 'pay_CHANGED00001' WHERE tenant_id = 'tenant-1' AND order_id = 'ORD-0001'"
            )
            connection.commit()
        finally:
            connection.close()
        result = self.signed(
            self.event_body(),
            event_id="evt_ORDERPAYMENT1",
        )
        self.assertEqual(result.outcome, "QUARANTINED")
        self.assertEqual(
            self.order(),
            (10000, "authorized", self.OUTBOX_ID, None, None),
        )

    def test_existing_provider_refund_reference_must_match_webhook_refund_id(self):
        connection = sqlite3.connect(self.database)
        try:
            connection.execute(
                "UPDATE ghostcap_external_effect_outbox SET provider_reference = 'rfnd_OTHER0001' WHERE outbox_id = ?",
                (self.OUTBOX_ID,),
            )
            connection.commit()
        finally:
            connection.close()
        result = self.signed(
            self.event_body(),
            event_id="evt_PROVIDERREF1",
        )
        self.assertEqual(result.outcome, "QUARANTINED")
        self.assertEqual(
            self.order(),
            (10000, "authorized", self.OUTBOX_ID, None, None),
        )

    def test_unsupported_currency_is_quarantined_without_order_mutation(self):
        result = self.signed(
            self.event_body(currency="USD"),
            event_id="evt_TEST000002",
        )
        self.assertEqual(result.outcome, "QUARANTINED")
        self.assertEqual(self.order(), (10000, "authorized", self.OUTBOX_ID, None, None))

    def test_boolean_amount_is_rejected_as_malformed_not_integer_minor_units(self):
        body = self.event_body(amount=True)
        raw = json.dumps(body, separators=(",", ":")).encode()
        signature = hmac.new(self.SECRET, raw, hashlib.sha256).hexdigest()
        with self.assertRaises(RazorpayWebhookRequestError):
            self.handler.handle(raw_body=raw, signature=signature, event_id=self.EVENT_ID)
        self.assertEqual(self.order(), (10000, "authorized", self.OUTBOX_ID, None, None))

    def test_invalid_signature_is_rejected_before_any_database_write(self):
        raw = json.dumps(self.event_body(), separators=(",", ":")).encode()
        with self.assertRaises(RazorpayWebhookSignatureError):
            self.handler.handle(
                raw_body=raw,
                signature="0" * 64,
                event_id=self.EVENT_ID,
            )
        connection = sqlite3.connect(self.database)
        try:
            count = connection.execute(
                "SELECT COUNT(*) FROM ghostcap_razorpay_webhook_events"
            ).fetchone()[0]
            self.assertEqual(count, 0)
        finally:
            connection.close()

    def test_previous_webhook_secret_remains_valid_during_rotation_window(self):
        body = self.event_body()
        raw = json.dumps(body, separators=(",", ":")).encode()
        previous_secret = b"previous-webhook-secret"
        handler = RazorpayRefundWebhookHandler(
            database_path=self.database,
            webhook_secret=(self.SECRET, previous_secret),
        )
        signature = hmac.new(previous_secret, raw, hashlib.sha256).hexdigest()
        result = handler.handle(
            raw_body=raw,
            signature=signature,
            event_id=self.EVENT_ID,
        )
        self.assertEqual(result.outcome, "APPLIED")

    def test_signature_is_over_exact_raw_bytes_not_reserialized_json(self):
        raw = (
            b'{ "entity" : "event", "event" : "refund.processed", '
            b'"payload" : {"refund":{"entity":{"id":"rfnd_TEST000001",'
            b'"entity":"refund","payment_id":"pay_TEST000001","amount":2500,'
            b'"receipt":"refund-outbox-0001","currency":"INR","status":"processed"}}}}'
        )
        signature = hmac.new(self.SECRET, raw, hashlib.sha256).hexdigest()
        result = self.handler.handle(
            raw_body=raw,
            signature=signature,
            event_id=self.EVENT_ID,
        )
        self.assertEqual(result.outcome, "APPLIED")

    def test_reused_event_id_with_different_signed_body_is_rejected(self):
        self.signed(self.event_body())
        raw = json.dumps(
            self.event_body(amount=self.AMOUNT - 1),
            separators=(",", ":"),
        ).encode()
        signature = hmac.new(self.SECRET, raw, hashlib.sha256).hexdigest()
        with self.assertRaises(RazorpayWebhookEventIdConflict):
            self.handler.handle(
                raw_body=raw,
                signature=signature,
                event_id=self.EVENT_ID,
            )

    def test_non_refund_event_is_acknowledged_as_ignored_and_deduplicated(self):
        body = {"entity": "event", "event": "payment.captured", "payload": {}}
        first = self.signed(body, event_id="evt_OTHER000001")
        second = self.signed(body, event_id="evt_OTHER000001")
        self.assertEqual(first.outcome, "IGNORED")
        self.assertTrue(second.duplicate)
        self.assertEqual(self.order(), (10000, "authorized", self.OUTBOX_ID, None, None))

    def test_event_status_must_match_terminal_event_name(self):
        body = self.event_body("refund.processed", status="pending")
        raw = json.dumps(body, separators=(",", ":")).encode()
        signature = hmac.new(self.SECRET, raw, hashlib.sha256).hexdigest()
        with self.assertRaises(RazorpayWebhookRequestError):
            self.handler.handle(raw_body=raw, signature=signature, event_id=self.EVENT_ID)

    def test_webhook_terminal_event_wins_over_worker_response_in_flight(self):
        handler_result = {}

        class Provider:
            def execute(_self, *, operation, payload, idempotency_key):
                handler_result["webhook"] = self.signed(self.event_body())
                return ProviderExecutionResult(
                    provider_reference=self.REFUND_ID,
                    response={
                        "id": self.REFUND_ID,
                        "payment_id": self.PAYMENT_ID,
                        "amount": self.AMOUNT,
                        "receipt": self.OUTBOX_ID,
                        "currency": "INR",
                        "status": "processed",
                    },
                    status="SUCCEEDED",
                )

            def lookup_by_idempotency_key(_self, *, operation, idempotency_key, payload):
                return ProviderLookupResult("UNKNOWN")

        worker = ReferenceRazorpayRefundWorker(
            database_path=self.database,
            providers={"razorpay": Provider()},
            worker_id="webhook-race-test-worker",
            retry_delay_seconds=0,
            reconciliation_delay_seconds=0,
        )
        report = worker.run_once()
        self.assertEqual(handler_result["webhook"].outcome, "APPLIED")
        self.assertEqual(report["dispatched"]["claimed"], 1)
        self.assertEqual(report["dispatched"]["succeeded"], 0)
        self.assertEqual(self.order(), (7500, "authorized", None, self.REFUND_ID, None))
        self.assertEqual(self.outbox()[0:2], ("SUCCEEDED", self.REFUND_ID))

    def test_body_limit_is_enforced_before_json_processing(self):
        raw = b"x" * (self.handler.max_body_bytes + 1)
        with self.assertRaises(RazorpayWebhookRequestError):
            self.handler.handle(
                raw_body=raw,
                signature="0" * 64,
                event_id=self.EVENT_ID,
            )


if __name__ == "__main__":
    unittest.main()
