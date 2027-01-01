import hashlib
import hmac
import json
import os
import sqlite3
import tempfile
import unittest
import importlib
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient


class RazorpayWebhookStagingServiceTests(unittest.TestCase):
    SECRET = "staging-webhook-secret-value-32-bytes-min"

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = str(Path(self.temp_dir.name) / "persistent" / "orders.sqlite3")
        with patch.dict(
            os.environ,
            {
                "GHOSTCAP_EFFECT_DB_PATH": self.database_path,
                "GHOSTCAP_RAZORPAY_WEBHOOK_SECRET": self.SECRET,
            },
        ):
            import ghostcap_v06.razorpay_webhook_service as service_module
            self.service_module = importlib.reload(service_module)
        self.app = self.service_module.app
        self.client = TestClient(self.app)

    def tearDown(self):
        self.temp_dir.cleanup()

    def _signed(self, event: dict, event_id: str = "evt_STAGE000001"):
        raw = json.dumps(event, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(self.SECRET.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        return self.client.post(
            "/webhooks/razorpay",
            content=raw,
            headers={
                "content-type": "application/json",
                "x-razorpay-signature": signature,
                "x-razorpay-event-id": event_id,
            },
        )

    def test_health_check_uses_initialized_persistent_database(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertTrue(Path(self.database_path).is_file())

    def test_invalid_signature_is_rejected_without_inbox_write(self):
        raw = b'{"entity":"event","event":"payment.captured"}'
        response = self.client.post(
            "/webhooks/razorpay",
            content=raw,
            headers={
                "content-type": "application/json",
                "x-razorpay-signature": "0" * 64,
                "x-razorpay-event-id": "evt_BADSIGNATURE",
            },
        )
        self.assertEqual(response.status_code, 401)
        connection = sqlite3.connect(self.database_path)
        try:
            count = connection.execute(
                "SELECT COUNT(*) FROM ghostcap_razorpay_webhook_events"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 0)

    def test_signed_unsupported_event_is_acknowledged_and_deduplicated(self):
        event = {"entity": "event", "event": "payment.captured", "payload": {}}
        first = self._signed(event, "evt_STAGEIGNORE01")
        second = self._signed(event, "evt_STAGEIGNORE01")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["status"], "ignored")
        self.assertFalse(first.json()["duplicate"])
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json()["duplicate"])

    def test_signed_refund_without_authoritative_outbox_is_durably_quarantined(self):
        event = {
            "entity": "event",
            "event": "refund.processed",
            "payload": {
                "refund": {
                    "entity": {
                        "entity": "refund",
                        "id": "rfnd_STAGE0001",
                        "payment_id": "pay_STAGE0001",
                        "amount": 100,
                        "receipt": "outbox-not-present",
                        "currency": "INR",
                        "status": "processed",
                    }
                }
            },
        }
        response = self._signed(event, "evt_STAGEQUARANTINE1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "quarantined")
        connection = sqlite3.connect(self.database_path)
        try:
            row = connection.execute(
                "SELECT outcome, reason_code FROM ghostcap_razorpay_webhook_events WHERE event_id = ?",
                ("evt_STAGEQUARANTINE1",),
            ).fetchone()
            orders = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(row[0], "QUARANTINED")
        self.assertEqual(orders, 0)

    def test_invalid_content_type_is_rejected(self):
        response = self.client.post(
            "/webhooks/razorpay",
            content=b"{}",
            headers={"content-type": "text/plain"},
        )
        self.assertEqual(response.status_code, 415)


if __name__ == "__main__":
    unittest.main()
