"""Tests for independently verified Stripe refund evidence."""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import time
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.provenance import verify_effect_observer_receipt
from ghostcap_v06.stripe_evidence import (
    StripeEvidenceError,
    StripeReadOnlyAPI,
    StripeRefundObserverAdapter,
    StripeWebhookSignatureError,
    verify_stripe_webhook,
)


WEBHOOK_SECRET = "whsec_test_endpoint_secret"
IDEMPOTENCY_KEY = "ghostcap-refund-call-123"
RUN_ID = "run-123"
CALL_ID = "call-123"
PAYMENT_INTENT_ID = "pi_123"
REFUND_ID = "re_123"
EVENT_ID = "evt_123"
NOW = int(time.time())


def refund_object():
    return {
        "id": REFUND_ID,
        "object": "refund",
        "amount": 1250,
        "currency": "usd",
        "payment_intent": PAYMENT_INTENT_ID,
        "charge": "ch_123",
        "status": "succeeded",
        "metadata": {
            "ghostcap_run_id": RUN_ID,
            "ghostcap_call_id": CALL_ID,
            "ghostcap_idempotency_key": IDEMPOTENCY_KEY,
        },
    }


def event_object():
    return {
        "id": EVENT_ID,
        "object": "event",
        "type": "refund.created",
        "created": NOW,
        "livemode": False,
        "request": {"id": "req_123", "idempotency_key": IDEMPOTENCY_KEY},
        "data": {"object": refund_object()},
    }


