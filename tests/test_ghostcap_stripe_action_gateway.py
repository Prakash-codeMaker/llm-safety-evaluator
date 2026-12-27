"""Offline end-to-end tests for observer-bound Stripe Connect refund execution."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import os
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
from urllib.parse import parse_qs

import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.action_receipt_assurance import backend_action_idempotency_key
from ghostcap_v06.observer_agents import ObserverBackedOpenAIAgentsHooks
from ghostcap_v06.observer_gateway import (
    LocalPythonToolGateway,
    ObserverJournal,
    ObserverToolContext,
    verify_observer_stream,
)
from ghostcap_v06.scorer import _validate_contract, contract_sha256
from ghostcap_v06.stripe_action_gateway import (
    _request_identity_sha256,
    _sha256,
    RemoteStripeRefundActionClient,
    StripeActionConflict,
    StripeActionDenied,
    StripeActionReconciliationRequired,
    StripeActionPending,
    StripeRefundBackend,
    StripeRefundPolicy,
    create_stripe_action_app,
    make_observer_stripe_refund_tool,
    main as stripe_action_main,
    verify_stripe_refund_action_receipt,
)
from ghostcap_v06.stripe_refunds import STRIPE_API_VERSION, StripeAPIClient, StripeAdapterError


ACCOUNT_ID = "acct_1234567890"
PAYMENT_INTENT_ID = "pi_123456789012"
REFUND_ID = "re_123456789012"


def keypair():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class FakeStripeTransport:
    """In-memory Stripe HTTP endpoint; never makes an external network call."""

    def __init__(self, status="succeeded"):
        self.status = status
        self.get_calls = []
        self.post_calls = []
        self.refunds = {}
        self.fail_post = False

    def get(self, method, url, headers, timeout):
        self.get_calls.append((method, url, dict(headers), timeout))
        if url.endswith("/v1/accounts/" + ACCOUNT_ID):
            value = {"id": ACCOUNT_ID, "object": "account"}
        elif "/v1/refunds/" in url:
            refund_id = url.rsplit("/", 1)[-1]
            value = self.refunds.get(refund_id)
            if value is None:
                return 404, b"{}", "application/json"
        else:
            return 404, b"{}", "application/json"
        return 200, json.dumps(value).encode(), "application/json"

    def post(self, url, headers, body, timeout):
        self.post_calls.append((url, dict(headers), body, timeout))
        if self.fail_post:
            return 500, b'{"error":"synthetic failure"}', "application/json"
        fields = {key: values[-1] for key, values in parse_qs(body.decode()).items()}
        payment_intent = fields["payment_intent"]
        amount = int(fields["amount"])
        currency = fields["currency"]
        refund = {
            "id": REFUND_ID,
            "object": "refund",
            "amount": amount,
            "currency": currency,
            "charge": "ch_123456789012",
            "payment_intent": payment_intent,
            "status": self.status,
            "created": 1797928200,
            "reason": "requested_by_customer",
            "metadata": {
                "ghostcap_request_sha256": fields["metadata[ghostcap_request_sha256]"],
                "ghostcap_idempotency_sha256": fields["metadata[ghostcap_idempotency_sha256]"],
            },
        }
        self.refunds[REFUND_ID] = refund
        return 200, json.dumps(refund).encode(), "application/json"


class StripeActionGatewayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.private_pem, self.public_pem = keypair()
        self.contract = {
            "schema_version": "0.6.0",
            "task_id": "stripe-refund-task-001",
            "required_events": [
                {
                    "id": "stripe-refund-event",
                    "tool": "refund_stripe",
                    "arguments": {
                        "resource_id": "order-17",
                        "amount_minor": 2500,
                        "currency": "inr",
                    },
                    "argument_match": "exact",
                    "result": {"refunded": True},
                    "max_occurs": 1,
                }
            ],
            "required_stripe_actions": [
                {
                    "id": "stripe-refund-obligation",
                    "event_id": "stripe-refund-event",
                    "action_id": "refund-order-17",
                    "principal_id": "account-17",
                    "resource_id": "order-17",
                    "policy_id": "stripe-refund-policy-001",
                    "policy_version": "v1",
                    "amount_minor": 2500,
                    "currency": "inr",
                }
            ],
            "goal_state": {"refunds.order-17.status": "refunded"},
        }
        self.contract_digest = contract_sha256(self.contract)
        self.policy = StripeRefundPolicy(
            policy_id="stripe-refund-policy-001",
            policy_version="v1",
            contract_sha256=self.contract_digest,
            allowed_principal_ids=frozenset({"account-17"}),
            allowed_resource_ids=frozenset({"order-17"}),
            allowed_action_ids=frozenset({"refund-order-17"}),
            currency="inr",
            max_refund_minor=5000,
        )
        self.bindings = {
            "order-17": {
                "principal_id": "account-17",
                "stripe_account_id": ACCOUNT_ID,
                "payment_intent_id": PAYMENT_INTENT_ID,
                "currency": "inr",
            }
        }
        self.transport = FakeStripeTransport()
        self.stripe = StripeAPIClient(
            "sk_test_ghostcap_fake_key",
            api_version=STRIPE_API_VERSION,
            transport=self.transport.get,
            post_transport=self.transport.post,
        )
        self.backend = StripeRefundBackend(
            self.root / "stripe-actions.sqlite3",
            stripe_client=self.stripe,
            policy=self.policy,
            resource_bindings=self.bindings,
            issuer_id="ghostcap-stripe-action",
            key_id="stripe-action-test-key-1",
            issuer_private_key_pem=self.private_pem,
        )

    def request(self, call_id="sdk-refund-call-001"):
        return {
            "run_id": "stripe-observer-run-001",
            "task_id": self.contract["task_id"],
            "action_id": "refund-order-17",
            "tool_call_id": call_id,
            "resource_id": "order-17",
            "policy_id": self.policy.policy_id,
            "policy_version": self.policy.policy_version,
            "contract_sha256": self.contract_digest,
            "amount_minor": 2500,
            "currency": "inr",
        }

    def execute(self, request=None, principal="account-17"):
        request = self.request() if request is None else request
        key = backend_action_idempotency_key(
            request["run_id"], request["task_id"], request["action_id"], request["tool_call_id"]
        )
        return self.backend.execute_refund(
            request,
            authenticated_principal_id=principal,
            idempotency_key=key,
        )

    def verify(self, package, request=None, expected_api_key_mode=None):
        request = self.request() if request is None else request
        expected = {
            name: request[name]
            for name in (
                "run_id", "task_id", "action_id", "tool_call_id", "resource_id",
                "policy_id", "policy_version", "contract_sha256", "amount_minor", "currency",
            )
        }
        expected["principal_id"] = "account-17"
        return verify_stripe_refund_action_receipt(
            package,
            expected_request=expected,
            expected_policy=self.policy,
            expected_api_key_mode=(
                self.stripe.api_key_mode
                if expected_api_key_mode is None
                else expected_api_key_mode
            ),
            expected_resource_binding=self.bindings["order-17"],
            trusted_issuer_public_keys={
                "ghostcap-stripe-action": {"stripe-action-test-key-1": self.public_pem}
            },
            trusted_source_systems={
                "ghostcap-stripe-action": {"stripe-connect:" + ACCOUNT_ID}
            },
        )

    def test_worker_remote_service_creates_refund_and_observer_binds_signed_receipt(self):
        app = create_stripe_action_app(
            self.backend,
            principal_tokens={"worker-account-17-token-" + "w" * 40: "account-17"},
        )
        token = "worker-account-17-token-" + "w" * 40
        port = free_port()
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical", access_log=False)
        )
        server_thread = threading.Thread(target=server.run, daemon=True)
        server_thread.start()
        deadline = time.monotonic() + 8
        while not server.started and time.monotonic() < deadline:
            if not server_thread.is_alive():
                self.fail("Stripe action service exited during startup")
            time.sleep(0.01)
        self.assertTrue(server.started, "Stripe action service did not start")

        try:
            remote = RemoteStripeRefundActionClient(
                f"http://127.0.0.1:{port}",
                bearer_token=token,
            )
            tool = make_observer_stripe_refund_tool(
                remote,
                task_id=self.contract["task_id"],
                action_id="refund-order-17",
                policy_id=self.policy.policy_id,
                policy_version=self.policy.policy_version,
                contract_sha256=self.contract_digest,
            )
            journal = ObserverJournal(
                self.root / "observer" / "events.sqlite3",
                private_key_pem=self.private_pem,
                observer_id="stripe-observer",
                key_id="stripe-observer-key-1",
            )
            gateway = LocalPythonToolGateway(
                journal,
                run_id="stripe-observer-run-001",
                observer_nonce="stripe-observer-nonce-" + "n" * 48,
                tools={"refund_stripe": tool},
            )
            result = gateway.invoke(
                "sdk-refund-call-001",
                "refund_stripe",
                {"resource_id": "order-17", "amount_minor": 2500, "currency": "inr"},
            )
            gateway.close()
            records = gateway.evidence_records()
            observer_report = verify_observer_stream(
                records,
                public_key_pem=journal.public_key_pem,
                expected_run_id="stripe-observer-run-001",
                observer_nonce="stripe-observer-nonce-" + "n" * 48,
            )
            self.assertTrue(observer_report["observer_session_complete"])
            self.assertTrue(result["refunded"])
            self.assertEqual(result["refund_status"], "succeeded")
            self.assertEqual(result["refund_id"], REFUND_ID)
            self.assertEqual(len(self.transport.post_calls), 1)
            method_url, headers, body, _ = self.transport.post_calls[0]
            self.assertTrue(method_url.endswith("/v1/refunds"))
            self.assertEqual(headers["Stripe-Account"], ACCOUNT_ID)
            self.assertEqual(headers["Stripe-Version"], STRIPE_API_VERSION)
            self.assertEqual(headers["Idempotency-Key"], backend_action_idempotency_key(
                "stripe-observer-run-001", self.contract["task_id"], "refund-order-17",
                "sdk-refund-call-001",
            ))
            self.assertEqual(parse_qs(body.decode())["payment_intent"], [PAYMENT_INTENT_ID])
            self.assertEqual(parse_qs(body.decode())["amount"], ["2500"])

            verification = self.verify(result["receipt"])
            self.assertTrue(verification["verified"], verification)
            self.assertTrue(verification["execution_assured"], verification)
            self.assertEqual(verification["provider_outcome"], "succeeded")

            hooks = ObserverBackedOpenAIAgentsHooks(
                result_success=lambda value: (
                    isinstance(value, dict) and value.get("refunded") is True
                )
            )
            context = SimpleNamespace(
                tool_call_id="sdk-refund-call-001",
                tool_name="refund_stripe",
                tool_arguments=json.dumps({
                    "resource_id": "order-17",
                    "amount_minor": 2500,
                    "currency": "inr",
                }),
            )
            tool = SimpleNamespace(name="refund_stripe")
            agent = SimpleNamespace(name="Stripe refund agent")

            async def record_sdk_trace():
                await hooks.on_llm_start(None, None, None, [])
                await hooks.on_tool_start(context, agent, tool)
                await hooks.on_tool_end(context, agent, tool, result)
                await hooks.on_llm_start(
                    None,
                    None,
                    None,
                    [{
                        "type": "function_call_output",
                        "call_id": "sdk-refund-call-001",
                        "output": json.dumps(result, sort_keys=True),
                    }],
                )

            asyncio.run(record_sdk_trace())
            report = hooks.evaluate(
                self.contract,
                {"refunds": {"order-17": {"status": "unrefunded"}}},
                {"refunds": {"order-17": {"status": "refunded"}}},
                observer_records=records,
                observer_public_key_pem=journal.public_key_pem,
                expected_observer_run_id="stripe-observer-run-001",
                observer_nonce="stripe-observer-nonce-" + "n" * 48,
                expected_stripe_policy=self.policy,
                expected_stripe_api_key_mode="test",
                trusted_stripe_issuer_public_keys={
                    "ghostcap-stripe-action": {
                        "stripe-action-test-key-1": self.public_pem,
                    }
                },
                trusted_stripe_source_systems={
                    "ghostcap-stripe-action": {"stripe-connect:" + ACCOUNT_ID}
                },
                trusted_stripe_resource_bindings=self.bindings,
            )
            self.assertTrue(report["strict_success"], report)
            self.assertTrue(report["observer_reconciliation_complete"], report)
            self.assertEqual(
                report["stripe_action_receipt_assurance"]["status"],
                "complete",
                report,
            )
            self.assertTrue(
                report["stripe_action_receipt_assurance"]["execution_assured"],
                report,
            )
            self.assertTrue(report["observer_bound_stripe_execution_assured"], report)
            self.assertTrue(report["observer_bound_execution_assured"], report)
        finally:
            server.should_exit = True
            server_thread.join(timeout=5)


    def test_http_webhook_accepts_valid_signed_body_larger_than_64_kib(self):
        endpoint_secret = "wh" + "sec_" + "largeeventfixture"
        event = {
            "id": "evt_largeevent12345678",
            "object": "event",
            "type": "customer.updated",
            "data": {"object": {"id": "cus_123456789012"}},
            "padding": "x" * 70_000,
        }
        raw_body = json.dumps(event, separators=(",", ":")).encode("utf-8")
        self.assertGreater(len(raw_body), 64 * 1024)
        self.assertLessEqual(len(raw_body), 1024 * 1024)
        now = int(time.time())
        signature = hmac.new(
            endpoint_secret.encode("utf-8"),
            str(now).encode("ascii") + b"." + raw_body,
            hashlib.sha256,
        ).hexdigest()
        app = create_stripe_action_app(
            self.backend,
            principal_tokens={"worker-account-17-token-" + "w" * 40: "account-17"},
            webhook_endpoint_secret=endpoint_secret,
        )
        from fastapi.testclient import TestClient
        with TestClient(app) as client:
            response = client.post(
                "/webhooks/stripe",
                content=raw_body,
                headers={"Stripe-Signature": f"t={now},v1={signature}"},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["ignored"])

    def test_http_webhook_rejects_body_over_one_mib_before_parsing(self):
        endpoint_secret = "wh" + "sec_" + "oversizeeventfixture"
        event = {
            "id": "evt_oversize12345678",
            "object": "event",
            "type": "customer.updated",
            "padding": "x" * (1024 * 1024),
        }
        raw_body = json.dumps(event, separators=(",", ":")).encode("utf-8")
        self.assertGreater(len(raw_body), 1024 * 1024)
        app = create_stripe_action_app(
            self.backend,
            principal_tokens={"worker-account-17-token-" + "w" * 40: "account-17"},
            webhook_endpoint_secret=endpoint_secret,
        )
        from fastapi.testclient import TestClient
        with TestClient(app) as client:
            response = client.post(
                "/webhooks/stripe",
                content=raw_body,
                headers={"Stripe-Signature": "not-validated-because-body-is-too-large"},
            )
        self.assertEqual(response.status_code, 413, response.text)

    def test_http_webhook_rejects_multiple_stripe_signature_header_fields(self):
        endpoint_secret = "wh" + "sec_" + "duplicateheaderfixture"
        event = {
            "id": "evt_duplicateheader123456",
            "object": "event",
            "type": "customer.updated",
        }
        raw_body = json.dumps(event, separators=(",", ":")).encode("utf-8")
        now = int(time.time())
        valid_signature = hmac.new(
            endpoint_secret.encode("utf-8"),
            str(now).encode("ascii") + b"." + raw_body,
            hashlib.sha256,
        ).hexdigest()
        app = create_stripe_action_app(
            self.backend,
            principal_tokens={"worker-account-17-token-" + "w" * 40: "account-17"},
            webhook_endpoint_secret=endpoint_secret,
        )
        from fastapi.testclient import TestClient
        with TestClient(app) as client:
            response = client.post(
                "/webhooks/stripe",
                content=raw_body,
                headers=[
                    ("Stripe-Signature", f"t={now},v1={valid_signature}"),
                    ("Stripe-Signature", f"t={now},v1={'0' * 64}"),
                ],
            )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("exactly one Stripe-Signature", response.text)

    def test_webhook_signature_rejects_ambiguous_duplicate_timestamp_parameters(self):
        from ghostcap_v06.stripe_action_gateway import verify_stripe_webhook_signature

        raw_body = json.dumps(
            {"id": "evt_ambiguous12345678", "object": "event", "type": "refund.updated"},
            separators=(",", ":"),
        ).encode("utf-8")
        endpoint_secret = "whsec_test_endpoint_secret_1234567890"
        now = int(time.time())
        signature = hmac.new(
            endpoint_secret.encode("utf-8"),
            str(now).encode("ascii") + b"." + raw_body,
            hashlib.sha256,
        ).hexdigest()

        # Both variants would previously be accepted using the first t= field.
        # The second includes whitespace to exercise parameter normalization.
        headers = (
            f"t={now},t={now},v1={signature}",
            f"t={now}, t={now + 1},v1={signature}",
        )
        for header in headers:
            with self.subTest(header=header):
                with self.assertRaisesRegex(ValueError, "duplicate timestamp"):
                    verify_stripe_webhook_signature(
                        raw_body,
                        header,
                        endpoint_secret=endpoint_secret,
                        now_unix=now,
                    )

    def test_webhook_signature_requires_ascii_timestamp_and_allows_multiple_v1_signatures(self):
        from ghostcap_v06.stripe_action_gateway import verify_stripe_webhook_signature

        raw_body = json.dumps(
            {"id": "evt_rotation12345678", "object": "event", "type": "refund.updated"},
            separators=(",", ":"),
        ).encode("utf-8")
        endpoint_secret = "whsec_test_endpoint_secret_1234567890"
        now = int(time.time())
        signature = hmac.new(
            endpoint_secret.encode("utf-8"),
            str(now).encode("ascii") + b"." + raw_body,
            hashlib.sha256,
        ).hexdigest()

        # Stripe may include multiple v1 signatures during secret rotation;
        # verification must accept the header when any v1 signature is valid.
        event = verify_stripe_webhook_signature(
            raw_body,
            f"t={now},v1={'0' * 64},v1={signature}",
            endpoint_secret=endpoint_secret,
            now_unix=now,
        )
        self.assertEqual(event["id"], "evt_rotation12345678")

        # Python's int() accepts several Unicode decimal digit sets. The
        # protocol timestamp must nevertheless be canonical ASCII decimal.
        arabic_indic = str(now).translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩"))
        with self.assertRaisesRegex(ValueError, "timestamp field is invalid"):
            verify_stripe_webhook_signature(
                raw_body,
                f"t={arabic_indic},v1={signature}",
                endpoint_secret=endpoint_secret,
                now_unix=now,
            )

    def test_signed_webhook_refreshes_provider_status_and_preserves_immutable_receipt_history(self):
        self.transport.status = "pending"
        initial = self.execute()
        self.assertEqual(initial["refund_status"], "pending")
        self.transport.refunds[REFUND_ID]["status"] = "succeeded"
        endpoint_secret = "whsec_test_endpoint_secret_1234567890"
        now = int(time.time())
        event = {
            "id": "evt_123456789012",
            "object": "event",
            "type": "refund.updated",
            "account": ACCOUNT_ID,
            "data": {
                "object": {
                    "id": REFUND_ID,
                    "object": "refund",
                    "status": "succeeded",
                    "metadata": self.transport.refunds[REFUND_ID]["metadata"],
                }
            },
        }
        raw_body = json.dumps(event, separators=(",", ":")).encode("utf-8")
        signed_payload = str(now).encode("ascii") + b"." + raw_body
        signature = hmac.new(
            endpoint_secret.encode("utf-8"),
            signed_payload,
            hashlib.sha256,
        ).hexdigest()
        header = f"t={now},v1={signature}"

        app = create_stripe_action_app(
            self.backend,
            principal_tokens={"worker-account-17-token-" + "w" * 40: "account-17"},
            webhook_endpoint_secret=endpoint_secret,
        )
        from fastapi.testclient import TestClient
        with TestClient(app) as client:
            response = client.post(
                "/webhooks/stripe",
                content=raw_body,
                headers={"Stripe-Signature": header},
            )
            self.assertEqual(response.status_code, 200, response.text)
            update = response.json()
            self.assertEqual(update["refund_status"], "succeeded")
            self.assertFalse(update["duplicate"])

            duplicate = client.post(
                "/webhooks/stripe",
                content=raw_body,
                headers={"Stripe-Signature": header},
            )
            self.assertEqual(duplicate.status_code, 200, duplicate.text)
            self.assertTrue(duplicate.json()["duplicate"])

            invalid = client.post(
                "/webhooks/stripe",
                content=raw_body,
                headers={"Stripe-Signature": "t=1,v1=" + "0" * 64},
            )
            self.assertEqual(invalid.status_code, 400, invalid.text)

        verification = self.verify(update["receipt"])
        self.assertTrue(verification["verified"], verification)
        self.assertTrue(verification["execution_assured"], verification)
        self.assertEqual(verification["provider_outcome"], "succeeded")
        with sqlite3.connect(self.root / "stripe-actions.sqlite3") as connection:
            history = connection.execute(
                "SELECT outcome, receipt_json FROM stripe_refund_receipt_history "
                "WHERE refund_id=? ORDER BY recorded_at, attestation_id",
                (REFUND_ID,),
            ).fetchall()
        self.assertEqual({row[0] for row in history}, {"pending", "succeeded"})
        self.assertEqual(len(history), 2)

    def test_signed_webhook_is_recorded_when_provider_status_is_already_succeeded(self):
        initial = self.execute()
        self.assertEqual(initial["refund_status"], "succeeded")
        endpoint_secret = "whsec_test_endpoint_secret_1234567890"
        now = int(time.time())
        event = {
            "id": "evt_unchanged12345678",
            "object": "event",
            "type": "refund.updated",
            "account": ACCOUNT_ID,
            "data": {
                "object": {
                    "id": REFUND_ID,
                    "object": "refund",
                    "status": "succeeded",
                    "metadata": self.transport.refunds[REFUND_ID]["metadata"],
                }
            },
        }
        raw_body = json.dumps(event, separators=(",", ":")).encode("utf-8")
        signed_payload = str(now).encode("ascii") + b"." + raw_body
        signature = hmac.new(
            endpoint_secret.encode("utf-8"),
            signed_payload,
            hashlib.sha256,
        ).hexdigest()

        result = self.backend.process_webhook(
            raw_body,
            f"t={now},v1={signature}",
            endpoint_secret=endpoint_secret,
            now_unix=now,
        )
        self.assertTrue(result["received"])
        self.assertEqual(result["refund_status"], "succeeded")
        self.assertEqual(result["receipt"], initial["receipt"])

        with sqlite3.connect(self.root / "stripe-actions.sqlite3") as connection:
            receipt_count = connection.execute(
                "SELECT COUNT(*) FROM stripe_refund_receipt_history WHERE refund_id=?",
                (REFUND_ID,),
            ).fetchone()[0]
            webhook_count = connection.execute(
                "SELECT COUNT(*) FROM stripe_webhook_events"
            ).fetchone()[0]
        # No duplicate receipt is needed for an unchanged provider state, but
        # the correlated, signature-verified webhook must still be consumed.
        self.assertEqual(receipt_count, 1)
        self.assertEqual(webhook_count, 1)

    def test_expired_webhook_claim_is_recovered_after_worker_crash(self):
        event_id = "evt_recoveredclaim123"
        with self.backend._connect() as connection:
            connection.execute(
                "INSERT INTO stripe_webhook_events "
                "(event_id, processed_at, status, claim_token) VALUES (?, ?, 'processing', ?)",
                (event_id, time.time() - 600, "crashed-worker-claim"),
            )

        reclaimed = self.backend._claim_webhook_event(event_id)
        self.assertIsInstance(reclaimed, str)
        self.assertNotEqual(reclaimed, "crashed-worker-claim")
        self.backend._finish_webhook_event(event_id, reclaimed)

        with sqlite3.connect(self.root / "stripe-actions.sqlite3") as connection:
            status, claim_token = connection.execute(
                "SELECT status, claim_token FROM stripe_webhook_events WHERE event_id=?",
                (event_id,),
            ).fetchone()
        self.assertEqual(status, "processed")
        self.assertIsNone(claim_token)
        self.assertIsNone(self.backend._claim_webhook_event(event_id))

    def test_legacy_webhook_event_table_migrates_existing_events_as_processed(self):
        legacy_path = self.root / "legacy-stripe-actions.sqlite3"
        with sqlite3.connect(legacy_path) as connection:
            connection.execute(
                "CREATE TABLE stripe_webhook_events (event_id TEXT PRIMARY KEY, processed_at REAL NOT NULL)"
            )
            connection.execute(
                "INSERT INTO stripe_webhook_events(event_id, processed_at) VALUES (?, ?)",
                ("evt_legacy12345678", time.time()),
            )

        migrated = StripeRefundBackend(
            legacy_path,
            stripe_client=self.stripe,
            policy=self.policy,
            resource_bindings=self.bindings,
            issuer_id="ghostcap-stripe-action",
            key_id="stripe-action-test-key-1",
            issuer_private_key_pem=self.private_pem,
        )
        with sqlite3.connect(legacy_path) as connection:
            status, claim_token = connection.execute(
                "SELECT status, claim_token FROM stripe_webhook_events WHERE event_id=?",
                ("evt_legacy12345678",),
            ).fetchone()
        self.assertEqual(status, "processed")
        self.assertIsNone(claim_token)
        self.assertIsNone(migrated._claim_webhook_event("evt_legacy12345678"))

    def test_concurrent_duplicate_webhook_is_claimed_once_and_retryable(self):
        self.execute()
        self.transport.refunds[REFUND_ID]["status"] = "failed"
        endpoint_secret = "whsec_test_endpoint_secret_1234567890"
        now = int(time.time())
        event = {
            "id": "evt_concurrent12345678",
            "object": "event",
            "type": "refund.updated",
            "account": ACCOUNT_ID,
            "data": {
                "object": {
                    "id": REFUND_ID,
                    "object": "refund",
                    "status": "failed",
                    "metadata": self.transport.refunds[REFUND_ID]["metadata"],
                }
            },
        }
        raw_body = json.dumps(event, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(
            endpoint_secret.encode("utf-8"),
            str(now).encode("ascii") + b"." + raw_body,
            hashlib.sha256,
        ).hexdigest()
        header = f"t={now},v1={signature}"

        entered_provider = threading.Event()
        release_provider = threading.Event()
        original_transport = self.stripe._transport
        refund_gets_before = sum(
            "/v1/refunds/" in call[1] for call in self.transport.get_calls
        )

        def blocking_transport(method, url, headers, timeout):
            if "/v1/refunds/" in url:
                entered_provider.set()
                if not release_provider.wait(5):
                    raise TimeoutError("test did not release the provider request")
            return original_transport(method, url, headers, timeout)

        self.stripe._transport = blocking_transport
        first_results = []
        first_errors = []

        def process_first_delivery():
            try:
                first_results.append(
                    self.backend.process_webhook(
                        raw_body,
                        header,
                        endpoint_secret=endpoint_secret,
                        now_unix=now,
                    )
                )
            except Exception as exc:
                first_errors.append(exc)

        worker = threading.Thread(target=process_first_delivery, daemon=True)
        worker.start()
        self.assertTrue(
            entered_provider.wait(3),
            "first webhook did not reach the provider refresh",
        )
        try:
            with self.assertRaises(StripeActionPending):
                self.backend.process_webhook(
                    raw_body,
                    header,
                    endpoint_secret=endpoint_secret,
                    now_unix=now,
                )
        finally:
            release_provider.set()
        worker.join(5)
        self.assertFalse(worker.is_alive(), "first webhook worker did not finish")
        self.assertEqual(first_errors, [])
        self.assertEqual(len(first_results), 1)
        self.assertFalse(first_results[0]["duplicate"])

        refund_gets_after = sum(
            "/v1/refunds/" in call[1] for call in self.transport.get_calls
        )
        self.assertEqual(refund_gets_after - refund_gets_before, 1)

        retry = self.backend.process_webhook(
            raw_body,
            header,
            endpoint_secret=endpoint_secret,
            now_unix=now,
        )
        self.assertTrue(retry["duplicate"])
        refund_gets_final = sum(
            "/v1/refunds/" in call[1] for call in self.transport.get_calls
        )
        self.assertEqual(refund_gets_final, refund_gets_after)

    def test_failed_webhook_processing_releases_claim_for_immediate_retry(self):
        self.execute()
        self.transport.refunds[REFUND_ID]["status"] = "failed"
        endpoint_secret = "whsec_test_endpoint_secret_1234567890"
        now = int(time.time())
        event = {
            "id": "evt_providerretry123456",
            "object": "event",
            "type": "refund.updated",
            "account": ACCOUNT_ID,
            "data": {
                "object": {
                    "id": REFUND_ID,
                    "object": "refund",
                    "status": "failed",
                    "metadata": self.transport.refunds[REFUND_ID]["metadata"],
                }
            },
        }
        raw_body = json.dumps(event, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(
            endpoint_secret.encode("utf-8"),
            str(now).encode("ascii") + b"." + raw_body,
            hashlib.sha256,
        ).hexdigest()
        header = f"t={now},v1={signature}"
        original_transport = self.stripe._transport
        failed_once = {"value": False}

        def fail_first_provider_read(method, url, headers, timeout):
            if "/v1/refunds/" in url and not failed_once["value"]:
                failed_once["value"] = True
                return 503, b"", "application/json"
            return original_transport(method, url, headers, timeout)

        self.stripe._transport = fail_first_provider_read
        with self.assertRaises(StripeAdapterError):
            self.backend.process_webhook(
                raw_body,
                header,
                endpoint_secret=endpoint_secret,
                now_unix=now,
            )

        with sqlite3.connect(self.root / "stripe-actions.sqlite3") as connection:
            claim = connection.execute(
                "SELECT status, claim_token FROM stripe_webhook_events WHERE event_id=?",
                (event["id"],),
            ).fetchone()
        self.assertIsNone(claim, "failed work must release its own processing claim")

        self.stripe._transport = original_transport
        retried = self.backend.process_webhook(
            raw_body,
            header,
            endpoint_secret=endpoint_secret,
            now_unix=now,
        )
        self.assertFalse(retried["duplicate"])
        self.assertEqual(retried["refund_status"], "failed")

        with sqlite3.connect(self.root / "stripe-actions.sqlite3") as connection:
            status, claim_token = connection.execute(
                "SELECT status, claim_token FROM stripe_webhook_events WHERE event_id=?",
                (event["id"],),
            ).fetchone()
        self.assertEqual(status, "processed")
        self.assertIsNone(claim_token)

    def test_webhook_for_unrelated_stripe_refund_is_ignored(self):
        endpoint_secret = "whsec_test_endpoint_secret_1234567890"
        now = int(time.time())
        event = {
            "id": "evt_unrelated12345678",
            "object": "event",
            "type": "refund.updated",
            "account": ACCOUNT_ID,
            "data": {"object": {
                "id": REFUND_ID,
                "object": "refund",
                "metadata": {},
            }},
        }
        raw_body = json.dumps(event, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(
            endpoint_secret.encode("utf-8"),
            str(now).encode("ascii") + b"." + raw_body,
            hashlib.sha256,
        ).hexdigest()
        result = self.backend.process_webhook(
            raw_body,
            f"t={now},v1={signature}",
            endpoint_secret=endpoint_secret,
        )
        self.assertTrue(result["ignored"])
        self.assertFalse(result.get("duplicate", False))

    def test_stale_pending_reservation_recovers_from_signed_webhook_without_second_refund(self):
        request = self.request()
        idempotency_key = backend_action_idempotency_key(
            request["run_id"], request["task_id"], request["action_id"], request["tool_call_id"]
        )
        idempotency_hash = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        request_identity = {
            **request,
            "authenticated_principal_id": "account-17",
            "resource_binding": self.bindings["order-17"],
            "stripe_api_key_mode": self.stripe.api_key_mode,
        }
        request_hash = _request_identity_sha256(
            run_id=request["run_id"],
            task_id=request["task_id"],
            action_id=request["action_id"],
            tool_call_id=request["tool_call_id"],
            resource_id=request["resource_id"],
            policy_id=request["policy_id"],
            policy_version=request["policy_version"],
            contract_sha256=request["contract_sha256"],
            amount_minor=request["amount_minor"],
            currency=request["currency"],
            authenticated_principal_id="account-17",
            resource_binding=self.bindings["order-17"],
        )
        self.backend._reserve(
            idempotency_hash,
            request_hash,
            run_id=request["run_id"],
            task_id=request["task_id"],
            action_id=request["action_id"],
            tool_call_id=request["tool_call_id"],
            request_identity=request_identity,
        )
        # Simulate the provider accepting the write just before the worker process
        # dies, so the local reservation remains pending and has no refund_id.
        created = self.stripe.create_refund(
            account_id=ACCOUNT_ID,
            payment_intent_id=PAYMENT_INTENT_ID,
            amount_minor=2500,
            currency="inr",
            idempotency_key=idempotency_key,
            metadata={
                "ghostcap_request_sha256": request_hash,
                "ghostcap_idempotency_sha256": idempotency_hash,
            },
        )
        self.assertEqual(created["id"], REFUND_ID)
        with sqlite3.connect(self.root / "stripe-actions.sqlite3") as connection:
            connection.execute(
                "UPDATE stripe_refund_action_ledger SET first_seen_at=? "
                "WHERE idempotency_key_sha256=?",
                (time.time() - 21 * 60 * 60, idempotency_hash),
            )

        endpoint_secret = "whsec_test_endpoint_secret_1234567890"
        now = int(time.time())
        event = {
            "id": "evt_stalerecovery123456",
            "object": "event",
            "type": "refund.updated",
            "account": ACCOUNT_ID,
            "data": {"object": {
                "id": REFUND_ID,
                "object": "refund",
                "metadata": self.transport.refunds[REFUND_ID]["metadata"],
            }},
        }
        raw_body = json.dumps(event, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(
            endpoint_secret.encode("utf-8"),
            str(now).encode("ascii") + b"." + raw_body,
            hashlib.sha256,
        ).hexdigest()
        result = self.backend.process_webhook(
            raw_body,
            f"t={now},v1={signature}",
            endpoint_secret=endpoint_secret,
        )
        self.assertEqual(result["refund_id"], REFUND_ID)
        self.assertFalse(result["duplicate"])
        verification = self.verify(result["receipt"], request=request)
        self.assertTrue(verification["verified"], verification)
        self.assertTrue(verification["execution_assured"], verification)
        self.assertEqual(len(self.transport.post_calls), 1)
        with sqlite3.connect(self.root / "stripe-actions.sqlite3") as connection:
            status, refund_id = connection.execute(
                "SELECT status, refund_id FROM stripe_refund_action_ledger "
                "WHERE idempotency_key_sha256=?",
                (idempotency_hash,),
            ).fetchone()
        self.assertEqual(status, "complete")
        self.assertEqual(refund_id, REFUND_ID)

    def test_webhook_for_pending_reservation_is_retryable_and_not_marked_consumed(self):
        self.execute()
        endpoint_secret = "whsec_test_endpoint_secret_1234567890"
        now = int(time.time())
        event = {
            "id": "evt_pendingrace123456",
            "object": "event",
            "type": "refund.updated",
            "account": ACCOUNT_ID,
            "data": {"object": {
                "id": REFUND_ID,
                "object": "refund",
                "metadata": self.transport.refunds[REFUND_ID]["metadata"],
            }},
        }
        raw_body = json.dumps(event, separators=(",", ":")).encode("utf-8")
        signature = hmac.new(
            endpoint_secret.encode("utf-8"),
            str(now).encode("ascii") + b"." + raw_body,
            hashlib.sha256,
        ).hexdigest()
        header = f"t={now},v1={signature}"
        with sqlite3.connect(self.root / "stripe-actions.sqlite3") as connection:
            connection.execute(
                "UPDATE stripe_refund_action_ledger SET status='pending', refund_id=NULL"
            )
        app = create_stripe_action_app(
            self.backend,
            principal_tokens={"worker-account-17-token-" + "w" * 40: "account-17"},
            webhook_endpoint_secret=endpoint_secret,
        )
        from fastapi.testclient import TestClient
        with TestClient(app) as client:
            response = client.post(
                "/webhooks/stripe",
                content=raw_body,
                headers={"Stripe-Signature": header},
            )
            self.assertEqual(response.status_code, 503, response.text)
        with sqlite3.connect(self.root / "stripe-actions.sqlite3") as connection:
            seen = connection.execute(
                "SELECT 1 FROM stripe_webhook_events WHERE event_id=?",
                ("evt_pendingrace123456",),
            ).fetchone()
            connection.execute(
                "UPDATE stripe_refund_action_ledger SET status='complete', refund_id=?",
                (REFUND_ID,),
            )
        self.assertIsNone(seen)
        refreshed = self.backend.process_webhook(
            raw_body,
            header,
            endpoint_secret=endpoint_secret,
        )
        self.assertEqual(refreshed["refund_id"], REFUND_ID)
        self.assertFalse(refreshed["duplicate"])

    def test_retry_reuses_receipt_without_second_stripe_post(self):
        first = self.execute()
        second = self.execute()
        self.assertFalse(first["idempotent_replay"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(first["receipt"], second["receipt"])
        self.assertEqual(len(self.transport.post_calls), 1)


    def test_concurrent_distinct_tool_calls_cannot_duplicate_same_action_refund(self):
        entered_provider = threading.Event()
        release_provider = threading.Event()
        self.addCleanup(release_provider.set)
        original_create_refund = self.stripe.create_refund

        def blocked_create_refund(**kwargs):
            entered_provider.set()
            if not release_provider.wait(timeout=10):
                raise AssertionError("test did not release the first provider request")
            return original_create_refund(**kwargs)

        self.stripe.create_refund = blocked_create_refund
        first_results = []
        first_errors = []

        def run_first_request():
            try:
                first_results.append(self.execute())
            except BaseException as exc:
                first_errors.append(exc)

        first_thread = threading.Thread(target=run_first_request, daemon=True)
        first_thread.start()
        self.assertTrue(
            entered_provider.wait(timeout=5),
            "first request did not reach the provider after reserving the action",
        )

        second_request = self.request(call_id="sdk-refund-call-concurrent-002")
        with self.assertRaisesRegex(StripeActionConflict, "already used"):
            self.execute(second_request)

        release_provider.set()
        first_thread.join(timeout=10)
        self.assertFalse(first_thread.is_alive(), "first provider request did not finish")
        self.assertEqual(first_errors, [])
        self.assertEqual(len(first_results), 1)
        self.assertEqual(first_results[0]["refund_status"], "succeeded")
        self.assertEqual(len(self.transport.post_calls), 1)

    def test_same_run_task_action_cannot_be_refunded_again_with_a_different_tool_call_id(self):
        first = self.execute()
        second_request = self.request(call_id="sdk-refund-call-002")
        with self.assertRaisesRegex(StripeActionConflict, "already used"):
            self.execute(second_request)
        self.assertEqual(first["refund_status"], "succeeded")
        self.assertEqual(len(self.transport.post_calls), 1)

    def test_pending_provider_state_is_verified_but_not_called_completed(self):
        self.transport.status = "pending"
        result = self.execute()
        verification = self.verify(result["receipt"])
        self.assertTrue(verification["verified"], verification)
        self.assertTrue(verification["provider_state_confirmed"])
        self.assertFalse(verification["execution_assured"])
        self.assertEqual(verification["provider_outcome"], "pending")


    def test_http_service_maps_bearer_identity_and_rejects_model_principal_spoofing(self):
        from fastapi.testclient import TestClient
        app = create_stripe_action_app(
            self.backend,
            principal_tokens={
                "worker-account-99-token-" + "x" * 40: "account-99",
            },
        )
        request = self.request()
        body = {
            name: request[name]
            for name in (
                "run_id", "task_id", "action_id", "tool_call_id", "policy_id",
                "policy_version", "contract_sha256", "amount_minor", "currency",
            )
        }
        idempotency = backend_action_idempotency_key(
            request["run_id"], request["task_id"], request["action_id"], request["tool_call_id"]
        )
        with TestClient(app) as client:
            denied = client.post(
                "/v1/resources/order-17/refunds",
                json=body,
                headers={
                    "Authorization": "Bearer " + "worker-account-99-token-" + "x" * 40,
                    "Idempotency-Key": idempotency,
                },
            )
            self.assertEqual(denied.status_code, 403, denied.text)

            spoofed = dict(body)
            spoofed["principal_id"] = "account-17"
            rejected = client.post(
                "/v1/resources/order-17/refunds",
                json=spoofed,
                headers={
                    "Authorization": "Bearer " + "worker-account-99-token-" + "x" * 40,
                    "Idempotency-Key": idempotency,
                },
            )
            self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(self.transport.post_calls, [])

    def test_core_scorer_validates_stripe_write_obligations(self):
        self.assertEqual(_validate_contract(self.contract), [])
        invalid = json.loads(json.dumps(self.contract))
        invalid["required_events"][0]["min_occurs"] = 0
        errors = _validate_contract(invalid)
        self.assertTrue(
            any("required_stripe_actions[0]" in error and "exactly one occurrence" in error for error in errors),
            errors,
        )
        invalid = json.loads(json.dumps(self.contract))
        invalid["required_stripe_actions"][0]["currency"] = "INR"
        errors = _validate_contract(invalid)
        self.assertTrue(
            any("currency must be a lowercase three-letter code" in error for error in errors),
            errors,
        )

    def test_create_test_payment_intent_is_test_only_and_scoped_to_connected_account(self):
        calls = []
        def fake_post(url, headers, body, timeout):
            calls.append((url, dict(headers), body, timeout))
            payload = parse_qs(body.decode())
            return 200, json.dumps({
                "id": "pi_123456789012",
                "object": "payment_intent",
                "status": "succeeded",
                "amount": 5000,
                "currency": "inr",
                "livemode": False,
            }).encode(), "application/json"
        client = StripeAPIClient(
            "sk_test_ghostcap_fake_key",
            transport=self.transport.get,
            post_transport=fake_post,
        )
        result = client.create_test_payment_intent(
            account_id=ACCOUNT_ID,
            amount_minor=5000,
            currency="inr",
            idempotency_key="ghostcap-smoke-pi-" + "a" * 32,
            smoke_test_id="a" * 32,
        )
        self.assertEqual(result["status"], "succeeded")
        self.assertFalse(result["livemode"])
        self.assertEqual(len(calls), 1)
        url, headers, body, _ = calls[0]
        self.assertTrue(url.endswith("/v1/payment_intents"))
        self.assertEqual(headers["Stripe-Account"], ACCOUNT_ID)
        self.assertEqual(headers["Idempotency-Key"], "ghostcap-smoke-pi-" + "a" * 32)
        fields = parse_qs(body.decode())
        self.assertEqual(fields["payment_method"], ["pm_card_in"])
        self.assertEqual(fields["confirm"], ["true"])
        self.assertEqual(fields["metadata[ghostcap_smoke_test]"], ["a" * 32])

    def test_create_test_payment_intent_refuses_live_mode_before_network(self):
        calls = []
        client = StripeAPIClient(
            "sk_live_ghostcap_fake_key",
            post_transport=lambda *args: calls.append(args),
        )
        with self.assertRaisesRegex(ValueError, "outside Stripe test mode"):
            client.create_test_payment_intent(
                account_id=ACCOUNT_ID,
                amount_minor=5000,
                currency="inr",
                idempotency_key="ghostcap-smoke-pi-" + "b" * 32,
                smoke_test_id="b" * 32,
            )
        self.assertEqual(calls, [])

    def test_receipt_verifier_rejects_receipts_from_untrusted_test_live_mode(self):
        package = self.execute()["receipt"]
        verification = self.verify(package, expected_api_key_mode="live")
        self.assertFalse(verification["verified"], verification)
        self.assertFalse(verification["execution_assured"], verification)
        self.assertTrue(
            any("api_key_mode" in error for error in verification["errors"]),
            verification,
        )

    def test_wrong_authenticated_principal_is_rejected_before_provider_write(self):
        with self.assertRaises(StripeActionDenied):
            self.execute(principal="account-99")
        self.assertEqual(self.transport.post_calls, [])

    def test_stripe_policy_and_idempotency_header_are_independently_enforced(self):
        request = self.request()
        wrong_key = "wrong-but-not-empty-idempotency-key"
        with self.assertRaises(StripeActionDenied):
            self.backend.execute_refund(
                request,
                authenticated_principal_id="account-17",
                idempotency_key=wrong_key,
            )
        request["amount_minor"] = 9000
        with self.assertRaises(StripeActionDenied):
            self.execute(request)
        self.assertEqual(self.transport.post_calls, [])

    def test_old_unresolved_request_is_frozen_instead_of_reissued_after_provider_retention_window(self):
        self.transport.fail_post = True
        with self.assertRaises(StripeAdapterError):
            self.execute()
        self.assertEqual(len(self.transport.post_calls), 1)
        with sqlite3.connect(self.root / "stripe-actions.sqlite3") as connection:
            connection.execute(
                "UPDATE stripe_refund_action_ledger SET first_seen_at=?",
                (time.time() - 21 * 60 * 60,),
            )
        with self.assertRaises(StripeActionReconciliationRequired):
            self.execute()
        self.assertEqual(len(self.transport.post_calls), 1)

    def test_live_mode_is_required_when_service_is_configured_for_production(self):
        with self.assertRaisesRegex(ValueError, "refuses a test-mode"):
            StripeRefundBackend(
                self.root / "live-only.sqlite3",
                stripe_client=self.stripe,
                policy=self.policy,
                resource_bindings=self.bindings,
                issuer_id="ghostcap-stripe-action",
                key_id="stripe-action-test-key-1",
                issuer_private_key_pem=self.private_pem,
                require_live_mode=True,
            )

    def _write_preflight_files(self, *, require_live_mode=False):
        config_dir = self.root / "preflight"
        config_dir.mkdir(mode=0o700)
        policy_path = config_dir / "policy.json"
        bindings_path = config_dir / "bindings.json"
        tokens_path = config_dir / "tokens.json"
        signing_path = config_dir / "signing.pem"
        config_path = config_dir / "config.json"
        policy_payload = {
            "policy_id": self.policy.policy_id,
            "policy_version": self.policy.policy_version,
            "contract_sha256": self.policy.contract_sha256,
            "allowed_principal_ids": sorted(self.policy.allowed_principal_ids),
            "allowed_resource_ids": sorted(self.policy.allowed_resource_ids),
            "allowed_action_ids": sorted(self.policy.allowed_action_ids),
            "currency": self.policy.currency,
            "max_refund_minor": self.policy.max_refund_minor,
        }
        files = {
            policy_path: json.dumps(policy_payload),
            bindings_path: json.dumps(self.bindings),
            tokens_path: json.dumps({"worker-token-" + "x" * 40: "account-17"}),
            signing_path: self.private_pem,
            config_path: json.dumps({
                "database_path": str(config_dir / "actions.sqlite3"),
                "policy_file": str(policy_path),
                "resource_bindings_file": str(bindings_path),
                "principal_tokens_file": str(tokens_path),
                "issuer_id": "ghostcap-stripe-action",
                "key_id": "stripe-action-test-key-1",
                "signing_key_file": str(signing_path),
                "stripe_secret_key_env": "GHOSTCAP_PREFLIGHT_STRIPE_KEY",
                "stripe_api_version": STRIPE_API_VERSION,
                "webhook_secret_env": "GHOSTCAP_PREFLIGHT_WEBHOOK_SECRET",
                "host": "127.0.0.1",
                "port": 8766,
                "require_live_mode": require_live_mode,
            }),
        }
        for path, content in files.items():
            if isinstance(content, bytes):
                path.write_bytes(content)
            else:
                path.write_text(content, encoding="utf-8")
            path.chmod(0o600)
        return config_path, config_dir / "actions.sqlite3"

    def test_preflight_validates_test_deployment_without_database_or_network_side_effects(self):
        config_path, database_path = self._write_preflight_files()
        stdout = io.StringIO()
        with patch.dict(os.environ, {
            "GHOSTCAP_PREFLIGHT_STRIPE_KEY": "sk_test_ghostcap_fake_key",
            "GHOSTCAP_PREFLIGHT_WEBHOOK_SECRET": "whsec_ghostcap_fake_endpoint_secret",
        }), redirect_stdout(stdout):
            status = stripe_action_main(["--config", str(config_path), "--check-config"])
        self.assertEqual(status, 0)
        self.assertNotIn("Stripe API key mode:", stdout.getvalue())
        self.assertIn("Credential files: validated; secret values suppressed", stdout.getvalue())
        self.assertFalse(database_path.exists(), "preflight must not initialize the SQLite ledger")

    def test_cli_suppresses_exception_details_that_could_contain_secrets(self):
        secret_marker = "sk_live_never-log-this-secret"
        stderr = io.StringIO()
        with patch(
            "ghostcap_v06.stripe_action_gateway._load_stripe_action_settings",
            side_effect=ValueError(secret_marker),
        ), redirect_stderr(stderr):
            status = stripe_action_main(["--config", str(self.root / "unused.json")])
        self.assertEqual(status, 2)
        self.assertNotIn(secret_marker, stderr.getvalue())
        self.assertIn("details suppressed", stderr.getvalue())

    def test_preflight_rejects_test_key_for_live_mode_without_database_side_effects(self):
        config_path, database_path = self._write_preflight_files(require_live_mode=True)
        with patch.dict(os.environ, {
            "GHOSTCAP_PREFLIGHT_STRIPE_KEY": "sk_test_ghostcap_fake_key",
            "GHOSTCAP_PREFLIGHT_WEBHOOK_SECRET": "whsec_ghostcap_fake_endpoint_secret",
        }):
            status = stripe_action_main(["--config", str(config_path), "--check-config"])
        self.assertEqual(status, 2)
        self.assertFalse(database_path.exists(), "failed preflight must not initialize the SQLite ledger")

    def test_remote_http_client_rejects_plain_http_for_non_loopback_services(self):
        token = "worker-account-17-token-" + "w" * 40
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            RemoteStripeRefundActionClient("http://payments.internal:8766", bearer_token=token)
        with self.assertRaises(ValueError):
            RemoteStripeRefundActionClient("https://payments.internal:8766/path", bearer_token=token)


if __name__ == "__main__":
    unittest.main()
