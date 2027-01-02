import json
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.fernet import Fernet

from oauth import (
    RazorpayOAuthError,
    build_authorization_url,
    decrypt_oauth_token,
    encrypt_oauth_token,
    exchange_authorization_code,
    refresh_oauth_tokens,
)


class FakeResponse:
    def __init__(self, payload, url="https://auth.razorpay.com/token"):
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


class FakeOpener:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def __call__(self, request, timeout):
        self.calls.append((request, timeout))
        return FakeResponse(self.payload)


def token_payload():
    return {
        "token_type": "Bearer",
        "access_token": "access-secret-value",
        "refresh_token": "refresh-secret-value",
        "razorpay_account_id": "acc_123456789",
        "expires_in": 7862400,
    }


def test_authorization_url_requests_only_read_only_scope():
    url = build_authorization_url(
        client_id="client_123",
        redirect_uri="https://ghostcap.example/oauth/callback",
        state="random-state-value",
    )
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "auth.razorpay.com"
    assert query["scope"] == ["read_only"]
    assert query["response_type"] == ["code"]
    assert query["state"] == ["random-state-value"]


def test_authorization_url_rejects_non_https_redirect_uri():
    with pytest.raises(RazorpayOAuthError):
        build_authorization_url(
            client_id="client_123",
            redirect_uri="http://example.com/callback",
            state="state",
        )


def test_code_exchange_posts_to_official_token_endpoint_and_validates_result():
    opener = FakeOpener(token_payload())
    result = exchange_authorization_code(
        client_id="client_123",
        client_secret="client-secret",
        redirect_uri="https://ghostcap.example/oauth/callback",
        code="authorization-code",
        mode="test",
        opener=opener,
    )
    request, timeout = opener.calls[0]
    payload = json.loads(request.data.decode("utf-8"))
    assert request.full_url == "https://auth.razorpay.com/token"
    assert request.get_method() == "POST"
    assert payload["grant_type"] == "authorization_code"
    assert payload["mode"] == "test"
    assert result["razorpay_account_id"] == "acc_123456789"
    assert result["access_token"] == "access-secret-value"
    assert timeout == 10.0


def test_refresh_rotates_both_tokens():
    opener = FakeOpener(token_payload())
    result = refresh_oauth_tokens(
        client_id="client_123",
        client_secret="client-secret",
        refresh_token="old-refresh-token",
        account_id="acc_123456789",
        opener=opener,
    )
    payload = json.loads(opener.calls[0][0].data.decode("utf-8"))
    assert payload["grant_type"] == "refresh_token"
    assert payload["refresh_token"] == "old-refresh-token"
    assert result["refresh_token"] == "refresh-secret-value"


def test_tokens_are_encrypted_and_require_correct_key():
    key = Fernet.generate_key().decode("ascii")
    ciphertext = encrypt_oauth_token("access-secret-value", key)
    assert "access-secret-value" not in ciphertext
    assert decrypt_oauth_token(ciphertext, key) == "access-secret-value"
    with pytest.raises(RazorpayOAuthError):
        decrypt_oauth_token(ciphertext, Fernet.generate_key().decode("ascii"))


def test_token_response_must_contain_required_fields_and_expiry():
    payload = token_payload()
    payload["expires_in"] = -1
    opener = FakeOpener(payload)
    with pytest.raises(RazorpayOAuthError):
        exchange_authorization_code(
            client_id="client_123",
            client_secret="client-secret",
            redirect_uri="https://ghostcap.example/oauth/callback",
            code="authorization-code",
            opener=opener,
        )
