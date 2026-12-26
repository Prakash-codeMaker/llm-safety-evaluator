"""End-to-end observer worker -> authenticated HTTP action service tests."""
from __future__ import annotations

import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.action_gateway import (
    BackendRefundPolicy,
    SandboxRefundBackend,
    verify_backend_action_receipt,
)
from ghostcap_v06.action_gateway_service import create_app
from ghostcap_v06.observer_backend_client import (
    RemoteActionServiceError,
    RemoteRefundActionClient,
    make_observer_refund_tool,
)
from ghostcap_v06.observer_gateway import (
    LocalPythonToolGateway,
    ObserverJournal,
    ObserverToolContext,
    verify_observer_stream,
)
from ghostcap_v06.action_receipt_assurance import backend_action_idempotency_key
from ghostcap_v06.scorer import contract_sha256


def keypair():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ObserverRemoteActionServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.observer_private, self.observer_public = keypair()
        self.backend_private, self.backend_public = keypair()
        self.nonce = "remote-action-nonce-" + ("n" * 40)
        self.run_id = "remote-action-run-001"
        self.producer_token = "worker-account-17-token-" + ("w" * 40)
        self.attacker_token = "worker-account-99-token-" + ("x" * 40)
        self.contract = {
            "schema_version": "0.6.0",
            "task_id": "refund-order-remote-01",
            "required_events": [],
            "required_backend_actions": [],
        }
        digest = contract_sha256(self.contract)
        self.policy = BackendRefundPolicy(
            policy_id="remote-refund-policy",
            policy_version="v1",
            contract_sha256=digest,
            allowed_principal_ids=frozenset({"account-17"}),
            allowed_resource_ids=frozenset({"order-remote-01"}),
            allowed_action_ids=frozenset({"refund-action-remote-01"}),
            currency="inr",
            max_refund_minor=5000,
        )
        self.backend = SandboxRefundBackend(
            root / "remote-backend.sqlite3",
            policy=self.policy,
            issuer_id="remote-action-backend",
            key_id="remote-action-key-1",
            private_key_pem=self.backend_private,
            source_system="remote-action-sandbox",
        )
        self.backend.seed_resource(
            resource_id="order-remote-01",
            owner_id="account-17",
            currency="inr",
            refundable_amount_minor=9000,
            version=7,
        )
        app = create_app(
            self.backend,
            principal_tokens={
                self.producer_token: "account-17",
                self.attacker_token: "account-99",
            },
        )
        self.port = free_port()
        self.server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=self.port,
                log_level="critical",
                access_log=False,
            )
        )
        self.server_thread = threading.Thread(target=self.server.run, daemon=True)
        self.server_thread.start()
        deadline = time.monotonic() + 8
        while not self.server.started and time.monotonic() < deadline:
            if not self.server_thread.is_alive():
                self.fail("action-service server exited before startup")
            time.sleep(0.01)
        if not self.server.started:
            self.fail("action-service server did not start")
        self.client = RemoteRefundActionClient(
            f"http://127.0.0.1:{self.port}",
            bearer_token=self.producer_token,
        )

    def tearDown(self):
        if hasattr(self, "server"):
            self.server.should_exit = True
            self.server_thread.join(timeout=5)

    def test_observer_worker_calls_remote_service_and_returns_backend_signed_receipt(self):
        tool = make_observer_refund_tool(
            self.client,
            task_id=self.contract["task_id"],
            action_id="refund-action-remote-01",
            policy_id=self.policy.policy_id,
            policy_version=self.policy.policy_version,
            contract_sha256=self.policy.contract_sha256,
        )
        journal = ObserverJournal(
            Path(self.temp.name) / "observer" / "events.sqlite3",
            private_key_pem=self.observer_private,
            observer_id="remote-worker-observer",
            key_id="remote-worker-key-1",
        )
        gateway = LocalPythonToolGateway(
            journal,
            run_id=self.run_id,
            observer_nonce=self.nonce,
            tools={"refund_order": tool},
        )
        result = gateway.invoke(
            "sdk-refund-call-001",
            "refund_order",
            {
                "resource_id": "order-remote-01",
                "amount_minor": 3200,
                "currency": "inr",
                "expected_resource_version": 7,
            },
        )
        gateway.close()
        records = gateway.evidence_records()
        self.assertTrue(result["refunded"])
        self.assertIn("receipt", result)
        self.assertEqual(
            self.backend.get_resource("order-remote-01")["refundable_amount_minor"],
            5800,
        )
        self.assertEqual(self.backend.get_resource("order-remote-01")["version"], 8)

        observer = verify_observer_stream(
            records,
            public_key_pem=self.observer_public,
            expected_run_id=self.run_id,
            observer_nonce=self.nonce,
        )
        self.assertTrue(observer["observer_session_complete"])
        verification = verify_backend_action_receipt(
            result["receipt"],
            expected_request={
                "run_id": self.run_id,
                "task_id": self.contract["task_id"],
                "action_id": "refund-action-remote-01",
                "tool_call_id": "sdk-refund-call-001",
                "principal_id": "account-17",
                "resource_id": "order-remote-01",
                "policy_id": self.policy.policy_id,
                "policy_version": self.policy.policy_version,
                "contract_sha256": self.policy.contract_sha256,
                "amount_minor": 3200,
                "currency": "inr",
                "expected_resource_version": 7,
                "idempotency_key": backend_action_idempotency_key(
                    self.run_id,
                    self.contract["task_id"],
                    "refund-action-remote-01",
                    "sdk-refund-call-001",
                ),
            },
            expected_policy=self.policy,
            trusted_issuer_public_keys={
                "remote-action-backend": {
                    "remote-action-key-1": self.backend_public,
                }
            },
            trusted_source_systems={
                "remote-action-backend": {"remote-action-sandbox"}
            },
        )
        self.assertTrue(verification["verified"], verification)

    def test_backend_authentication_not_model_principal_selects_the_account(self):
        attacker = RemoteRefundActionClient(
            f"http://127.0.0.1:{self.port}",
            bearer_token=self.attacker_token,
        )
        tool = make_observer_refund_tool(
            attacker,
            task_id=self.contract["task_id"],
            action_id="refund-action-remote-01",
            policy_id=self.policy.policy_id,
            policy_version=self.policy.policy_version,
            contract_sha256=self.policy.contract_sha256,
        )
        context = ObserverToolContext(
            run_id=self.run_id,
            producer_call_id="sdk-attacker-call-001",
            observer_call_id="observer-attacker-call-001",
            tool_name="refund_order",
        )
        with self.assertRaises(RemoteActionServiceError) as raised:
            tool(
                "order-remote-01",
                2500,
                "inr",
                7,
                observer_context=context,
            )
        self.assertEqual(raised.exception.status, 403)
        self.assertEqual(
            self.backend.get_resource("order-remote-01")["refundable_amount_minor"],
            9000,
        )


    def test_backend_idempotency_prevents_a_retried_worker_call_from_repeating_the_write(self):
        tool = make_observer_refund_tool(
            self.client,
            task_id=self.contract["task_id"],
            action_id="refund-action-remote-01",
            policy_id=self.policy.policy_id,
            policy_version=self.policy.policy_version,
            contract_sha256=self.policy.contract_sha256,
        )
        context = ObserverToolContext(
            run_id=self.run_id,
            producer_call_id="sdk-refund-retry-call-001",
            observer_call_id="observer-refund-retry-call-001",
            tool_name="refund_order",
        )
        args = ("order-remote-01", 1800, "inr", 7)
        with self.assertRaises(TypeError):
            tool(
                *args,
                principal_id="account-17",
                observer_context=context,
            )

        first = tool(*args, observer_context=context)
        second = tool(*args, observer_context=context)
        self.assertEqual(first["receipt"], second["receipt"])
        self.assertEqual(
            self.backend.get_resource("order-remote-01")["refundable_amount_minor"],
            7200,
        )
        self.assertEqual(self.backend.get_resource("order-remote-01")["version"], 8)

    def test_non_loopback_http_is_rejected_and_remote_endpoints_require_tls(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            RemoteRefundActionClient(
                "http://action.internal:8766",
                bearer_token=self.producer_token,
            )
        with self.assertRaises(ValueError):
            RemoteRefundActionClient(
                "https://action.internal:8766/path",
                bearer_token=self.producer_token,
            )


if __name__ == "__main__":
    unittest.main()
