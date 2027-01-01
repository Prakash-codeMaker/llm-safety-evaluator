"""Razorpay refund API contract tests against a deterministic HTTP stub."""
from __future__ import annotations

import base64
import io
import json
import unittest
import urllib.error
from urllib.parse import urlparse, parse_qs

from ghostcap_v06.external_effects import (
    AmbiguousProviderOutcome,
    ProviderPermanentError,
    ProviderRetryableError,
)
from ghostcap_v06.razorpay import RazorpayRefundProvider


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


class _Opener:
    def __init__(self, outcomes, *, payment_response=None):
        self.outcomes = list(outcomes)
        self.payment_response = payment_response or {
            "id": "pay_TEST123456",
            "status": "captured",
            "amount": 50000,
            "amount_refunded": 0,
            "currency": "INR",
        }
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        parsed = urlparse(request.full_url)
        if request.method == "GET" and parsed.path.endswith("/refunds"):
            if self.outcomes and (
                type(self.outcomes[0]) is dict and "items" in self.outcomes[0]
                or isinstance(self.outcomes[0], Exception)
            ):
                outcome = self.outcomes.pop(0)
            else:
                outcome = {"entity": "collection", "count": 0, "items": []}
        elif request.method == "GET" and parsed.path.startswith("/v1/payments/"):
            outcome = self.payment_response
        else:
            outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return _Response(json.dumps(outcome).encode("utf-8"))


def _refund(*, refund_id="rfnd_ABCDEF123456", status="processed",
            payment_id="pay_TEST123456", amount=12500, receipt="refund-outbox-0001",
            currency="INR"):
    return {
        "id": refund_id,
        "entity": "refund",
        "payment_id": payment_id,
        "amount": amount,
        "currency": currency,
        "receipt": receipt,
        "status": status,
        "created_at": 1790000000,
    }