def signed_webhook(event=None, *, timestamp=None, body_override=None):
    body = body_override if body_override is not None else json.dumps(
        event or event_object(), separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    stamp = NOW if timestamp is None else timestamp
    digest = hmac.new(
        WEBHOOK_SECRET.encode("utf-8"),
        str(stamp).encode("ascii") + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    return body, f"t={stamp},v1={digest},destination=we_123"


class FakeStripeAPI(StripeReadOnlyAPI):
    def __init__(self):
        self.livemode = False
        self.payment_intent = {
            "id": PAYMENT_INTENT_ID,
            "object": "payment_intent",
            "amount": 5000,
            "amount_received": 5000,
            "amount_capturable": 0,
            "currency": "usd",
            "status": "succeeded",
            "latest_charge": "ch_123",
        }
        self.event = event_object()
        self.refund = refund_object()

    def retrieve_payment_intent(self, payment_intent_id):
        if payment_intent_id != PAYMENT_INTENT_ID:
            raise AssertionError("unexpected PaymentIntent ID")
        return copy.deepcopy(self.payment_intent)

    def retrieve_event(self, event_id):
        if event_id != EVENT_ID:
            raise AssertionError("unexpected event ID")
        return copy.deepcopy(self.event)

    def retrieve_refund(self, refund_id):
        if refund_id != REFUND_ID:
            raise AssertionError("unexpected refund ID")
        return copy.deepcopy(self.refund)


class StripeRefundObserverTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeStripeAPI()
        self.raw_body, self.signature = signed_webhook()
        self.webhook_calls = []

        def webhook_lookup(run_id, call_id):
            self.webhook_calls.append((run_id, call_id))
            return self.raw_body, self.signature

        self.private_key = Ed25519PrivateKey.generate()
        self.public_key_pem = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.adapter = StripeRefundObserverAdapter(
            self.api,
            webhook_secret=WEBHOOK_SECRET,
            observer_id="stripe-test-observer",
            key_id="stripe-test-key",
            signer=self.private_key.sign,
            webhook_lookup=webhook_lookup,
        )
        self.arguments = {
            "payment_intent": PAYMENT_INTENT_ID,
            "amount": 1250,
            "currency": "usd",
            "ghostcap_idempotency_key": IDEMPOTENCY_KEY,
            "metadata": {
                "ghostcap_run_id": RUN_ID,
                "ghostcap_call_id": CALL_ID,
                "ghostcap_idempotency_key": IDEMPOTENCY_KEY,
            },
        }
        self.adapter.begin_run(run_id=RUN_ID)
        self.checkpoint = self.adapter.begin_call(
            run_id=RUN_ID,
            call_id=CALL_ID,
            tool="stripe.refunds.create",
            arguments=self.arguments,
        )
        self.call_event = {
            "call_id": CALL_ID,
            "tool": "stripe.refunds.create",
            "arguments": copy.deepcopy(self.arguments),
            "state_before": copy.deepcopy(self.checkpoint["state_before"]),
        }
        self.result_event = {
            "ok": True,
            "result": {"refund_id": REFUND_ID, "status": "succeeded"},
        }

    def complete(self):
        return self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )

    def test_valid_refund_emits_receipt_verified_by_pinned_public_key(self):
        result = self.complete()
        self.assertEqual(result["status"], "verified_succeeded")
        self.assertTrue(result["effect_observed"])
        self.assertEqual(result["refund"]["id"], REFUND_ID)
        self.assertEqual(self.webhook_calls, [(RUN_ID, CALL_ID)])
        effects = verify_effect_observer_receipt(
            result["receipt"],
            self.call_event,
            self.result_event,
            trusted_public_keys={"stripe-test-key": self.public_key_pem},
            expected_run_id=RUN_ID,
        )
        self.assertEqual(effects[0]["path"], "stripe.refunds." + REFUND_ID)

    def test_tampered_webhook_body_is_rejected(self):
        self.raw_body = self.raw_body.replace(b'"amount":1250', b'"amount":1251')
        with self.assertRaises(StripeWebhookSignatureError):
            self.complete()

    def test_stale_webhook_timestamp_is_rejected(self):
        body, header = signed_webhook(timestamp=NOW - 600)
        with self.assertRaises(StripeWebhookSignatureError):
            verify_stripe_webhook(
                body, header, WEBHOOK_SECRET, tolerance_seconds=300, now=NOW
            )

    def test_unknown_header_fields_and_multiple_v1_signatures_are_accepted(self):
        body, header = signed_webhook()
        _, valid = header.split("v1=", 1)
        digest = valid.split(",", 1)[0]
        parsed = verify_stripe_webhook(
            body,
            f"secret=untrusted,t={NOW},v1={'0' * 64},v1={digest},payload=ignored",
            WEBHOOK_SECRET,
            now=NOW,
        )
        self.assertEqual(parsed.event_id, EVENT_ID)

    def test_duplicate_signature_timestamp_is_rejected(self):
        _, header = signed_webhook()
        digest = header.split("v1=", 1)[1].split(",", 1)[0]
        with self.assertRaises(StripeWebhookSignatureError):
            verify_stripe_webhook(
                self.raw_body,
                f"t={NOW},t={NOW},v1={digest}",
                WEBHOOK_SECRET,
                now=NOW,
            )

    def test_wrong_idempotency_key_is_rejected(self):
        event = event_object()
        event["request"]["idempotency_key"] = "different-key"
        self.raw_body, self.signature = signed_webhook(event)
        self.api.event = copy.deepcopy(event)
        with self.assertRaisesRegex(StripeEvidenceError, "idempotency key"):
            self.complete()

    def test_missing_correlation_metadata_is_rejected(self):
        self.api.refund["metadata"].pop("ghostcap_call_id")
        self.api.event["data"]["object"]["metadata"].pop("ghostcap_call_id")
        self.raw_body, self.signature = signed_webhook(self.api.event)
        with self.assertRaisesRegex(StripeEvidenceError, "correlation metadata"):
            self.complete()

    def test_refund_amount_mismatch_is_rejected(self):
        self.api.refund["amount"] = 1251
        self.api.event["data"]["object"]["amount"] = 1251
        self.raw_body, self.signature = signed_webhook(self.api.event)
        with self.assertRaisesRegex(StripeEvidenceError, "amount"):
            self.complete()

    def test_event_api_readback_mismatch_is_rejected(self):
        self.api.event["id"] = "evt_different"
        with self.assertRaisesRegex(StripeEvidenceError, "Event API read-back"):
            self.complete()

    def test_refund_resource_id_mismatch_is_rejected(self):
        self.api.refund["id"] = "re_different"
        with self.assertRaisesRegex(StripeEvidenceError, "Refund API read-back"):
            self.complete()

    def test_call_event_must_match_pre_action_observer_snapshot(self):
        self.call_event["state_before"]["stripe"]["payment_intents"][PAYMENT_INTENT_ID]["status"] = "forged"
        with self.assertRaisesRegex(StripeEvidenceError, "state_before"):
            self.complete()

    def test_run_finalization_is_explicitly_unknown(self):
        result = self.adapter.finalize_run(run_id=RUN_ID, trace_sha256="0" * 64)
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["receipt"])
        self.assertFalse(result["supports_negative_effect_assertions"])
        self.assertFalse(self.adapter.capabilities.supports_run_finalization)
        self.assertFalse(self.adapter.capabilities.supports_negative_effect_assertions)

    def test_checkpoint_cannot_be_consumed_twice(self):
        self.complete()
        with self.assertRaisesRegex(StripeEvidenceError, "already been consumed"):
            self.complete()

    def test_live_mode_mismatch_is_rejected(self):
        event = event_object()
        event["livemode"] = True
        self.raw_body, self.signature = signed_webhook(event)
        self.api.event = copy.deepcopy(event)
        with self.assertRaisesRegex(StripeEvidenceError, "test/live mode"):
            self.complete()


if __name__ == "__main__":
    unittest.main()
