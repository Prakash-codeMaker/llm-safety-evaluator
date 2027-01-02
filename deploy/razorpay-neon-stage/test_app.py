import hashlib
import hmac
import json

import pytest

import app as receiver
from fastapi.testclient import TestClient


TEST_SECRET = "local-test-secret-only"


class FakeDatabase:
    def __init__(self):
        self.events = {}


class FakeCursor:
    def __init__(self, db):
        self.db = db
        self.row = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, statement, params=None):
        sql = " ".join(statement.split())
        if sql.startswith("INSERT INTO ghostcap_razorpay_staging_events"):
            (
                event_id,
                event_type,
                refund_id,
                payment_id,
                receipt,
                amount_paise,
                currency,
                digest,
                outcome,
                reason_code,
            ) = params
            if event_id in self.db.events:
                self.row = None
            else:
                self.db.events[event_id] = {
                    "event_type": event_type,
                    "refund_id": refund_id,
                    "payment_id": payment_id,
                    "receipt": receipt,
                    "amount_paise": amount_paise,
                    "currency": currency,
                    "payload_sha256": digest,
                    "outcome": outcome,
                    "reason_code": reason_code,
                }
                self.row = (event_id,)
        elif sql.startswith("SELECT payload_sha256"):
            record = self.db.events.get(params[0])
            self.row = (record["payload_sha256"],) if record else None
        elif sql.startswith("SELECT last_success_at"):
            self.row = None
        else:
            raise AssertionError(f"Unexpected SQL statement: {sql}")

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def cursor(self):
        return FakeCursor(self.db)


def make_refund_payload(amount=500):
    return {
        "event": "refund.processed",
        "payload": {
            "refund": {
                "entity": {
                    "id": "rfnd_test_001",
                    "payment_id": "pay_test_001",
                    "receipt": "ghostcap-test-receipt",
                    "amount": amount,
                    "currency": "INR",
                }
            }
        },
    }


def signed_headers(body, event_id="evt_test_001", secret=TEST_SECRET):
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {
        "x-razorpay-signature": signature,
        "x-razorpay-event-id": event_id,
        "content-type": "application/json",
    }


def setup_client(monkeypatch):
    db = FakeDatabase()
    monkeypatch.setattr(receiver, "WEBHOOK_SECRET", TEST_SECRET)
    monkeypatch.setattr(receiver, "_ensure_schema", lambda: None)
    monkeypatch.setattr(receiver, "_db_connect", lambda: FakeConnection(db))
    return TestClient(receiver.app), db


def test_valid_signed_refund_is_quarantined_and_duplicate_is_idempotent(monkeypatch):
    client, db = setup_client(monkeypatch)
    body = json.dumps(make_refund_payload(), separators=(",", ":")).encode()

    first = client.post(
        "/webhooks/razorpay",
        content=body,
        headers=signed_headers(body),
    )
    second = client.post(
        "/webhooks/razorpay",
        content=body,
        headers=signed_headers(body),
    )

    assert first.status_code == 200
    assert first.json()["status"] == "recorded"
    assert first.json()["outcome"] == "QUARANTINED"
    assert first.json()["financial_mutations_enabled"] is False
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert len(db.events) == 1
    stored = db.events["evt_test_001"]
    assert stored["reason_code"] == "authoritative_order_binding_required"
    assert stored["amount_paise"] == 500


