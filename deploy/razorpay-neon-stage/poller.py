"""Read-only Razorpay API polling for the GHOSTCAP staging observer.

Only GET requests are issued. This module records minimised payment/refund
snapshots and never creates a refund, captures a payment, or mutates orders.
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlparse

API_ORIGIN = "https://api.razorpay.com"
PAGE_SIZE = 100


class RazorpayPollingError(RuntimeError):
    """Base class for sanitised polling errors."""


class RazorpayAuthenticationError(RazorpayPollingError):
    pass


class RazorpayRateLimitError(RazorpayPollingError):
    pass


class RazorpayResponseError(RazorpayPollingError):
    pass


@dataclass(frozen=True)
class Observation:
    entity_type: str
    entity_id: str
    payment_id: str
    receipt: str | None
    status: str
    amount_paise: int
    currency: str
    created_at_epoch: int | None
    amount_refunded_paise: int | None
    refund_status: str | None
    payload_sha256: str


def require_api_key_id(key_id: str, *, mode: str = "test") -> None:
    """Validate a merchant API key against an explicit Test or Live mode."""
    prefixes = {"test": "rzp_test_", "live": "rzp_live_"}
    if mode not in prefixes:
        raise ValueError("Razorpay API key mode must be test or live")
    if type(key_id) is not str or not key_id.startswith(prefixes[mode]):
        raise ValueError(f"Razorpay {mode.title()} Mode key ID is required")


def require_test_key_id(key_id: str) -> None:
    """Backwards-compatible strict Test Mode validator."""
    require_api_key_id(key_id, mode="test")


class _ReadOnlyApiClient:
    """Shared GET-only implementation; auth is supplied by a subclass."""

    def __init__(self, *, timeout_seconds: float, opener: Callable[..., Any] | None):
        if type(timeout_seconds) not in (int, float) or not 0.1 <= timeout_seconds <= 60:
            raise ValueError("timeout_seconds must be between 0.1 and 60")
        self.timeout_seconds = float(timeout_seconds)
        self._opener = opener or urllib.request.urlopen

    def get_json(self, path: str, params: dict[str, int] | None = None) -> dict[str, Any]:
        if type(path) is not str or not path.startswith("/") or "?" in path or "#" in path:
            raise ValueError("invalid Razorpay API path")
        query = urllib.parse.urlencode(params or {})
        url = API_ORIGIN + path + (("?" + query) if query else "")
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": self._authorization,
                "Accept": "application/json",
                "User-Agent": "GHOSTCAP-Razorpay-ReadOnly-Poller/1.0",
            },
            method="GET",
        )
        try:
            response = self._opener(request, timeout=self.timeout_seconds)
            with response:
                response_url = response.geturl()
                parsed = urlparse(response_url)
                if parsed.scheme != "https" or parsed.hostname != "api.razorpay.com":
                    raise RazorpayResponseError("razorpay_response_origin_mismatch")
                raw = response.read(1_048_577)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise RazorpayAuthenticationError("razorpay_credentials_rejected") from None
            if exc.code == 429:
                raise RazorpayRateLimitError("razorpay_rate_limited") from None
            if exc.code >= 500 or exc.code in (408, 425):
                raise RazorpayPollingError("razorpay_temporarily_unavailable") from None
            raise RazorpayResponseError("razorpay_request_rejected") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise RazorpayPollingError("razorpay_transport_unavailable") from None

        if len(raw) > 1_048_576:
            raise RazorpayResponseError("razorpay_response_too_large")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise RazorpayResponseError("razorpay_invalid_json") from None
        if type(payload) is not dict:
            raise RazorpayResponseError("razorpay_response_not_object")
        return payload

    def iter_collection(
        self,
        path: str,
        *,
        from_epoch: int,
        to_epoch: int,
        max_pages: int,
    ):
        skip = 0
        for _ in range(max_pages):
            payload = self.get_json(
                path,
                {"from": from_epoch, "to": to_epoch, "count": PAGE_SIZE, "skip": skip},
            )
            items = payload.get("items")
            if type(items) is not list or len(items) > PAGE_SIZE:
                raise RazorpayResponseError("razorpay_collection_invalid")
            for item in items:
                if type(item) is not dict:
                    raise RazorpayResponseError("razorpay_collection_item_invalid")
                yield item
            if len(items) < PAGE_SIZE:
                return
            skip += len(items)
        raise RazorpayResponseError("razorpay_pagination_limit_reached")

    def fetch_refund(self, refund_id: str) -> dict[str, Any]:
        if type(refund_id) is not str or not refund_id.startswith("rfnd_"):
            raise ValueError("invalid refund ID")
        return self.get_json("/v1/refunds/" + urllib.parse.quote(refund_id, safe=""))


class RazorpayReadOnlyClient(_ReadOnlyApiClient):
    """Basic-auth client for an explicitly selected mode; exposes GET only."""

    def __init__(
        self,
        *,
        key_id: str,
        key_secret: str,
        mode: str = "test",
        timeout_seconds: float = 10.0,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        require_api_key_id(key_id, mode=mode)
        if type(key_secret) is not str or not key_secret.strip():
            raise ValueError("Razorpay API secret is required")
        super().__init__(timeout_seconds=timeout_seconds, opener=opener)
        self._authorization = "Basic " + base64.b64encode(
            (key_id + ":" + key_secret).encode("utf-8")
        ).decode("ascii")


class RazorpayOAuthReadOnlyClient(_ReadOnlyApiClient):
    """Bearer-auth client used only with a separately granted OAuth read_only token."""

    def __init__(
        self,
        *,
        access_token: str,
        timeout_seconds: float = 10.0,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        if type(access_token) is not str or not access_token.strip() or len(access_token) > 16384:
            raise ValueError("Razorpay OAuth access token is required")
        super().__init__(timeout_seconds=timeout_seconds, opener=opener)
        self._authorization = "Bearer " + access_token.strip()


def _optional_text(value: Any, *, limit: int = 256) -> str | None:
    if value is None:
        return None
    if type(value) is not str or len(value) > limit:
        raise RazorpayResponseError("razorpay_observation_text_invalid")
    return value


def _currency(value: Any) -> str:
    if type(value) is not str or len(value) != 3 or not value.isalpha() or value.upper() != value:
        raise RazorpayResponseError("razorpay_observation_currency_invalid")
    return value


def _integer(value: Any, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise RazorpayResponseError("razorpay_observation_integer_invalid")
    return value


def normalize_payment(item: dict[str, Any]) -> Observation:
    payment_id = item.get("id")
    status = item.get("status")
    if type(payment_id) is not str or not payment_id.startswith("pay_"):
        raise RazorpayResponseError("razorpay_payment_id_invalid")
    if type(status) is not str or not status or len(status) > 32:
        raise RazorpayResponseError("razorpay_payment_status_invalid")
    amount = _integer(item.get("amount"))
    currency = _currency(item.get("currency"))
    created_at_value = item.get("created_at")
    created_at = None if created_at_value is None else _integer(created_at_value)
    refunded_value = item.get("amount_refunded")
    amount_refunded = None if refunded_value is None else _integer(refunded_value)
    refund_status = _optional_text(item.get("refund_status"), limit=32)
    receipt = _optional_text(item.get("receipt"))
    safe = {
        "entity_type": "payment",
        "entity_id": payment_id,
        "payment_id": payment_id,
        "receipt": receipt,
        "status": status,
        "amount_paise": amount,
        "currency": currency,
        "created_at_epoch": created_at,
        "amount_refunded_paise": amount_refunded,
        "refund_status": refund_status,
    }
    digest = hashlib.sha256(
        json.dumps(safe, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return Observation(**safe, payload_sha256=digest)


def normalize_refund(item: dict[str, Any]) -> Observation:
    refund_id = item.get("id")
    payment_id = item.get("payment_id")
    status = item.get("status")
    if type(refund_id) is not str or not refund_id.startswith("rfnd_"):
        raise RazorpayResponseError("razorpay_refund_id_invalid")
    if type(payment_id) is not str or not payment_id.startswith("pay_"):
        raise RazorpayResponseError("razorpay_refund_payment_id_invalid")
    if type(status) is not str or not status or len(status) > 32:
        raise RazorpayResponseError("razorpay_refund_status_invalid")
    amount = _integer(item.get("amount"), minimum=1)
    currency = _currency(item.get("currency"))
    created_at_value = item.get("created_at")
    created_at = None if created_at_value is None else _integer(created_at_value)
    receipt = _optional_text(item.get("receipt"))
    safe = {
        "entity_type": "refund",
        "entity_id": refund_id,
        "payment_id": payment_id,
        "receipt": receipt,
        "status": status,
        "amount_paise": amount,
        "currency": currency,
        "created_at_epoch": created_at,
        "amount_refunded_paise": None,
        "refund_status": None,
    }
    digest = hashlib.sha256(
        json.dumps(safe, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return Observation(**safe, payload_sha256=digest)


def _upsert_observation(cursor: Any, observation: Observation, *, source: str = "api") -> None:
    if source not in ("api", "oauth", "webhook", "webhook_edge", "dashboard_csv"):
        raise ValueError("invalid observation source")
    cursor.execute(
        """
        INSERT INTO ghostcap_razorpay_api_observations (
            entity_type, entity_id, payment_id, receipt, status, amount_paise,
            currency, created_at_epoch, amount_refunded_paise, refund_status,
            payload_sha256, source, first_seen_at, last_seen_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), now())
        ON CONFLICT (entity_type, entity_id) DO UPDATE SET
            payment_id = EXCLUDED.payment_id,
            receipt = EXCLUDED.receipt,
            status = EXCLUDED.status,
            amount_paise = EXCLUDED.amount_paise,
            currency = EXCLUDED.currency,
            created_at_epoch = EXCLUDED.created_at_epoch,
            amount_refunded_paise = EXCLUDED.amount_refunded_paise,
            refund_status = EXCLUDED.refund_status,
            payload_sha256 = EXCLUDED.payload_sha256,
            source = EXCLUDED.source,
            last_seen_at = now()
        WHERE EXCLUDED.source = 'api'
           OR (EXCLUDED.source = 'oauth'
               AND ghostcap_razorpay_api_observations.source <> 'api')
           OR (EXCLUDED.source IN ('webhook', 'webhook_edge')
               AND ghostcap_razorpay_api_observations.source
                   NOT IN ('api', 'oauth'))
        """,
        (
            observation.entity_type,
            observation.entity_id,
            observation.payment_id,
            observation.receipt,
            observation.status,
            observation.amount_paise,
            observation.currency,
            observation.created_at_epoch,
            observation.amount_refunded_paise,
            observation.refund_status,
            observation.payload_sha256,
            source,
        ),
    )


def run_poll_once(
    *,
    db_connect: Callable[[], Any],
    client: _ReadOnlyApiClient,
    lookback_days: int = 30,
    overlap_seconds: int = 3600,
    max_pages: int = 100,
    max_pending_refunds: int = 100,
    now_epoch: int | None = None,
    source: str = "api",
) -> dict[str, int]:
    if source not in ("api", "oauth"):
        raise ValueError("poll source must be api or oauth")
    if type(lookback_days) is not int or not 1 <= lookback_days <= 90:
        raise ValueError("lookback_days must be between 1 and 90")
    if type(overlap_seconds) is not int or not 0 <= overlap_seconds <= 86400:
        raise ValueError("overlap_seconds must be between 0 and 86400")
    if type(max_pages) is not int or not 1 <= max_pages <= 100:
        raise ValueError("max_pages must be between 1 and 100")
    if type(max_pending_refunds) is not int or not 1 <= max_pending_refunds <= 1000:
        raise ValueError("max_pending_refunds must be between 1 and 1000")

    now_value = int(time.time()) if now_epoch is None else _integer(now_epoch)
    lookback_start = now_value - lookback_days * 86400
    counts = {"payments_seen": 0, "refunds_seen": 0, "pending_refunds_refreshed": 0}

    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT last_success_at FROM ghostcap_razorpay_api_poll_state WHERE poll_name = %s",
                ("razorpay_read_only",),
            )
            previous = cur.fetchone()
            from_epoch = lookback_start
            if previous and previous[0] is not None:
                from_epoch = max(lookback_start, int(previous[0]) - overlap_seconds)

            for item in client.iter_collection(
                "/v1/payments",
                from_epoch=from_epoch,
                to_epoch=now_value,
                max_pages=max_pages,
            ):
                _upsert_observation(cur, normalize_payment(item), source=source)
                counts["payments_seen"] += 1

            for item in client.iter_collection(
                "/v1/refunds",
                from_epoch=from_epoch,
                to_epoch=now_value,
                max_pages=max_pages,
            ):
                _upsert_observation(cur, normalize_refund(item), source=source)
                counts["refunds_seen"] += 1

            cur.execute(
                """
                SELECT entity_id
                  FROM ghostcap_razorpay_api_observations
                 WHERE entity_type = 'refund' AND status = 'pending'
                 ORDER BY last_seen_at ASC, entity_id ASC
                 LIMIT %s
                """,
                (max_pending_refunds,),
            )
            pending_ids = [row[0] for row in cur.fetchall()]
            for refund_id in pending_ids:
                item = client.fetch_refund(refund_id)
                observation = normalize_refund(item)
                if observation.entity_id != refund_id:
                    raise RazorpayResponseError("razorpay_refund_lookup_id_mismatch")
                _upsert_observation(cur, observation, source=source)
                counts["pending_refunds_refreshed"] += 1

            cur.execute(
                """
                INSERT INTO ghostcap_razorpay_api_poll_state (
                    poll_name, last_success_at, last_payment_count,
                    last_refund_count, last_pending_refresh_count, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, now())
                ON CONFLICT (poll_name) DO UPDATE SET
                    last_success_at = EXCLUDED.last_success_at,
                    last_payment_count = EXCLUDED.last_payment_count,
                    last_refund_count = EXCLUDED.last_refund_count,
                    last_pending_refresh_count = EXCLUDED.last_pending_refresh_count,
                    updated_at = now()
                """,
                (
                    "razorpay_read_only",
                    now_value,
                    counts["payments_seen"],
                    counts["refunds_seen"],
                    counts["pending_refunds_refreshed"],
                ),
            )
    return counts
