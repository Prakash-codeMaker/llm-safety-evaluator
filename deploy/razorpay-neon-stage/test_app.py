import hashlib
import hmac
import json

import pytest

import app as receiver
import webhook_proxy as public_proxy
from fastapi.testclient import TestClient


TEST_SECRET = "local-test-secret-only"


class FakeDatabase:
    def __init__(self):
        self.events = {}
        self.observations = []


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
        elif sql.startswith("INSERT INTO ghostcap_razorpay_api_observations"):
            self.db.observations.append(params)
            self.row = None
        elif sql == "SELECT 1":
            self.row = (1,)
        elif sql.startswith("SELECT payload_sha256"):
            record = self.db.events.get(params[0])
            self.row = (record["payload_sha256"],) if record else None
        elif sql.startswith("SELECT last_success_at"):
            self.row = None
        elif sql.startswith("SELECT count(*) FROM ghostcap_razorpay_staging_events"):
            self.row = (len(self.db.events),)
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
                    "status": "processed",
                    "created_at": 1798870000,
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


def test_neutral_public_proxy_forwards_raw_body_and_only_signature_headers(monkeypatch):
    captured = {}

    def fake_forward(body, signature, event_id):
        captured["body"] = body
        captured["signature"] = signature
        captured["event_id"] = event_id
        return 200, "application/json; charset=utf-8", b'{"status":"recorded"}'

    monkeypatch.setattr(public_proxy, "_forward_to_receiver", fake_forward)
    body = b'{"event":"payment.captured","payload":{}}'
    with TestClient(public_proxy.app) as client:
        response = client.post(
            "/hooks/incoming",
            content=body,
            headers={
                "content-type": "application/json",
                "x-razorpay-signature": "signed-test-value",
                "x-razorpay-event-id": "evt_proxy_test",
                "authorization": "must-not-be-forwarded",
            },
        )

    assert response.status_code == 200
    assert response.json() == {"status": "recorded"}
    assert captured == {
        "body": body,
        "signature": "signed-test-value",
        "event_id": "evt_proxy_test",
    }


def test_neutral_public_proxy_rejects_oversized_body_before_forwarding(monkeypatch):
    called = {"value": False}

    def fake_forward(*args):
        called["value"] = True
        return 200, "application/json", b"{}"

    monkeypatch.setattr(public_proxy, "_forward_to_receiver", fake_forward)
    with TestClient(public_proxy.app) as client:
        response = client.post(
            "/hooks/incoming",
            content=b"x" * (public_proxy.MAX_BODY_BYTES + 1),
            headers={
                "x-razorpay-signature": "signature",
                "x-razorpay-event-id": "evt_oversized_proxy",
            },
        )
    assert response.status_code == 413
    assert called["value"] is False


def test_neutral_public_proxy_returns_retryable_status_when_backend_unavailable(monkeypatch):
    monkeypatch.setattr(
        public_proxy,
        "_forward_to_receiver",
        lambda *args: (503, "application/json", b'{"error":"upstream_unavailable"}'),
    )
    with TestClient(public_proxy.app) as client:
        response = client.post(
            "/hooks/incoming",
            content=b"{}",
            headers={
                "x-razorpay-signature": "signature",
                "x-razorpay-event-id": "evt_retry_proxy",
            },
        )
    assert response.status_code == 503
    assert response.json()["error"] == "upstream_unavailable"


def test_neutral_public_proxy_has_no_arbitrary_target_configuration():
    assert public_proxy.UPSTREAM_URL == (
        "https://ghostcap-razorpay-neon-stage.onrender.com/webhooks/razorpay"
    )


def test_health_distinguishes_server_secret_from_dashboard_registration(monkeypatch):
    client, db = setup_client(monkeypatch)
    response = client.get("/healthz")
    assert response.status_code == 200
    payload = response.json()
    assert payload["database"] == "reachable"
    assert payload["razorpay_webhook_secret_set"] is True
    assert payload["razorpay_webhook_dashboard_registration"] == "not_verifiable_from_server"
    assert payload["webhook_event_count"] == 0


def test_valid_signed_refund_is_observed_and_duplicate_is_idempotent(monkeypatch):
    client, db = setup_client(monkeypatch)
    payload = make_refund_payload()
    payload["payload"]["refund"]["entity"].update({
        "email": "private@example.invalid",
        "contact": "+910000000000",
        "vpa": "private@upi",
        "notes": {"customer": "Private Person"},
    })
    body = json.dumps(payload, separators=(",", ":")).encode()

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
    assert first.json()["outcome"] == "OBSERVED"
    assert first.json()["observation_type"] == "refund"
    assert first.json()["financial_mutations_enabled"] is False
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"
    assert len(db.events) == 1
    stored = db.events["evt_test_001"]
    assert stored["reason_code"] == "refund_snapshot_only_not_refund_finalization"
    assert stored["amount_paise"] == 500
    assert len(db.observations) == 1
    assert db.observations[0][0:7] == (
        "refund", "rfnd_test_001", "pay_test_001", "ghostcap-test-receipt",
        "processed", 500, "INR"
    )
    assert db.observations[0][-1] == "webhook"
    assert "private@example.invalid" not in repr(db.observations)
    assert "+910000000000" not in repr(db.observations)
    assert "private@upi" not in repr(db.observations)
    assert "Private Person" not in repr(db.observations)


