"""Razorpay normal-refund adapter for GHOSTCAP's external-effect outbox.

The adapter uses Razorpay's operation-specific X-Refund-Idempotency header and
a stable receipt reference. It reconciles by listing refunds for the payment
and matching the exact receipt, payment ID and amount before declaring either
success or confirmed absence. No credentials are logged or embedded in source.
"""
from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .external_effects import (
    AmbiguousProviderOutcome,
    ProviderExecutionResult,
    ProviderLookupResult,
    ProviderPermanentError,
    ProviderRetryableError,
)

_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9_-]{10,64}$")
_PAYMENT_ID = re.compile(r"^pay_[A-Za-z0-9_-]{4,128}$")
_REFUND_ID = re.compile(r"^rfnd_[A-Za-z0-9_-]{4,128}$")
_MAX_RESPONSE_BYTES = 1024 * 1024


class RazorpayRefundProvider:
    """Razorpay normal-refund provider adapter with stable idempotency/reconcile.

    Payload contract:
        {
            "payment_id": "pay_...",
            "amount": 1250,             # integer in the payment's smallest unit
            "order_id": "ORD-...",      # optional local reference, not sent to Razorpay
        }

    The outbox-generated ID is used as both X-Refund-Idempotency and receipt.
    The adapter deliberately supports only normal refunds; instant refunds and
    other Razorpay APIs require their own explicit contracts.
    """

    def __init__(
        self,
        *,
        key_id: str,
        key_secret: str,
        base_url: str = "https://api.razorpay.com",
        timeout_seconds: float = 10.0,
        max_lookup_pages: int = 100,
        expected_currency: str | None = "INR",
        opener: Callable[..., Any] | None = None,
    ) -> None:
        if type(key_id) is not str or not key_id.strip() or key_id != key_id.strip() or len(key_id) > 256:
            raise ValueError("Razorpay key_id must be non-empty bounded text")
        if type(key_secret) is not str or not key_secret.strip() or key_secret != key_secret.strip() or len(key_secret) > 512:
            raise ValueError("Razorpay key_secret must be non-empty bounded text")
        parsed = urllib.parse.urlparse(base_url)
        if (
            parsed.scheme not in {"https", "http"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("Razorpay base_url must be an origin URL without credentials, query or path")
        if parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError("remote Razorpay endpoints require HTTPS")
        if type(timeout_seconds) not in (float, int) or not 0.1 <= timeout_seconds <= 60:
            raise ValueError("timeout_seconds must be between 0.1 and 60")
        if type(max_lookup_pages) is not int or not 1 <= max_lookup_pages <= 1000:
            raise ValueError("max_lookup_pages must be between 1 and 1000")
        if expected_currency is not None and (
            type(expected_currency) is not str
            or not re.fullmatch(r"[A-Z]{3}", expected_currency)
        ):
            raise ValueError("expected_currency must be an ISO-style three-letter uppercase code")
        self.expected_currency = expected_currency
        self.base_url = base_url.rstrip("/")
        self._authorization = "Basic " + base64.b64encode(
            (key_id + ":" + key_secret).encode("utf-8")
        ).decode("ascii")
        self.timeout_seconds = float(timeout_seconds)
        self.max_lookup_pages = max_lookup_pages
        self._opener = opener or urllib.request.urlopen

    @staticmethod
    def _validate_operation(operation: str) -> None:
        if operation != "normal_refund":
            raise ProviderPermanentError("unsupported_razorpay_operation")

    @staticmethod
    def _validate_request(
        *,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> tuple[str, int, dict[str, Any]]:
        if type(payload) is not dict:
            raise ProviderPermanentError("invalid_razorpay_payload")
        payment_id = payload.get("payment_id")
        amount = payload.get("amount")
        if type(payment_id) is not str or not _PAYMENT_ID.fullmatch(payment_id):
            raise ProviderPermanentError("invalid_razorpay_payment_id")
        if type(amount) is not int or amount <= 0:
            raise ProviderPermanentError("invalid_razorpay_refund_amount")
        if type(idempotency_key) is not str or not _IDEMPOTENCY_KEY.fullmatch(idempotency_key):
            raise ProviderPermanentError("invalid_razorpay_idempotency_key")
        allowed = {"payment_id", "amount", "order_id", "tenant_id", "notes"}
        if not set(payload).issubset(allowed):
            raise ProviderPermanentError("unsupported_razorpay_payload_fields")
        for name in ("order_id", "tenant_id"):
            value = payload.get(name)
            if value is not None and (
                type(value) is not str or not value or len(value) > 256
            ):
                raise ProviderPermanentError("invalid_razorpay_local_reference")
        notes = payload.get("notes", {})
        if type(notes) is not dict or len(notes) > 15:
            raise ProviderPermanentError("invalid_razorpay_notes")
        for key, value in notes.items():
            if (
                type(key) is not str or not key or len(key) > 255
                or type(value) is not str or len(value) > 512
            ):
                raise ProviderPermanentError("invalid_razorpay_notes")
        return payment_id, amount, notes

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers = {
            "Authorization": self._authorization,
            "Accept": "application/json",
            "User-Agent": "GHOSTCAP/0.6",
        }
        data = None
        if body is not None:
            data = json.dumps(
                body,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if idempotency_key is not None:
            headers["X-Refund-Idempotency"] = idempotency_key

        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=headers,
            method=method,
        )
        try:
            response = self._opener(request, timeout=self.timeout_seconds)
            with response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            try:
                error_raw = exc.read(64 * 1024)
                error_json = json.loads(error_raw.decode("utf-8")) if error_raw else {}
            except Exception:
                error_json = {}
            description = ""
            if type(error_json) is dict:
                error = error_json.get("error", {})
                if type(error) is dict and type(error.get("description")) is str:
                    description = error["description"].lower()
            if exc.code == 429:
                raise ProviderRetryableError("razorpay_rate_limited") from None
            if exc.code in {401, 403}:
                raise ProviderRetryableError("razorpay_credentials_or_permissions_rejected") from None
            if exc.code == 409:
                raise AmbiguousProviderOutcome("razorpay_idempotency_conflict_or_in_progress") from None
            if exc.code == 400 and "another payment operation is in progress" in description:
                raise ProviderRetryableError("razorpay_payment_operation_busy") from None
            if exc.code == 400 and "duplicate receipt" in description:
                raise AmbiguousProviderOutcome("razorpay_duplicate_receipt_requires_lookup") from None
            if exc.code >= 500 or exc.code in {408, 425}:
                raise AmbiguousProviderOutcome("razorpay_server_outcome_unknown") from None
            if method == "POST":
                raise ProviderPermanentError("razorpay_request_rejected") from None
            if exc.code in {400, 404} and "/refunds" not in path:
                raise ProviderPermanentError("razorpay_payment_lookup_rejected") from None
            raise RuntimeError("razorpay_lookup_rejected") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            if method == "POST":
                raise AmbiguousProviderOutcome("razorpay_transport_outcome_unknown") from None
            raise RuntimeError("razorpay_lookup_transport_unavailable") from None

        if len(raw) > _MAX_RESPONSE_BYTES:
            if method == "POST":
                raise AmbiguousProviderOutcome("razorpay_response_too_large")
            raise RuntimeError("razorpay_lookup_response_too_large")
        try:
            result = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            if method == "POST":
                raise AmbiguousProviderOutcome("razorpay_invalid_response")
            raise RuntimeError("razorpay_lookup_invalid_response") from None
        if type(result) is not dict:
            if method == "POST":
                raise AmbiguousProviderOutcome("razorpay_response_not_object")
            raise RuntimeError("razorpay_lookup_response_not_object")
        return result

    @staticmethod
    def _map_refund_status(
        refund: dict[str, Any],
        *,
        expected_payment_id: str,
        expected_amount: int,
        expected_receipt: str,
        expected_currency: str | None,
    ) -> ProviderLookupResult:
        if type(refund) is not dict:
            return ProviderLookupResult("UNKNOWN")
        refund_id = refund.get("id")
        payment_id = refund.get("payment_id")
        amount = refund.get("amount")
        receipt = refund.get("receipt")
        currency = refund.get("currency")
        if (
            type(currency) is not str
            or not re.fullmatch(r"[A-Z]{3}", currency)
            or (expected_currency is not None and currency != expected_currency)
            or type(refund_id) is not str
            or not _REFUND_ID.fullmatch(refund_id)
            or type(payment_id) is not str
            or payment_id != expected_payment_id
            or type(amount) is not int
            or amount != expected_amount
            or type(receipt) is not str
            or receipt != expected_receipt
        ):
            return ProviderLookupResult("UNKNOWN")
        status = refund.get("status")
        if status == "processed":
            return ProviderLookupResult("SUCCEEDED", refund_id, refund)
        if status == "pending":
            return ProviderLookupResult("PENDING", refund_id, refund)
        if status == "failed":
            return ProviderLookupResult("FAILED", refund_id, refund)
        return ProviderLookupResult("UNKNOWN", refund_id, refund)

    def execute(
        self,
        *,
        operation: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> ProviderExecutionResult:
        self._validate_operation(operation)
        payment_id, amount, notes = self._validate_request(
            payload=payload,
            idempotency_key=idempotency_key,
        )

        # Recover an earlier request before considering a new POST. This is
        # critical after a timeout or worker crash: a processed refund may
        # leave the payment itself in the fully-refunded state.
        prior = self.lookup_by_idempotency_key(
            operation=operation,
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if prior.status == "SUCCEEDED":
            return ProviderExecutionResult(
                provider_reference=prior.provider_reference or "",
                response=prior.response or {},
                status="SUCCEEDED",
            )
        if prior.status == "PENDING":
            return ProviderExecutionResult(
                provider_reference=prior.provider_reference or "",
                response=prior.response or {},
                status="PENDING",
            )
        if prior.status == "FAILED":
            return ProviderExecutionResult(
                provider_reference=prior.provider_reference or "",
                response=prior.response or {},
                status="FAILED",
            )
        if prior.status != "NOT_FOUND":
            raise AmbiguousProviderOutcome("razorpay_existing_refund_lookup_inconclusive")

        payment_path = "/v1/payments/" + urllib.parse.quote(payment_id, safe="")
        payment = self._request("GET", payment_path)
        if payment.get("id") != payment_id:
            raise AmbiguousProviderOutcome("razorpay_payment_preflight_id_mismatch")
        payment_status = payment.get("status")
        if payment_status == "refunded":
            # The payment appears fully refunded but this operation's exact
            # receipt was not found in the refund list. Treat this as
            # inconsistent provider evidence, not a confirmed failed refund.
            raise AmbiguousProviderOutcome("razorpay_payment_refunded_without_matching_receipt")
        if payment_status != "captured":
            raise ProviderPermanentError("razorpay_payment_not_captured")
        captured_amount = payment.get("amount")
        already_refunded = payment.get("amount_refunded")
        if (
            type(captured_amount) is not int
            or captured_amount <= 0
            or type(already_refunded) is not int
            or already_refunded < 0
            or already_refunded > captured_amount
        ):
            raise AmbiguousProviderOutcome("razorpay_payment_amount_fields_invalid")
        if amount > captured_amount - already_refunded:
            raise ProviderPermanentError("razorpay_refund_exceeds_unrefunded_capture")
        currency = payment.get("currency")
        if type(currency) is not str or not re.fullmatch(r"[A-Z]{3}", currency):
            raise AmbiguousProviderOutcome("razorpay_payment_currency_missing")
        if self.expected_currency is not None and currency != self.expected_currency:
            raise ProviderPermanentError("razorpay_payment_currency_not_allowed")

        request_body: dict[str, Any] = {
            "amount": amount,
            "receipt": idempotency_key,
            "speed": "normal",
        }
        if notes:
            request_body["notes"] = notes
        path = "/v1/payments/" + urllib.parse.quote(payment_id, safe="") + "/refund"
        response = self._request(
            "POST",
            path,
            body=request_body,
            idempotency_key=idempotency_key,
        )
        mapped = self._map_refund_status(
            response,
            expected_payment_id=payment_id,
            expected_amount=amount,
            expected_receipt=idempotency_key,
            expected_currency=self.expected_currency,
        )
        if mapped.status == "UNKNOWN" or not mapped.provider_reference:
            raise AmbiguousProviderOutcome("razorpay_refund_response_did_not_match_request")
        return ProviderExecutionResult(
            provider_reference=mapped.provider_reference,
            response=response,
            status=mapped.status,
        )

    def lookup_by_idempotency_key(
        self,
        *,
        operation: str,
        idempotency_key: str,
        payload: dict[str, Any],
    ) -> ProviderLookupResult:
        self._validate_operation(operation)
        payment_id, amount, _notes = self._validate_request(
            payload=payload,
            idempotency_key=idempotency_key,
        )
        path = "/v1/payments/" + urllib.parse.quote(payment_id, safe="") + "/refunds"
        skip = 0
        for _page in range(self.max_lookup_pages):
            query = urllib.parse.urlencode({"count": 100, "skip": skip})
            collection = self._request("GET", path + "?" + query)
            items = collection.get("items")
            if type(items) is not list or len(items) > 100:
                return ProviderLookupResult("UNKNOWN")
            matches = [
                item for item in items
                if type(item) is dict and item.get("receipt") == idempotency_key
            ]
            if len(matches) > 1:
                return ProviderLookupResult("UNKNOWN")
            if matches:
                return self._map_refund_status(
                    matches[0],
                    expected_payment_id=payment_id,
                    expected_amount=amount,
                    expected_receipt=idempotency_key,
                    expected_currency=self.expected_currency,
                )
            if len(items) < 100:
                return ProviderLookupResult("NOT_FOUND")
            skip += len(items)
        return ProviderLookupResult("UNKNOWN")