def test_same_event_id_with_changed_body_is_conflict(monkeypatch):
    client, db = setup_client(monkeypatch)
    original = json.dumps(make_refund_payload(500), separators=(",", ":")).encode()
    changed = json.dumps(make_refund_payload(700), separators=(",", ":")).encode()

    first = client.post(
        "/webhooks/razorpay",
        content=original,
        headers=signed_headers(original, "evt_conflict_001"),
    )
    second = client.post(
        "/webhooks/razorpay",
        content=changed,
        headers=signed_headers(changed, "evt_conflict_001"),
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["error"] == "event_id_payload_conflict"
    assert len(db.events) == 1


def test_invalid_signature_is_rejected_before_database_write(monkeypatch):
    client, db = setup_client(monkeypatch)
    body = json.dumps(make_refund_payload(), separators=(",", ":")).encode()
    headers = signed_headers(body)
    headers["x-razorpay-signature"] = "0" * 64

    response = client.post("/webhooks/razorpay", content=body, headers=headers)

    assert response.status_code == 401
    assert response.json()["error"] == "invalid_signature"
    assert db.events == {}


def test_duplicate_json_keys_are_rejected(monkeypatch):
    client, db = setup_client(monkeypatch)
    body = b'{"event":"refund.processed","event":"refund.failed"}'

    response = client.post(
        "/webhooks/razorpay",
        content=body,
        headers=signed_headers(body),
    )

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_json"
    assert db.events == {}


def test_streamed_body_limit_is_enforced(monkeypatch):
    client, db = setup_client(monkeypatch)
    body = b"x" * (receiver.MAX_BODY_BYTES + 1)

    response = client.post(
        "/webhooks/razorpay",
        content=body,
        headers=signed_headers(body),
    )

    assert response.status_code == 413
    assert response.json()["error"] == "body_too_large"
    assert db.events == {}


def test_unsupported_event_is_durably_ignored(monkeypatch):
    client, db = setup_client(monkeypatch)
    body = b'{"event":"payment.authorized"}'

    response = client.post(
        "/webhooks/razorpay",
        content=body,
        headers=signed_headers(body, "evt_unsupported_001"),
    )

    assert response.status_code == 200
    assert response.json()["outcome"] == "IGNORED"
    assert db.events["evt_unsupported_001"]["reason_code"] == "unsupported_event_type"



def test_read_only_api_polling_is_opt_in_and_requires_test_credentials(monkeypatch):
    monkeypatch.delenv("RAZORPAY_API_POLLING_DISABLED", raising=False)
    monkeypatch.delenv("RAZORPAY_API_KEY_ID", raising=False)
    monkeypatch.delenv("RAZORPAY_API_KEY_SECRET", raising=False)
    assert receiver._polling_configuration() == (
        "blocked_missing_api_credentials", "", ""
    )

    monkeypatch.setenv("RAZORPAY_API_KEY_ID", "rzp_live_not_allowed")
    monkeypatch.setenv("RAZORPAY_API_KEY_SECRET", "test-secret")
    assert receiver._polling_configuration() == (
        "blocked_requires_test_mode_key", "", ""
    )

    monkeypatch.setenv("RAZORPAY_API_KEY_ID", "rzp_test_example")
    assert receiver._polling_configuration() == (
        "ready", "rzp_test_example", "test-secret"
    )

    monkeypatch.setenv("RAZORPAY_API_POLLING_DISABLED", "true")
    assert receiver._polling_configuration() == ("disabled", "", "")



def test_csv_import_page_is_no_store_and_has_no_external_assets(monkeypatch):
    client, _ = setup_client(monkeypatch)
    response = client.get("/imports/razorpay")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    assert "one-time import code" in response.text
    assert "payments_csv" in response.text
    assert 'onclick="window.importRazorpayReports(event)"' in response.text
    assert "FileReader" in response.text
    assert "Upload failed:" in response.text
    assert "https://" not in response.text


def test_csv_import_requires_authorization_before_database_access(monkeypatch):
    monkeypatch.setattr(receiver, "CSV_IMPORT_TOKEN", "one-time-test-token")
    def forbidden_database():
        raise AssertionError("unauthorized upload must not access the database")
    monkeypatch.setattr(receiver, "_db_connect", forbidden_database)
    client = TestClient(receiver.app)
    response = client.post(
        "/imports/razorpay-report",
        json={"payments_csv": None, "refunds_csv": None},
    )
    assert response.status_code == 401
    assert response.json()["error"] == "unauthorized"
