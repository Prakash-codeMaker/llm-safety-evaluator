"""Tests for independently verified Stripe refund evidence and durable replay handling."""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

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
from ghostcap_v06.stripe_store import SQLiteStripeEvidenceStore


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
        self.event_reads = 0
        self.refund_reads = 0
        self.payment_intent_reads = 0

    def retrieve_payment_intent(self, payment_intent_id):
        self.payment_intent_reads += 1
        if payment_intent_id != PAYMENT_INTENT_ID:
            raise AssertionError("unexpected PaymentIntent ID")
        return copy.deepcopy(self.payment_intent)

    def retrieve_event(self, event_id):
        self.event_reads += 1
        if event_id != EVENT_ID:
            raise AssertionError("unexpected event ID")
        return copy.deepcopy(self.event)

    def retrieve_refund(self, refund_id):
        self.refund_reads += 1
        if refund_id != REFUND_ID:
            raise AssertionError("unexpected refund ID")
        return copy.deepcopy(self.refund)


class StripeRefundObserverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp.name) / "stripe-evidence.sqlite3"
        self.store = SQLiteStripeEvidenceStore(self.database_path)
        self.api = FakeStripeAPI()
        self.raw_body, self.signature = signed_webhook()
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key_pem = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.adapter = self.make_adapter(self.store, self.api)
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

    def tearDown(self):
        self.temp.cleanup()

    def make_adapter(self, store, api):
        return StripeRefundObserverAdapter(
            api,
            store=store,
            webhook_secret=WEBHOOK_SECRET,
            observer_id="stripe-test-observer",
            key_id="stripe-test-key",
            signer=self.private_key.sign,
        )

    def ingest(self, body=None, header=None):
        return self.adapter.ingest_webhook(
            self.raw_body if body is None else body,
            self.signature if header is None else header,
            now=NOW,
        )

    def complete(self, adapter=None, checkpoint=None):
        return (adapter or self.adapter).complete_call(
            checkpoint_id=(checkpoint or self.checkpoint)["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )

    def test_valid_refund_emits_receipt_verified_by_pinned_public_key(self):
        self.ingest()
        result = self.complete()
        self.assertEqual(result["status"], "verified_succeeded")
        self.assertTrue(result["effect_observed"])
        self.assertEqual(result["refund"]["id"], REFUND_ID)
        effects = verify_effect_observer_receipt(
            result["receipt"],
            self.call_event,
            self.result_event,
            trusted_public_keys={"stripe-test-key": self.public_key_pem},
            expected_run_id=RUN_ID,
        )
        self.assertEqual(effects[0]["path"], "stripe.refunds." + REFUND_ID)

    def test_tampered_webhook_body_is_rejected_before_persistence(self):
        tampered = self.raw_body.replace(b'"amount":1250', b'"amount":1251')
        with self.assertRaises(StripeWebhookSignatureError):
            self.ingest(tampered, self.signature)
        self.assertEqual(self.store.webhook_count(), 0)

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

    def test_duplicate_delivery_of_same_event_is_idempotent(self):
        first = self.ingest()
        second = self.ingest()
        self.assertFalse(first["duplicate_delivery"])
        self.assertTrue(second["duplicate_delivery"])
        self.assertEqual(self.store.webhook_count(), 1)

    def test_same_event_id_with_different_body_is_rejected(self):
        self.ingest()
        changed = event_object()
        changed["data"]["object"]["amount"] = 1251
        body, header = signed_webhook(changed)
        with self.assertRaisesRegex(StripeEvidenceError, "different raw body"):
            self.ingest(body, header)

    def test_wrong_idempotency_key_in_provider_readback_is_rejected(self):
        self.ingest()
        self.api.event["request"]["idempotency_key"] = "different-key"
        with self.assertRaisesRegex(StripeEvidenceError, "idempotency key"):
            self.complete()

    def test_missing_correlation_metadata_in_refund_readback_is_rejected(self):
        self.ingest()
        self.api.refund["metadata"].pop("ghostcap_call_id")
        with self.assertRaisesRegex(StripeEvidenceError, "correlation metadata"):
            self.complete()

    def test_refund_amount_mismatch_is_rejected(self):
        self.ingest()
        self.api.refund["amount"] = 1251
        self.api.event["data"]["object"]["amount"] = 1251
        with self.assertRaisesRegex(StripeEvidenceError, "amount"):
            self.complete()

    def test_event_api_readback_mismatch_is_rejected(self):
        self.ingest()
        self.api.event["id"] = "evt_different"
        with self.assertRaisesRegex(StripeEvidenceError, "Event API read-back"):
            self.complete()

    def test_refund_resource_id_mismatch_is_rejected(self):
        self.ingest()
        self.api.refund["id"] = "re_different"
        with self.assertRaisesRegex(StripeEvidenceError, "Refund API read-back"):
            self.complete()

    def test_call_event_must_match_pre_action_observer_snapshot(self):
        self.ingest()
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

    def test_completed_checkpoint_retry_returns_identical_persisted_receipt(self):
        self.ingest()
        first = self.complete()
        second = self.complete()
        self.assertEqual(first, second)
        self.assertEqual(self.api.refund_reads, 1)

    def test_checkpoint_and_receipt_survive_adapter_restart(self):
        self.ingest()
        first = self.complete()
        reopened_store = SQLiteStripeEvidenceStore(self.database_path)
        restarted = self.make_adapter(reopened_store, self.api)
        restarted.begin_run(run_id=RUN_ID)
        resumed_checkpoint = restarted.begin_call(
            run_id=RUN_ID,
            call_id=CALL_ID,
            tool="stripe.refunds.create",
            arguments=self.arguments,
        )
        self.assertEqual(resumed_checkpoint["checkpoint_id"], self.checkpoint["checkpoint_id"])
        self.assertTrue(resumed_checkpoint["already_completed"])
        second = self.complete(adapter=restarted, checkpoint=resumed_checkpoint)
        self.assertEqual(first, second)
        self.assertEqual(self.api.refund_reads, 1)

    def test_pending_checkpoint_survives_restart_and_completes_after_webhook_arrives(self):
        with self.assertRaisesRegex(StripeEvidenceError, "remains pending"):
            self.complete()
        checkpoint_id = self.checkpoint["checkpoint_id"]
        reopened = SQLiteStripeEvidenceStore(self.database_path)
        restarted = self.make_adapter(reopened, self.api)
        restarted.begin_run(run_id=RUN_ID)
        resumed_checkpoint = restarted.begin_call(
            run_id=RUN_ID,
            call_id=CALL_ID,
            tool="stripe.refunds.create",
            arguments=self.arguments,
        )
        self.assertEqual(resumed_checkpoint["checkpoint_id"], checkpoint_id)
        self.assertFalse(resumed_checkpoint["already_completed"])
        self.adapter.ingest_webhook(self.raw_body, self.signature, now=NOW)
        result = self.complete(adapter=restarted, checkpoint=resumed_checkpoint)
        self.assertEqual(result["status"], "verified_succeeded")

    def test_event_cannot_be_claimed_by_a_second_call(self):
        self.ingest()
        first = self.complete()
        self.assertEqual(first["status"], "verified_succeeded")
        other_run = "run-456"
        other_call = "call-456"
        self.adapter.begin_run(run_id=other_run)
        args = copy.deepcopy(self.arguments)
        args["ghostcap_idempotency_key"] = "different-idempotency"
        args["metadata"] = {
            "ghostcap_run_id": other_run,
            "ghostcap_call_id": other_call,
            "ghostcap_idempotency_key": "different-idempotency",
        }
        other_checkpoint = self.adapter.begin_call(
            run_id=other_run,
            call_id=other_call,
            tool="stripe.refunds.create",
            arguments=args,
        )
        with self.assertRaisesRegex(StripeEvidenceError, "no verified Stripe refund webhook"):
            self.adapter.complete_call(
                checkpoint_id=other_checkpoint["checkpoint_id"],
                call_event={
                    "call_id": other_call,
                    "tool": "stripe.refunds.create",
                    "arguments": args,
                    "state_before": other_checkpoint["state_before"],
                },
                result_event=self.result_event,
            )

    def test_capabilities_declare_per_call_replay_protection_but_not_run_completeness(self):
        caps = self.adapter.capabilities
        self.assertTrue(caps.supports_replay_protection)
        self.assertTrue(caps.supports_per_call_observation)
        self.assertFalse(caps.supports_run_finalization)
        self.assertFalse(caps.supports_negative_effect_assertions)
        self.assertEqual(caps.effect_scopes, ("stripe.refund",))

    def test_database_file_permissions_are_restrictive(self):
        mode = stat.S_IMODE(self.database_path.stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_live_mode_mismatch_is_rejected(self):
        event = event_object()
        event["livemode"] = True
        body, header = signed_webhook(event)
        self.adapter.ingest_webhook(body, header, now=NOW)
        with self.assertRaisesRegex(StripeEvidenceError, "test/live mode"):
            self.complete()


if __name__ == "__main__":
    unittest.main()
