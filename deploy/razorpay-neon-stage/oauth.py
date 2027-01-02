"""Razorpay Technology Partner OAuth helpers for read-only account access.

Only the read_only scope is requested. Access/refresh tokens are encrypted
before persistence; this module never exposes token values in responses.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken

AUTH_ORIGIN = "https://auth.razorpay.com"


class RazorpayOAuthError(ValueError):
    """Sanitised OAuth failure without provider response bodies or secrets."""


def _required_text(value: Any, name: str, *, max_length: int = 2048) -> str:
    if type(value) is not str or not value.strip() or len(value) > max_length:
        raise RazorpayOAuthError(f"{name}_invalid")
    return value.strip()


def build_authorization_url(
    *, client_id: str, redirect_uri: str, state: str
) -> str:
    client_id = _required_text(client_id, "client_id", max_length=256)
    redirect_uri = _required_text(redirect_uri, "redirect_uri")
    state = _required_text(state, "state", max_length=256)
    parsed = urlparse(redirect_uri)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise RazorpayOAuthError("redirect_uri_must_be_https")
    query = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "scope": "read_only",
            "state": state,
        }
    )
    return f"{AUTH_ORIGIN}/authorize?{query}"


def _post_json(
    path: str,
    payload: dict[str, Any],
    *,
    timeout_seconds: float = 10.0,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    if path not in ("/token",):
        raise RazorpayOAuthError("oauth_endpoint_invalid")
    request = urllib.request.Request(
        AUTH_ORIGIN + path,
        data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "GHOSTCAP-Razorpay-ReadOnly-OAuth/1.0",
        },
        method="POST",
    )
    open_url = opener or urllib.request.urlopen
    try:
        response = open_url(request, timeout=timeout_seconds)
        with response:
            response_url = response.geturl()
            parsed = urlparse(response_url)
            if parsed.scheme != "https" or parsed.hostname != "auth.razorpay.com":
                raise RazorpayOAuthError("oauth_response_origin_mismatch")
            raw = response.read(262145)
    except urllib.error.HTTPError as exc:
        if exc.code in (400, 401, 403):
            raise RazorpayOAuthError("oauth_authorization_rejected") from None
        if exc.code == 429:
            raise RazorpayOAuthError("oauth_rate_limited") from None
        raise RazorpayOAuthError("oauth_temporarily_unavailable") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RazorpayOAuthError("oauth_transport_unavailable") from None

    if len(raw) > 262144:
        raise RazorpayOAuthError("oauth_response_too_large")
    try:
        result = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise RazorpayOAuthError("oauth_response_invalid") from None
    if type(result) is not dict:
        raise RazorpayOAuthError("oauth_response_invalid")
    return result


def _validate_token_response(
    result: dict[str, Any],
    *,
    fallback_account_id: str | None = None,
) -> dict[str, Any]:
    access_token = _required_text(result.get("access_token"), "access_token", max_length=16384)
    refresh_token = _required_text(result.get("refresh_token"), "refresh_token", max_length=16384)
    account_value = result.get("razorpay_account_id") or fallback_account_id
    account_id = _required_text(account_value, "razorpay_account_id", max_length=128)
    expires_in = result.get("expires_in", 90 * 86400)
    # Razorpay's published sample token response uses 7,862,400 seconds.
    if type(expires_in) is not int or not 60 <= expires_in <= 100 * 86400:
        raise RazorpayOAuthError("oauth_expiry_invalid")
    if result.get("token_type") not in (None, "Bearer"):
        raise RazorpayOAuthError("oauth_token_type_invalid")
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "razorpay_account_id": account_id,
        "expires_in": expires_in,
    }


def exchange_authorization_code(
    *,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    code: str,
    mode: str = "test",
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    client_id = _required_text(client_id, "client_id", max_length=256)
    client_secret = _required_text(client_secret, "client_secret", max_length=1024)
    redirect_uri = _required_text(redirect_uri, "redirect_uri")
    code = _required_text(code, "authorization_code", max_length=16384)
    if mode not in ("test", "live"):
        raise RazorpayOAuthError("oauth_mode_invalid")
    result = _post_json(
        "/token",
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "code": code,
            "mode": mode,
        },
        opener=opener,
    )
    return _validate_token_response(result, fallback_account_id=account_id)


def refresh_oauth_tokens(
    *,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    account_id: str,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    client_id = _required_text(client_id, "client_id", max_length=256)
    client_secret = _required_text(client_secret, "client_secret", max_length=1024)
    refresh_token = _required_text(refresh_token, "refresh_token", max_length=16384)
    result = _post_json(
        "/token",
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        opener=opener,
    )
    validated = _validate_token_response(result)
    return validated


def encrypt_oauth_token(token: str, encryption_key: str) -> str:
    token = _required_text(token, "token", max_length=16384)
    try:
        cipher = Fernet(encryption_key.encode("ascii"))
        return cipher.encrypt(token.encode("utf-8")).decode("ascii")
    except (UnicodeError, ValueError):
        raise RazorpayOAuthError("oauth_encryption_key_invalid") from None


def decrypt_oauth_token(ciphertext: str, encryption_key: str) -> str:
    try:
        cipher = Fernet(encryption_key.encode("ascii"))
        result = cipher.decrypt(ciphertext.encode("ascii"))
        token = result.decode("utf-8")
    except (UnicodeError, ValueError, InvalidToken):
        raise RazorpayOAuthError("oauth_token_decryption_failed") from None
    return _required_text(token, "decrypted_token", max_length=16384)