def test_signed_payment_captured_event_is_minimised_and_stored(monkeypatch):
    client, db = setup_client(monkeypatch)
    payload = {
        "event": "payment.captured",
        "payload": {
            "payment": {
                "entity": {
                    "id": "pay_test_002",
                    "status": "captured",
                    "amount": 12500,
                    "currency": "INR",
                    "created_at": 1798870000,
                    "amount_refunded": 0,
                    "refund_status": None,
                    "email": "private-payment@example.invalid",
                    "contact": "+911111111111",
                    "vpa": "private@upi",
                    "card": {"last4": "1234"},
                    "notes": {"internal": "sensitive-note"},
                }
            }
        },
    }
    body = json.dumps(payload, separators=(",", ":")).encode()
    response = client.post(
        "/webhooks/razorpay",
        content=body,
        headers=signed_headers(body, "evt_payment_002"),
    )

    assert response.status_code == 200
    assert response.json()["outcome"] == "OBSERVED"
    assert response.json()["observation_type"] == "payment"
    assert len(db.observations) == 1
    observation = db.observations[0]
    assert observation[0:7] == (
        "payment", "pay_test_002", "pay_test_002", None,
        "captured", 12500, "INR"
    )
    assert observation[-1] == "webhook"
    assert "private-payment@example.invalid" not in repr(observation)
    assert "+911111111111" not in repr(observation)
    assert "private@upi" not in repr(observation)
    assert "sensitive-note" not in repr(observation)
    assert "1234" not in repr(observation)


def test_invalid_supported_event_entity_is_rejected(monkeypatch):
    client, db = setup_client(monkeypatch)
    body = b'{"event":"payment.captured","payload":{"payment":{"entity":{"id":"pay_test_invalid"}}}}'
    response = client.post(
        "/webhooks/razorpay",
        content=body,
        headers=signed_headers(body, "evt_payment_invalid"),
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_webhook_entity"
    assert db.events == {}
    assert db.observations == []


def test_webhook_does_not_expose_provider_exception_text(monkeypatch):
    client, db = setup_client(monkeypatch)

    def fail_with_private_detail(_entity):
        raise receiver.RazorpayResponseError("private-provider-fragment")

    monkeypatch.setattr(receiver, "normalize_refund", fail_with_private_detail)
    body = json.dumps(make_refund_payload(), separators=(",", ":")).encode()
    response = client.post(
        "/webhooks/razorpay",
        content=body,
        headers=signed_headers(body, "evt_private_exception"),
    )

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_webhook_entity"
    assert "private-provider-fragment" not in response.text
    assert db.events == {}
    assert db.observations == []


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
    body = b'{"event":"payout.processed"}'

    response = client.post(
        "/webhooks/razorpay",
        content=body,
        headers=signed_headers(body, "evt_unsupported_001"),
    )

    assert response.status_code == 200
    assert response.json()["outcome"] == "IGNORED"
    assert db.events["evt_unsupported_001"]["reason_code"] == "unsupported_event_type"
    assert db.observations == []



def test_read_only_api_polling_is_opt_in_and_requires_matching_mode_credentials(monkeypatch):
    monkeypatch.delenv("RAZORPAY_API_POLLING_DISABLED", raising=False)
    monkeypatch.delenv("RAZORPAY_API_KEY_ID", raising=False)
    monkeypatch.delenv("RAZORPAY_API_KEY_SECRET", raising=False)
    monkeypatch.delenv("RAZORPAY_API_KEY_MODE", raising=False)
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

    monkeypatch.setenv("RAZORPAY_API_KEY_MODE", "live")
    monkeypatch.setenv("RAZORPAY_API_KEY_ID", "rzp_live_example")
    assert receiver._polling_configuration() == (
        "ready", "rzp_live_example", "test-secret"
    )

    monkeypatch.setenv("RAZORPAY_API_KEY_ID", "rzp_test_example")
    assert receiver._polling_configuration() == (
        "blocked_requires_live_mode_key", "", ""
    )

    monkeypatch.setenv("RAZORPAY_API_KEY_MODE", "unknown")
    monkeypatch.setenv("RAZORPAY_API_KEY_ID", "rzp_test_example")
    assert receiver._polling_configuration() == (
        "blocked_invalid_api_key_mode", "", ""
    )

    monkeypatch.setenv("RAZORPAY_API_POLLING_DISABLED", "true")
    assert receiver._polling_configuration() == ("disabled", "", "")



def test_csv_import_page_is_no_store_and_uses_native_browser_form(monkeypatch):
    client, _ = setup_client(monkeypatch)
    response = client.get("/imports/razorpay")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    assert "one-time import code" in response.text
    assert 'method="post"' in response.text
    assert 'enctype="multipart/form-data"' in response.text
    assert 'name="payments_csv"' in response.text
    assert 'name="refunds_csv"' in response.text
    assert '<button type="submit">Import reports securely</button>' in response.text
    assert "<script" not in response.text
    assert "onclick=" not in response.text


class FakeCsvDatabase:
    def __init__(self, token):
        self.token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        self.used = False
        self.observations = []
        self.batches = []


class FakeCsvCursor:
    def __init__(self, db):
        self.db = db
        self.row = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, statement, params=None):
        sql = " ".join(statement.split())
        if sql.startswith("SELECT token_sha256"):
            self.row = (self.db.token_digest, "used" if self.db.used else None)
        elif sql.startswith("INSERT INTO ghostcap_razorpay_api_observations"):
            self.db.observations.append(params)
        elif sql.startswith("INSERT INTO ghostcap_razorpay_csv_import_batches"):
            self.db.batches.append(params)
        elif sql.startswith("UPDATE ghostcap_razorpay_csv_import_state"):
            self.db.used = True
        else:
            raise AssertionError(f"Unexpected CSV import SQL statement: {sql}")

    def fetchone(self):
        return self.row


