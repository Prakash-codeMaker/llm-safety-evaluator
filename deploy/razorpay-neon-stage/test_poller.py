import base64
import json
from urllib.parse import parse_qs, urlparse

import pytest

from poller import (
    RazorpayReadOnlyClient,
    RazorpayOAuthReadOnlyClient,
    normalize_payment,
    normalize_refund,
    require_test_key_id,
    require_api_key_id,
    RazorpayResponseError,
)


class FakeResponse:
    def __init__(self, payload, url):
        self.raw = json.dumps(payload).encode("utf-8")
        self.url = url

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def geturl(self):
        return self.url

    def read(self, size=-1):
        return self.raw if size < 0 else self.raw[:size]


class QueueOpener:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = []

    def __call__(self, request, timeout):
        self.calls.append((request, timeout))
        payload = self.payloads.pop(0)
        return FakeResponse(payload, request.full_url)


def test_test_and_live_key_ids_require_explicit_matching_mode():
    require_test_key_id("rzp_test_example")
    require_api_key_id("rzp_test_example", mode="test")
    require_api_key_id("rzp_live_example", mode="live")
    with pytest.raises(ValueError):
        require_test_key_id("rzp_live_example")
    with pytest.raises(ValueError):
        require_api_key_id("rzp_live_example", mode="test")
    with pytest.raises(ValueError):
        require_api_key_id("rzp_test_example", mode="live")
    with pytest.raises(ValueError):
        require_api_key_id("rzp_live_example", mode="unknown")


def test_live_mode_client_still_uses_get_only_basic_auth():
    opener = QueueOpener([{"entity": "collection", "items": []}])
    client = RazorpayReadOnlyClient(
        key_id="rzp_live_example",
        key_secret="live-secret",
        mode="live",
        opener=opener,
    )
    result = client.get_json("/v1/payments")
    request, _ = opener.calls[0]
    assert result["items"] == []
    assert request.get_method() == "GET"
    expected = base64.b64encode(b"rzp_live_example:live-secret").decode("ascii")
    assert request.get_header("Authorization") == f"Basic {expected}"


def test_client_is_get_only_and_uses_basic_auth():
    opener = QueueOpener([{"entity": "refund", "id": "rfnd_1234"}])
    client = RazorpayReadOnlyClient(
        key_id="rzp_test_example",
        key_secret="test-secret",
        opener=opener,
    )

    result = client.get_json("/v1/refunds/rfnd_1234")

    request, timeout = opener.calls[0]
    assert result["id"] == "rfnd_1234"
    assert request.get_method() == "GET"
    assert request.full_url == "https://api.razorpay.com/v1/refunds/rfnd_1234"
    expected = base64.b64encode(b"rzp_test_example:test-secret").decode("ascii")
    assert request.get_header("Authorization") == f"Basic {expected}"
    assert timeout == 10.0


def test_collection_pagination_uses_maximum_page_size_and_skip():
    first = {"entity": "collection", "items": [{"id": f"rfnd_{i:04d}"} for i in range(100)]}
    second = {"entity": "collection", "items": []}
    opener = QueueOpener([first, second])
    client = RazorpayReadOnlyClient(
        key_id="rzp_test_example",
        key_secret="test-secret",
        opener=opener,
    )

    items = list(
        client.iter_collection(
            "/v1/refunds",
            from_epoch=100,
            to_epoch=200,
            max_pages=3,
        )
    )

    assert len(items) == 100
    first_query = parse_qs(urlparse(opener.calls[0][0].full_url).query)
    second_query = parse_qs(urlparse(opener.calls[1][0].full_url).query)
    assert first_query == {"from": ["100"], "to": ["200"], "count": ["100"], "skip": ["0"]}
    assert second_query["skip"] == ["100"]


def test_payment_snapshot_keeps_only_minimal_non_customer_fields():
    observation = normalize_payment({
        "id": "pay_12345",
        "entity": "payment",
        "status": "captured",
        "amount": 12000,
        "currency": "INR",
        "created_at": 1700000000,
        "amount_refunded": 3000,
        "refund_status": "partial",
        "receipt": "ghostcap-outbox-001",
        "email": "private@example.invalid",
        "contact": "+910000000000",
        "notes": {"customer": "Private Person"},
    })

    assert observation.entity_type == "payment"
    assert observation.payment_id == "pay_12345"
    assert observation.amount_paise == 12000
    assert observation.amount_refunded_paise == 3000
    assert "private@example.invalid" not in repr(observation)
    assert "Private Person" not in repr(observation)


def test_refund_snapshot_validates_payment_binding_and_preserves_receipt():
    observation = normalize_refund({
        "id": "rfnd_12345",
        "entity": "refund",
        "payment_id": "pay_12345",
        "status": "pending",
        "amount": 3000,
        "currency": "INR",
        "created_at": 1700000001,
        "receipt": "ghostcap-outbox-001",
        "notes": {"comment": "not persisted"},
    })

    assert observation.entity_type == "refund"
    assert observation.payment_id == "pay_12345"
    assert observation.receipt == "ghostcap-outbox-001"
    assert observation.status == "pending"
    assert "not persisted" not in repr(observation)


def test_invalid_refund_identifier_is_rejected():
    with pytest.raises(RazorpayResponseError):
        normalize_refund({
            "id": "not-a-refund",
            "payment_id": "pay_12345",
            "status": "processed",
            "amount": 100,
            "currency": "INR",
        })



def test_oauth_client_uses_bearer_auth_and_get_only():
    opener = QueueOpener([{"id": "pay_12345", "items": []}])
    client = RazorpayOAuthReadOnlyClient(
        access_token="oauth-access-token",
        opener=opener,
    )
    result = client.get_json("/v1/payments")
    request, timeout = opener.calls[0]
    assert request.get_method() == "GET"
    assert request.get_header("Authorization") == "Bearer oauth-access-token"
    assert result["id"] == "pay_12345"
    assert timeout == 10.0


def test_oauth_client_rejects_empty_access_token():
    with pytest.raises(ValueError):
        RazorpayOAuthReadOnlyClient(access_token="")
