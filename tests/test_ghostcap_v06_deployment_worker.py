"""Reference worker tests: provider finality drives local order finality."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ghostcap_v06.deployment_worker import ReferenceRazorpayRefundWorker
from ghostcap_v06.external_effects import (
    SQLITE_EXTERNAL_EFFECT_OUTBOX_DDL,
    ProviderExecutionResult,
    ProviderLookupResult,
)


class FakeRazorpayProvider:
    def __init__(self, execute_result=None, lookup_result=None):
        self.execute_result = execute_result or ProviderExecutionResult(
            provider_reference="rfnd_TEST000001",
            response={
                "id": "rfnd_TEST000001",
                "payment_id": "pay_TEST000001",
                "amount": 2500,
                "currency": "INR",
                "receipt": "refund-outbox-0001",
                "status": "processed",
            },
        )
        self.lookup_result = lookup_result or ProviderLookupResult("UNKNOWN")
        self.execute_keys = []
        self.lookup_keys = []
        self.lookup_payloads = []

    def execute(self, *, operation, payload, idempotency_key):
        self.execute_keys.append(idempotency_key)
        return self.execute_result

    def lookup_by_idempotency_key(self, *, operation, idempotency_key, payload):
        self.lookup_keys.append(idempotency_key)
        self.lookup_payloads.append(payload)
        return self.lookup_result


class ReferenceRazorpayWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ghostcap-rzp-worker-")
        self.database = str(Path(self.temp.name) / "orders.sqlite3")
        self.outbox_id = "refund-outbox-0001"
        self.tenant_id = "tenant-42"
        self.order_id = "ORD-0001"
        self.payment_id = "pay_TEST000001"
        self.amount = 2500
        self.payload = {
            "payment_id": self.payment_id,
            "amount": self.amount,
            "order_id": self.order_id,
        }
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
        self.connection.execute(
            """
            INSERT INTO orders
                (tenant_id, order_id, payment_id, remaining_cents, status, pending_refund_id)
            VALUES (?, ?, ?, 10000, 'authorized', ?)
            """,
            (self.tenant_id, self.order_id, self.payment_id, self.outbox_id),
        )
        self.connection.execute(
            """
            INSERT INTO ghostcap_external_effect_outbox (
                outbox_id, tenant_id, run_id, principal_id, call_id, tool,
                provider, operation, idempotency_key_sha256, payload_json,
                payload_sha256, status, attempt_count, next_attempt_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 0, 0, 1, 1)
            """,
            (
                self.outbox_id,
                self.tenant_id,
                "run-1",
                "support-agent",
                "call-1",
                "issue_refund",
                "razorpay",
                "normal_refund",
                hashlib.sha256(self.outbox_id.encode()).hexdigest(),
                json.dumps(self.payload, sort_keys=True, separators=(",", ":")),
                hashlib.sha256(json.dumps(self.payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
            ),
        )
        self.connection.commit()
        self.connection.close()

    def tearDown(self):
        self.temp.cleanup()

    def order(self):
        connection = sqlite3.connect(self.database)
        try:
            return connection.execute(
                """
                SELECT remaining_cents, status, pending_refund_id,
                       provider_refund_id, last_refund_error_code
                  FROM orders WHERE tenant_id = ? AND order_id = ?
                """,
                (self.tenant_id, self.order_id),
            ).fetchone()
        finally:
            connection.close()

    def outbox_status(self):
        connection = sqlite3.connect(self.database)
        try:
            return connection.execute(
                "SELECT status FROM ghostcap_external_effect_outbox WHERE outbox_id = ?",
                (self.outbox_id,),
            ).fetchone()[0]
        finally:
            connection.close()

    def worker(self, provider):
        return ReferenceRazorpayRefundWorker(
            database_path=self.database,
            providers={"razorpay": provider},
            worker_id="reference-rzp-worker",
            retry_delay_seconds=0,
            reconciliation_delay_seconds=0,
            batch_size=10,
        )

    def test_provider_processed_result_finalizes_order_after_outbox_success(self):
        provider = FakeRazorpayProvider()
        worker = self.worker(provider)
        report = worker.run_once()
        self.assertEqual(report["dispatched"]["succeeded"], 1)
        self.assertEqual(report["finalized"]["succeeded"], 1)
        self.assertEqual(self.outbox_status(), "SUCCEEDED")
        self.assertEqual(
            self.order(),
            (7500, "authorized", None, "rfnd_TEST000001", None),
        )
        self.assertEqual(provider.execute_keys, [self.outbox_id])

        # A second worker pass cannot debit the order a second time.
        worker.run_once()
        self.assertEqual(self.order(), (7500, "authorized", None, "rfnd_TEST000001", None))

    def test_pending_provider_result_never_marks_order_refunded(self):
        provider = FakeRazorpayProvider(
            execute_result=ProviderExecutionResult(
                provider_reference="rfnd_TEST000001",
                response={
                    "id": "rfnd_TEST000001",
                    "payment_id": self.payment_id,
                    "amount": self.amount,
                    "currency": "INR",
                    "receipt": self.outbox_id,
                    "status": "pending",
                },
                status="PENDING",
            )
        )
        worker = self.worker(provider)
        report = worker.run_once()
        self.assertEqual(report["dispatched"]["succeeded"], 0)
        self.assertEqual(report["dispatched"]["ambiguous"], 1)
        self.assertEqual(self.outbox_status(), "NEEDS_RECONCILIATION")
        self.assertEqual(
            self.order(),
            (10000, "authorized", self.outbox_id, None, None),
        )

    def test_reconciled_provider_success_finalizes_after_pending_response(self):
        provider = FakeRazorpayProvider(
            execute_result=ProviderExecutionResult(
                provider_reference="rfnd_TEST000001",
                response={
                    "id": "rfnd_TEST000001",
                    "payment_id": self.payment_id,
                    "amount": self.amount,
                    "currency": "INR",
                    "receipt": self.outbox_id,
                    "status": "pending",
                },
                status="PENDING",
            ),
            lookup_result=ProviderLookupResult(
                "SUCCEEDED",
                provider_reference="rfnd_TEST000001",
                response={
                    "id": "rfnd_TEST000001",
                    "payment_id": self.payment_id,
                    "amount": self.amount,
                    "currency": "INR",
                    "receipt": self.outbox_id,
                    "status": "processed",
                },
            ),
        )
        worker = self.worker(provider)
        worker.run_once()
        report = worker.run_once()
        self.assertEqual(report["reconciled"]["succeeded"], 1)
        self.assertEqual(report["finalized"]["succeeded"], 1)
        self.assertEqual(self.order(), (7500, "authorized", None, "rfnd_TEST000001", None))
        self.assertEqual(provider.lookup_payloads, [self.payload])

    def test_provider_confirmed_failure_releases_pending_order_without_debit(self):
        provider = FakeRazorpayProvider(
            execute_result=ProviderExecutionResult(
                provider_reference="rfnd_TEST000001",
                response={
                    "id": "rfnd_TEST000001",
                    "payment_id": self.payment_id,
                    "amount": self.amount,
                    "currency": "INR",
                    "receipt": self.outbox_id,
                    "status": "failed",
                },
                status="FAILED",
            )
        )
        worker = self.worker(provider)
        report = worker.run_once()
        self.assertEqual(report["dispatched"]["failed"], 1)
        self.assertEqual(report["finalized"]["failed"], 1)
        self.assertEqual(self.outbox_status(), "FAILED")
        self.assertEqual(
            self.order(),
            (10000, "authorized", None, None, "provider_confirmed_failure"),
        )

    def test_finalizer_fails_closed_if_provider_receipt_differs(self):
        provider = FakeRazorpayProvider(
            execute_result=ProviderExecutionResult(
                provider_reference="rfnd_TEST000001",
                response={
                    "id": "rfnd_TEST000001",
                    "payment_id": self.payment_id,
                    "amount": self.amount,
                    "currency": "INR",
                    "receipt": "another-outbox-id",
                    "status": "processed",
                },
                status="SUCCEEDED",
            )
        )
        worker = self.worker(provider)
        with self.assertRaisesRegex(RuntimeError, "does not match the order refund"):
            worker.run_once()
        self.assertEqual(self.order(), (10000, "authorized", self.outbox_id, None, None))
        self.assertEqual(self.outbox_status(), "SUCCEEDED")

    def test_finalizer_fails_closed_if_provider_receipt_currency_differs(self):
        provider = FakeRazorpayProvider(
            execute_result=ProviderExecutionResult(
                provider_reference="rfnd_TEST000001",
                response={
                    "id": "rfnd_TEST000001",
                    "payment_id": self.payment_id,
                    "amount": self.amount,
                    "currency": "USD",
                    "receipt": self.outbox_id,
                    "status": "processed",
                },
                status="SUCCEEDED",
            )
        )
        worker = self.worker(provider)
        with self.assertRaisesRegex(RuntimeError, "does not match the order refund"):
            worker.run_once()
        self.assertEqual(self.order(), (10000, "authorized", self.outbox_id, None, None))

    def test_finalizer_fails_closed_if_provider_receipt_amount_differs(self):
        provider = FakeRazorpayProvider(
            execute_result=ProviderExecutionResult(
                provider_reference="rfnd_TEST000001",
                response={
                    "id": "rfnd_TEST000001",
                    "payment_id": self.payment_id,
                    "amount": self.amount - 1,
                    "currency": "INR",
                    "receipt": self.outbox_id,
                    "status": "processed",
                },
                status="SUCCEEDED",
            )
        )
        worker = self.worker(provider)
        with self.assertRaisesRegex(RuntimeError, "does not match the order refund"):
            worker.run_once()
        self.assertEqual(self.order(), (10000, "authorized", self.outbox_id, None, None))


if __name__ == "__main__":
    unittest.main()