class FakeCsvConnection:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def cursor(self):
        return FakeCsvCursor(self.db)


def test_native_multipart_form_imports_reports_without_javascript(monkeypatch):
    token = "one-time-test-token"
    db = FakeCsvDatabase(token)
    monkeypatch.setattr(receiver, "CSV_IMPORT_TOKEN", token)
    monkeypatch.setattr(receiver, "CSV_IMPORT_EXPIRES_EPOCH", 0)
    monkeypatch.setattr(receiver, "_db_connect", lambda: FakeCsvConnection(db))
    client = TestClient(receiver.app)

    payments_csv = (
        "Payment ID,Status,Amount,Currency,Created At,Amount Refunded,Refund Status,Customer Email\n"
        "pay_test_001,captured,12000,INR,2027-01-02 10:00:00,0,,private@example.invalid\n"
    )
    refunds_csv = (
        "Refund ID,Payment ID,Receipt,Amount,Currency,Created At,Status,Notes\n"
        "rfnd_test_001,pay_test_001,ghostcap-receipt-01,3000,INR,2027-01-02 10:01:00,processed,private note\n"
    )
    response = client.post(
        "/imports/razorpay-report",
        data={"token": token},
        files=[
            ("payments_csv", ("payments.csv", payments_csv.encode(), "text/csv")),
            ("refunds_csv", ("refunds.csv", refunds_csv.encode(), "text/csv")),
        ],
    )

    assert response.status_code == 200
    assert "Import completed successfully" in response.text
    assert "Payments imported: 1" in response.text
    assert "Refunds imported: 1" in response.text
    assert db.used is True
    assert len(db.observations) == 2
    assert all(params[-1] == "dashboard_csv" for params in db.observations)
    assert len(db.batches) == 1
    assert "private@example.invalid" not in repr(db.observations)
    assert "private note" not in repr(db.observations)


def test_native_multipart_form_accepts_only_one_selected_report(monkeypatch):
    token = "one-time-test-token"
    db = FakeCsvDatabase(token)
    monkeypatch.setattr(receiver, "CSV_IMPORT_TOKEN", token)
    monkeypatch.setattr(receiver, "CSV_IMPORT_EXPIRES_EPOCH", 0)
    monkeypatch.setattr(receiver, "_db_connect", lambda: FakeCsvConnection(db))
    client = TestClient(receiver.app)

    payments_csv = (
        "Payment ID,Status,Amount,Currency,Created At\n"
        "pay_test_002,captured,2500,INR,2027-01-02 10:00:00\n"
    )
    response = client.post(
        "/imports/razorpay-report",
        data={"token": token},
        files=[
            ("payments_csv", ("payments.csv", payments_csv.encode(), "text/csv")),
            ("refunds_csv", ("", b"", "application/octet-stream")),
        ],
    )

    assert response.status_code == 200, response.text
    assert "Payments imported: 1" in response.text
    assert "Refunds imported: 0" in response.text
    assert len(db.observations) == 1
    assert db.used is True


def test_native_multipart_form_rejects_wrong_code_before_database_access(monkeypatch):
    monkeypatch.setattr(receiver, "CSV_IMPORT_TOKEN", "expected-token")
    def forbidden_database():
        raise AssertionError("invalid import code must not access the database")
    monkeypatch.setattr(receiver, "_db_connect", forbidden_database)
    client = TestClient(receiver.app)

    response = client.post(
        "/imports/razorpay-report",
        data={"token": "wrong-token"},
        files={"payments_csv": ("payments.csv", b"not-read-before-auth", "text/csv")},
    )
    assert response.status_code == 401
    assert "code was not accepted" in response.text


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
