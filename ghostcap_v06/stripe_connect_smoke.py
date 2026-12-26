"""Opt-in real Stripe Connect test-mode smoke test for GHOSTCAP.

This runner creates one fresh test-mode direct charge with a regional Stripe test
PaymentMethod (pm_card_in by default), submits a full refund through the observer-
backed action tool, verifies both signed evidence streams, and waits for a real
Stripe CLI Connect webhook to be forwarded to the local service.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import socket
import sqlite3
import tempfile
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .observer_agents import ObserverBackedOpenAIAgentsHooks
from .observer_gateway import LocalPythonToolGateway, ObserverJournal, verify_observer_stream
from .stripe_action_gateway import (
    RemoteStripeRefundActionClient,
    StripeRefundBackend,
    StripeRefundPolicy,
    create_stripe_action_app,
    make_observer_stripe_refund_tool,
    verify_stripe_refund_action_receipt,
)
from .stripe_refunds import STRIPE_API_VERSION, StripeAPIClient
from .stripe_3ds_local import run_stripe_3ds_browser_challenge


def _keypair() -> tuple[bytes, bytes]:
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


def _port_is_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
        return True


def _webhook_event_count(database_path: Path) -> int:
    try:
        with sqlite3.connect(database_path, timeout=2.0) as connection:
            row = connection.execute("SELECT COUNT(*) FROM stripe_webhook_events").fetchone()
            return 0 if row is None else int(row[0])
    except sqlite3.Error:
        return 0


def _receipt_history(database_path: Path, refund_id: str) -> list[dict[str, Any]]:
    with sqlite3.connect(database_path, timeout=2.0) as connection:
        rows = connection.execute(
            "SELECT outcome, receipt_json FROM stripe_refund_receipt_history "
            "WHERE refund_id=? ORDER BY recorded_at, attestation_id",
            (refund_id,),
        ).fetchall()
    return [
        {"outcome": outcome, "receipt": json.loads(receipt_json)}
        for outcome, receipt_json in rows
    ]


def run_smoke_test(
    *,
    secret_key: str,
    connected_account_id: str,
    webhook_secret: str,
    port: int = 8766,
    currency: str = "inr",
    amount_minor: int = 5000,
    webhook_timeout: int = 90,
    payment_method: str = "pm_card_in",
    publishable_key: str | None = None,
    authentication_timeout: int = 180,
) -> dict[str, Any]:
    """Run a complete, isolated Connect test-mode refund and webhook exercise."""
    if not secret_key.startswith(("sk_test_", "rk_test_")):
        raise ValueError("only Stripe test-mode secret/restricted keys are accepted")
    if not webhook_secret.startswith("whsec_") or any(ch.isspace() for ch in webhook_secret):
        raise ValueError("a Stripe CLI Connect webhook signing secret is required")
    if not connected_account_id.startswith("acct_"):
        raise ValueError("a connected test account ID is required")
    if type(port) is not int or not (1024 <= port <= 65535):
        raise ValueError("port must be between 1024 and 65535")
    if type(amount_minor) is not int or not (50 <= amount_minor <= 50000):
        raise ValueError("amount_minor must be between 50 and 50000")
    if type(currency) is not str or len(currency) != 3 or not currency.isascii() or not currency.isalpha() or currency.lower() != currency:
        raise ValueError("currency must be a lowercase three-letter code")
    if type(webhook_timeout) is not int or not (10 <= webhook_timeout <= 300):
        raise ValueError("webhook_timeout must be between 10 and 300 seconds")
    requires_3ds = payment_method == "pm_card_threeDSecure2Required"
    if requires_3ds and (
        type(publishable_key) is not str
        or not publishable_key.startswith("pk_test_")
        or any(ch.isspace() for ch in publishable_key)
    ):
        raise ValueError("a Stripe test publishable key is required for the 3DS browser flow")
    if type(authentication_timeout) is not int or not (30 <= authentication_timeout <= 600):
        raise ValueError("authentication_timeout must be between 30 and 600 seconds")
    if not _port_is_available(port):
        raise ValueError(f"127.0.0.1:{port} is already in use")

    stripe = StripeAPIClient(secret_key, api_version=STRIPE_API_VERSION)
    if stripe.api_key_mode != "test":
        raise ValueError("Stripe key mode is not test; refusing to create test data")

    smoke_id = uuid.uuid4().hex
    run_id = "stripe-smoke-run-" + smoke_id
    task_id = "stripe-smoke-task-" + smoke_id
    action_id = "stripe-smoke-refund-" + smoke_id
    obligation_id = "stripe-smoke-obligation-" + smoke_id
    event_id = "stripe-smoke-event-" + smoke_id
    resource_id = "stripe-smoke-resource-" + smoke_id
    principal_id = "stripe-smoke-principal"
    producer_call_id = "stripe-smoke-call-" + smoke_id
    observer_nonce = secrets.token_hex(32)
    bearer_token = secrets.token_hex(32)
    observer_id = "ghostcap-smoke-observer"
    observer_key_id = "observer-" + smoke_id
    issuer_id = "ghostcap-stripe-action"
    issuer_key_id = "stripe-smoke-" + smoke_id

    # The local service and observer are brought up before creating any payment.
    # The placeholder is replaced with the fresh PaymentIntent ID before the tool
    # can be invoked; no existing customer/payment identifier is accepted.

    contract = {
        "schema_version": "0.6.0",
        "task_id": task_id,
        "required_events": [{
            "id": event_id,
            "tool": "refund_stripe",
            "arguments": {
                "resource_id": resource_id,
                "amount_minor": amount_minor,
                "currency": currency,
            },
            "argument_match": "exact",
            "result": {"refunded": True},
            "min_occurs": 1,
            "max_occurs": 1,
        }],
        "required_stripe_actions": [{
            "id": obligation_id,
            "event_id": event_id,
            "action_id": action_id,
            "principal_id": principal_id,
            "resource_id": resource_id,
            "policy_id": "stripe-smoke-policy",
            "policy_version": "v1",
            "amount_minor": amount_minor,
            "currency": currency,
        }],
        "goal_state": {"smoke.refund.status": "succeeded"},
    }
    from .scorer import contract_sha256

    digest = contract_sha256(contract)
    policy = StripeRefundPolicy(
        policy_id="stripe-smoke-policy",
        policy_version="v1",
        contract_sha256=digest,
        allowed_principal_ids=frozenset({principal_id}),
        allowed_resource_ids=frozenset({resource_id}),
        allowed_action_ids=frozenset({action_id}),
        currency=currency,
        max_refund_minor=amount_minor,
    )
    bindings = {
        resource_id: {
            "principal_id": principal_id,
            "stripe_account_id": connected_account_id,
            "payment_intent_id": "pi_ghostcap_smoke_placeholder",
            "currency": currency,
        }
    }

    issuer_private, issuer_public = _keypair()
    observer_private, observer_public = _keypair()

    with tempfile.TemporaryDirectory(prefix="ghostcap-stripe-smoke-") as temporary:
        root = Path(temporary)
        ledger_path = root / "stripe-actions.sqlite3"
        backend = StripeRefundBackend(
            ledger_path,
            stripe_client=stripe,
            policy=policy,
            resource_bindings=bindings,
            issuer_id=issuer_id,
            key_id=issuer_key_id,
            issuer_private_key_pem=issuer_private,
            require_live_mode=False,
        )
        app = create_stripe_action_app(
            backend,
            principal_tokens={bearer_token: principal_id},
            webhook_endpoint_secret=webhook_secret,
        )
        server = uvicorn.Server(uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
            access_log=False,
        ))
        server_thread = threading.Thread(target=server.run, daemon=True)
        server_thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                if not server_thread.is_alive():
                    raise RuntimeError("local Stripe action HTTP service exited during startup")
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("local Stripe action HTTP service did not start")

            remote = RemoteStripeRefundActionClient(
                f"http://127.0.0.1:{port}",
                bearer_token=bearer_token,
            )
            tool = make_observer_stripe_refund_tool(
                remote,
                task_id=task_id,
                action_id=action_id,
                policy_id=policy.policy_id,
                policy_version=policy.policy_version,
                contract_sha256=digest,
            )
            journal = ObserverJournal(
                root / "observer" / "events.sqlite3",
                private_key_pem=observer_private,
                observer_id=observer_id,
                key_id=observer_key_id,
            )
            gateway = LocalPythonToolGateway(
                journal,
                run_id=run_id,
                observer_nonce=observer_nonce,
                tools={"refund_stripe": tool},
            )
            try:
                # Create the test charge only after the local Stripe action
                # service and observer session are ready to accept the refund.
                payment_intent = stripe.create_test_payment_intent(
                    account_id=connected_account_id,
                    amount_minor=amount_minor,
                    currency=currency,
                    idempotency_key="ghostcap-smoke-pi-" + smoke_id,
                    smoke_test_id=smoke_id,
                    payment_method=payment_method,
                    confirm=not requires_3ds,
                )
                if payment_intent["livemode"] is not False:
                    raise RuntimeError("Stripe did not confirm test mode; refund was not attempted")

                if requires_3ds:
                    # The server creates an attached, unconfirmed PaymentIntent.
                    # Stripe.js confirms it in a user-initiated browser gesture
                    # and completes any issuer challenge before the server re-reads
                    # authoritative provider state.
                    auth_status = run_stripe_3ds_browser_challenge(
                        publishable_key=publishable_key or "",
                        connected_account_id=connected_account_id,
                        client_secret=payment_intent["client_secret"],
                        timeout_seconds=authentication_timeout,
                    )
                    if auth_status != "succeeded":
                        raise RuntimeError(
                            "Stripe 3DS authentication did not complete successfully; no refund was attempted"
                        )

                confirmed_payment_intent = stripe.retrieve_payment_intent(
                    connected_account_id,
                    payment_intent["id"],
                )
                if (
                    confirmed_payment_intent["livemode"] is not False
                    or confirmed_payment_intent["status"] != "succeeded"
                    or confirmed_payment_intent["amount"] != amount_minor
                    or confirmed_payment_intent["currency"] != currency
                ):
                    raise RuntimeError(
                        "Stripe did not confirm the expected succeeded test PaymentIntent; no refund was attempted"
                    )
                bindings[resource_id]["payment_intent_id"] = payment_intent["id"]
                backend.resource_bindings[resource_id]["payment_intent_id"] = payment_intent["id"]
                result = gateway.invoke(
                    producer_call_id,
                    "refund_stripe",
                    {
                        "resource_id": resource_id,
                        "amount_minor": amount_minor,
                        "currency": currency,
                    },
                )
            finally:
                gateway.close()
            records = gateway.evidence_records()
            observer_report = verify_observer_stream(
                records,
                public_key_pem=observer_public,
                expected_run_id=run_id,
                observer_nonce=observer_nonce,
            )
            if observer_report.get("observer_session_complete") is not True:
                raise RuntimeError("signed observer stream did not close successfully")
            if result.get("refunded") is not True or result.get("refund_status") != "succeeded":
                raise RuntimeError("Stripe refund did not reach succeeded")

            expected_request = {
                "run_id": run_id,
                "task_id": task_id,
                "action_id": action_id,
                "tool_call_id": producer_call_id,
                "resource_id": resource_id,
                "principal_id": principal_id,
                "policy_id": policy.policy_id,
                "policy_version": policy.policy_version,
                "contract_sha256": digest,
                "amount_minor": amount_minor,
                "currency": currency,
            }
            receipt_report = verify_stripe_refund_action_receipt(
                result["receipt"],
                expected_request=expected_request,
                expected_policy=policy,
                expected_api_key_mode="test",
                expected_resource_binding=bindings[resource_id],
                trusted_issuer_public_keys={
                    issuer_id: {issuer_key_id: issuer_public},
                },
                trusted_source_systems={
                    issuer_id: {"stripe-connect:" + connected_account_id},
                },
            )
            if (
                receipt_report.get("verified") is not True
                or receipt_report.get("execution_assured") is not True
            ):
                raise RuntimeError("GHOSTCAP Stripe refund receipt did not verify as execution-assured")

            # Reconcile the exact tool output (including its receipt) against the
            # signed observer stream and independently pinned Stripe trust inputs.
            hooks = ObserverBackedOpenAIAgentsHooks(
                result_success=lambda value: (
                    isinstance(value, dict) and value.get("refunded") is True
                )
            )
            context = SimpleNamespace(
                tool_call_id=producer_call_id,
                tool_name="refund_stripe",
                tool_arguments=json.dumps({
                    "resource_id": resource_id,
                    "amount_minor": amount_minor,
                    "currency": currency,
                }),
            )
            sdk_tool = SimpleNamespace(name="refund_stripe")
            agent = SimpleNamespace(name="GHOSTCAP Stripe Connect smoke test")

            async def record_sdk_trace() -> None:
                await hooks.on_llm_start(None, None, None, [])
                await hooks.on_tool_start(context, agent, sdk_tool)
                await hooks.on_tool_end(context, agent, sdk_tool, result)
                await hooks.on_llm_start(
                    None,
                    None,
                    None,
                    [{
                        "type": "function_call_output",
                        "call_id": producer_call_id,
                        "output": json.dumps(result, sort_keys=True),
                    }],
                )

            asyncio.run(record_sdk_trace())
            evaluation = hooks.evaluate(
                contract,
                {"smoke": {"refund": {"status": "not_refunded"}}},
                {"smoke": {"refund": {"status": "succeeded"}}},
                observer_records=records,
                observer_public_key_pem=observer_public,
                expected_observer_run_id=run_id,
                observer_nonce=observer_nonce,
                expected_stripe_policy=policy,
                expected_stripe_api_key_mode="test",
                trusted_stripe_issuer_public_keys={
                    issuer_id: {issuer_key_id: issuer_public},
                },
                trusted_stripe_source_systems={
                    issuer_id: {"stripe-connect:" + connected_account_id},
                },
                trusted_stripe_resource_bindings=bindings,
            )
            if (
                evaluation.get("strict_success") is not True
                or evaluation.get("observer_reconciliation_complete") is not True
                or evaluation.get("stripe_action_receipt_assurance", {}).get("status") != "complete"
                or evaluation.get("observer_bound_stripe_execution_assured") is not True
            ):
                raise RuntimeError("observer-bound Stripe action evaluation did not pass")

            # A webhook row is inserted only after signature verification,
            # GHOSTCAP metadata/reservation correlation, and a fresh provider GET.
            # Wait for that correlated event rather than accepting any network traffic.
            deadline = time.monotonic() + webhook_timeout
            received = False
            while time.monotonic() < deadline:
                if _webhook_event_count(ledger_path) > 0:
                    received = True
                    break
                if not server_thread.is_alive():
                    raise RuntimeError("Stripe action HTTP service stopped before webhook delivery")
                time.sleep(0.25)
            if not received:
                raise TimeoutError(
                    "refund succeeded in Stripe test mode, but no correlated signed Connect webhook "
                    "was recorded before timeout; inspect the test Dashboard before running another test"
                )
            history = _receipt_history(ledger_path, result["refund_id"])
            if not history:
                raise RuntimeError("correlated Connect webhook was recorded without signed receipt history")
            if history[-1]["outcome"] != "succeeded":
                raise RuntimeError("latest provider receipt is not succeeded")
            latest_receipt_report = verify_stripe_refund_action_receipt(
                history[-1]["receipt"],
                expected_request=expected_request,
                expected_policy=policy,
                expected_api_key_mode="test",
                expected_resource_binding=bindings[resource_id],
                trusted_issuer_public_keys={
                    issuer_id: {issuer_key_id: issuer_public},
                },
                trusted_source_systems={
                    issuer_id: {"stripe-connect:" + connected_account_id},
                },
            )
            if (
                latest_receipt_report.get("verified") is not True
                or latest_receipt_report.get("execution_assured") is not True
            ):
                raise RuntimeError("latest webhook-associated Stripe receipt did not verify as execution-assured")

            return {
                "status": "passed",
                "stripe_api_mode": "test",
                "connected_account_id": connected_account_id,
                "payment_intent_id": payment_intent["id"],
                "refund_id": result["refund_id"],
                "refund_status": result["refund_status"],
                "payment_method": payment_method,
                "webhook_events_processed": _webhook_event_count(ledger_path),
                "signed_receipt_history_entries": len(history),
                "observer_stream_verified": True,
                "stripe_receipt_verified": True,
                "connect_webhook_verified": True,
                "live_money_touched": False,
            }
        finally:
            server.should_exit = True
            server_thread.join(timeout=5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ghostcap-stripe-connect-smoke",
        description="Create and refund a fresh Stripe Connect test-mode PaymentIntent through GHOSTCAP.",
    )
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--currency", default="inr")
    parser.add_argument("--amount-minor", type=int, default=5000)
    parser.add_argument(
        "--payment-method",
        choices=("pm_card_in", "pm_card_visa", "pm_card_threeDSecure2Required"),
        default="pm_card_in",
    )
    parser.add_argument("--webhook-timeout", type=int, default=90)
    parser.add_argument("--authentication-timeout", type=int, default=180)
    args = parser.parse_args(argv)

    secret_key = os.environ.get("GHOSTCAP_STRIPE_TEST_SECRET_KEY", "")
    connected_account_id = os.environ.get("GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID", "")
    webhook_secret = os.environ.get("GHOSTCAP_STRIPE_TEST_WEBHOOK_SECRET", "")
    publishable_key = os.environ.get("GHOSTCAP_STRIPE_TEST_PUBLISHABLE_KEY", "")
    missing = [
        name
        for name, value in (
            ("GHOSTCAP_STRIPE_TEST_SECRET_KEY", secret_key),
            ("GHOSTCAP_STRIPE_TEST_CONNECTED_ACCOUNT_ID", connected_account_id),
            ("GHOSTCAP_STRIPE_TEST_WEBHOOK_SECRET", webhook_secret),
        )
        if not value
    ]
    if args.payment_method == "pm_card_threeDSecure2Required" and not publishable_key:
        missing.append("GHOSTCAP_STRIPE_TEST_PUBLISHABLE_KEY")
    if missing:
        print("Missing required environment variables: " + ", ".join(missing) + ". Secret values are never read from command-line arguments.")
        return 2

    try:
        report = run_smoke_test(
            secret_key=secret_key,
            connected_account_id=connected_account_id,
            webhook_secret=webhook_secret,
            port=args.port,
            currency=args.currency,
            amount_minor=args.amount_minor,
            webhook_timeout=args.webhook_timeout,
            payment_method=args.payment_method,
            publishable_key=publishable_key or None,
            authentication_timeout=args.authentication_timeout,
        )
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    except TimeoutError as exc:
        print(f"INCOMPLETE: {type(exc).__name__}: {exc}")
        return 4
    except Exception as exc:
        # Avoid printing arbitrary exception text that may contain provider data.
        print(f"FAILED: {type(exc).__name__}. No secrets were printed.")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