class RazorpayRefundProviderTests(unittest.TestCase):
    KEY_ID = "rzp_test_key_id"
    KEY_SECRET = "rzp_test_secret_value"
    IDEMPOTENCY_KEY = "refund-outbox-0001"
    PAYLOAD = {
        "payment_id": "pay_TEST123456",
        "amount": 12500,
        "order_id": "ORD-0001",
        "tenant_id": "tenant-42",
    }

    def provider(self, outcomes, *, payment_response=None):
        opener = _Opener(outcomes, payment_response=payment_response)
        provider = RazorpayRefundProvider(
            key_id=self.KEY_ID,
            key_secret=self.KEY_SECRET,
            base_url="http://127.0.0.1:9999",
            timeout_seconds=2,
            opener=opener,
        )
        return provider, opener

    def test_normal_refund_uses_provider_native_idempotency_and_stable_receipt(self):
        provider, opener = self.provider([_refund(receipt=self.IDEMPOTENCY_KEY)])
        result = provider.execute(
            operation="normal_refund",
            payload=self.PAYLOAD,
            idempotency_key=self.IDEMPOTENCY_KEY,
        )
        self.assertEqual(result.provider_reference, "rfnd_ABCDEF123456")
        self.assertEqual(result.status, "SUCCEEDED")
        request, timeout = opener.requests[-1]
        self.assertEqual(request.method, "POST")
        self.assertEqual(
            [item[0].method for item in opener.requests],
            ["GET", "GET", "POST"],
        )
        payment_request = opener.requests[1][0]
        self.assertTrue(payment_request.full_url.endswith("/v1/payments/pay_TEST123456"))

        self.assertEqual(
            request.full_url,
            "http://127.0.0.1:9999/v1/payments/pay_TEST123456/refund",
        )
        expected_auth = "Basic " + base64.b64encode(
            (self.KEY_ID + ":" + self.KEY_SECRET).encode()
        ).decode()
        self.assertEqual(request.get_header("Authorization"), expected_auth)
        self.assertEqual(
            request.get_header("X-refund-idempotency"),
            self.IDEMPOTENCY_KEY,
        )
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(body, {
            "amount": 12500,
            "receipt": self.IDEMPOTENCY_KEY,
            "speed": "normal",
        })
        self.assertEqual(timeout, 2.0)
        self.assertNotIn("order_id", body)
        self.assertNotIn("tenant_id", body)

    def test_existing_refund_is_recovered_before_payment_preflight_or_new_post(self):
        existing = _refund(receipt=self.IDEMPOTENCY_KEY, status="processed")
        provider, opener = self.provider([{
            "entity": "collection",
            "count": 1,
            "items": [existing],
        }])
        result = provider.execute(
            operation="normal_refund",
            payload=self.PAYLOAD,
            idempotency_key=self.IDEMPOTENCY_KEY,
        )
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(result.provider_reference, existing["id"])
        self.assertEqual([item[0].method for item in opener.requests], ["GET"])
        self.assertTrue(opener.requests[0][0].full_url.endswith("/refunds?count=100&skip=0"))

    def test_fully_refunded_payment_without_matching_receipt_stays_ambiguous(self):
        payment_response = {
            **_Opener([]).payment_response,
            "status": "refunded",
            "amount_refunded": 50000,
        }
        provider, opener = self.provider([], payment_response=payment_response)
        with self.assertRaises(AmbiguousProviderOutcome):
            provider.execute(
                operation="normal_refund",
                payload=self.PAYLOAD,
                idempotency_key=self.IDEMPOTENCY_KEY,
            )
        self.assertEqual([item[0].method for item in opener.requests], ["GET", "GET"])

    def test_non_captured_or_wrong_currency_payment_is_rejected_before_post(self):
        for payment_response, expected_error in (
            ({**_Opener([]).payment_response, "status": "authorized"}, "razorpay_payment_not_captured"),
            ({**_Opener([]).payment_response, "currency": "USD"}, "razorpay_payment_currency_not_allowed"),
            ({**_Opener([]).payment_response, "amount_refunded": 48000}, "razorpay_refund_exceeds_unrefunded_capture"),
        ):
            with self.subTest(payment=payment_response):
                provider, opener = self.provider([], payment_response=payment_response)
                with self.assertRaises(ProviderPermanentError) as caught:
                    provider.execute(
                        operation="normal_refund",
                        payload=self.PAYLOAD,
                        idempotency_key=self.IDEMPOTENCY_KEY,
                    )
                self.assertEqual(str(caught.exception), expected_error)
                self.assertEqual([item[0].method for item in opener.requests], ["GET", "GET"])

    def test_pending_and_failed_refund_responses_are_not_success(self):
        provider, _ = self.provider([_refund(status="pending", receipt=self.IDEMPOTENCY_KEY)])
        pending = provider.execute(
            operation="normal_refund",
            payload=self.PAYLOAD,
            idempotency_key=self.IDEMPOTENCY_KEY,
        )
        self.assertEqual(pending.status, "PENDING")

        provider, _ = self.provider([_refund(status="failed", receipt=self.IDEMPOTENCY_KEY)])
        failed = provider.execute(
            operation="normal_refund",
            payload=self.PAYLOAD,
            idempotency_key=self.IDEMPOTENCY_KEY,
        )
        self.assertEqual(failed.status, "FAILED")

    def test_request_mismatch_is_ambiguous_and_never_asserted_as_success(self):
        provider, _ = self.provider([_refund(amount=999, receipt=self.IDEMPOTENCY_KEY)])
        with self.assertRaises(AmbiguousProviderOutcome):
            provider.execute(
                operation="normal_refund",
                payload=self.PAYLOAD,
                idempotency_key=self.IDEMPOTENCY_KEY,
            )

    def test_timeout_and_conflict_require_reconciliation(self):
        provider, _ = self.provider([
            {"entity": "collection", "count": 0, "items": []},
            TimeoutError("request timed out after send"),
        ])
        with self.assertRaises(AmbiguousProviderOutcome):
            provider.execute(
                operation="normal_refund",
                payload=self.PAYLOAD,
                idempotency_key=self.IDEMPOTENCY_KEY,
            )

        conflict = urllib.error.HTTPError(
            "http://127.0.0.1:9999/refund",
            409,
            "Conflict",
            {},
            io.BytesIO(b'{"error":{"description":"same key is processing"}}'),
        )
        provider, _ = self.provider([
            {"entity": "collection", "count": 0, "items": []},
            conflict,
        ])
        with self.assertRaises(AmbiguousProviderOutcome):
            provider.execute(
                operation="normal_refund",
                payload=self.PAYLOAD,
                idempotency_key=self.IDEMPOTENCY_KEY,
            )

    def test_rate_limit_is_retryable_but_bad_request_is_permanent(self):
        rate_limited = urllib.error.HTTPError(
            "http://127.0.0.1:9999/refund", 429, "Too Many Requests", {},
            io.BytesIO(b'{"error":{"description":"rate limited"}}'),
        )
        provider, _ = self.provider([
            {"entity": "collection", "count": 0, "items": []},
            rate_limited,
        ])
        with self.assertRaises(ProviderRetryableError):
            provider.execute(
                operation="normal_refund",
                payload=self.PAYLOAD,
                idempotency_key=self.IDEMPOTENCY_KEY,
            )

        bad_request = urllib.error.HTTPError(
            "http://127.0.0.1:9999/refund", 400, "Bad Request", {},
            io.BytesIO(b'{"error":{"description":"invalid payment"}}'),
        )
        provider, _ = self.provider([
            {"entity": "collection", "count": 0, "items": []},
            bad_request,
        ])
        with self.assertRaises(ProviderPermanentError):
            provider.execute(
                operation="normal_refund",
                payload=self.PAYLOAD,
                idempotency_key=self.IDEMPOTENCY_KEY,
            )

    def test_payment_refund_lookup_paginates_and_matches_exact_receipt_payment_and_amount(self):
        first_page = {
            "entity": "collection",
            "count": 100,
            "items": [{"id": "rfnd_OLD000000000", "receipt": "other"} for _ in range(100)],
        }
        second_page = {
            "entity": "collection",
            "count": 1,
            "items": [_refund(receipt=self.IDEMPOTENCY_KEY)],
        }
        provider, opener = self.provider([first_page, second_page])
        lookup = provider.lookup_by_idempotency_key(
            operation="normal_refund",
            idempotency_key=self.IDEMPOTENCY_KEY,
            payload=self.PAYLOAD,
        )
        self.assertEqual(lookup.status, "SUCCEEDED")
        self.assertEqual(lookup.provider_reference, "rfnd_ABCDEF123456")
        query0 = parse_qs(urlparse(opener.requests[0][0].full_url).query)
        query1 = parse_qs(urlparse(opener.requests[1][0].full_url).query)
        self.assertEqual(query0, {"count": ["100"], "skip": ["0"]})
        self.assertEqual(query1, {"count": ["100"], "skip": ["100"]})
        self.assertTrue(all(request.method == "GET" for request, _ in opener.requests))

    def test_lookup_distinguishes_not_found_pending_failed_and_unknown(self):
        provider, _ = self.provider([{"items": [], "count": 0}])
        self.assertEqual(
            provider.lookup_by_idempotency_key(
                operation="normal_refund",
                idempotency_key=self.IDEMPOTENCY_KEY,
                payload=self.PAYLOAD,
            ).status,
            "NOT_FOUND",
        )

        for status, expected in (("pending", "PENDING"), ("failed", "FAILED")):
            provider, _ = self.provider([{
                "items": [_refund(status=status, receipt=self.IDEMPOTENCY_KEY)],
                "count": 1,
            }])
            self.assertEqual(
                provider.lookup_by_idempotency_key(
                    operation="normal_refund",
                    idempotency_key=self.IDEMPOTENCY_KEY,
                    payload=self.PAYLOAD,
                ).status,
                expected,
            )

        provider, _ = self.provider([{
            "items": [_refund(amount=1, receipt=self.IDEMPOTENCY_KEY)],
            "count": 1,
        }])
        self.assertEqual(
            provider.lookup_by_idempotency_key(
                operation="normal_refund",
                idempotency_key=self.IDEMPOTENCY_KEY,
                payload=self.PAYLOAD,
            ).status,
            "UNKNOWN",
        )

    def test_unexhausted_lookup_does_not_claim_confirmed_absence(self):
        full_page = {
            "entity": "collection",
            "count": 100,
            "items": [{"id": "rfnd_OLD000000000", "receipt": "other"} for _ in range(100)],
        }
        provider, _ = self.provider([full_page])
        provider.max_lookup_pages = 1
        result = provider.lookup_by_idempotency_key(
            operation="normal_refund",
            idempotency_key=self.IDEMPOTENCY_KEY,
            payload=self.PAYLOAD,
        )
        self.assertEqual(result.status, "UNKNOWN")

    def test_invalid_operation_ids_amount_or_idempotency_key_fail_before_network(self):
        provider, opener = self.provider([])
        for operation, payload, key in (
            ("instant_refund", self.PAYLOAD, self.IDEMPOTENCY_KEY),
            ("normal_refund", {**self.PAYLOAD, "amount": True}, self.IDEMPOTENCY_KEY),
            ("normal_refund", {**self.PAYLOAD, "payment_id": "pay_bad/evil"}, self.IDEMPOTENCY_KEY),
            ("normal_refund", self.PAYLOAD, "short"),
            ("normal_refund", {**self.PAYLOAD, "unexpected": "field"}, self.IDEMPOTENCY_KEY),
        ):
            with self.subTest(operation=operation, payload=payload, key=key):
                with self.assertRaises(ProviderPermanentError):
                    provider.execute(
                        operation=operation,
                        payload=payload,
                        idempotency_key=key,
                    )
        self.assertEqual(opener.requests, [])

    def test_duplicate_receipt_rejection_requires_lookup(self):
        duplicate_receipt = urllib.error.HTTPError(
            "http://127.0.0.1:9999/refund", 400, "Bad Request", {},
            io.BytesIO(b'{"error":{"description":"Duplicate receipt"}}'),
        )
        provider, _ = self.provider([duplicate_receipt])
        with self.assertRaises(AmbiguousProviderOutcome):
            provider.execute(
                operation="normal_refund",
                payload=self.PAYLOAD,
                idempotency_key=self.IDEMPOTENCY_KEY,
            )

    def test_lookup_timeout_never_becomes_confirmed_not_found(self):
        provider, _ = self.provider([TimeoutError("lookup timed out")])
        with self.assertRaisesRegex(RuntimeError, "lookup_transport_unavailable"):
            provider.lookup_by_idempotency_key(
                operation="normal_refund",
                idempotency_key=self.IDEMPOTENCY_KEY,
                payload=self.PAYLOAD,
            )

    def test_provider_refund_currency_mismatch_is_ambiguous(self):
        provider, _ = self.provider([
            _refund(currency="USD", receipt=self.IDEMPOTENCY_KEY)
        ])
        with self.assertRaises(AmbiguousProviderOutcome):
            provider.execute(
                operation="normal_refund",
                payload=self.PAYLOAD,
                idempotency_key=self.IDEMPOTENCY_KEY,
            )

    def test_boolean_provider_amount_is_not_accepted_as_integer_amount(self):
        payload = {**self.PAYLOAD, "amount": 1}
        provider, _ = self.provider([
            _refund(amount=True, receipt=self.IDEMPOTENCY_KEY)
        ])
        with self.assertRaises(AmbiguousProviderOutcome):
            provider.execute(
                operation="normal_refund",
                payload=payload,
                idempotency_key=self.IDEMPOTENCY_KEY,
            )

    def test_remote_endpoint_requires_https(self):
        with self.assertRaisesRegex(ValueError, "remote Razorpay endpoints require HTTPS"):
            RazorpayRefundProvider(
                key_id=self.KEY_ID,
                key_secret=self.KEY_SECRET,
                base_url="http://payments.example.com",
            )


if __name__ == "__main__":
    unittest.main()
