"""Real loopback HTTP tests for the external SQLite system-of-record boundary."""
from __future__ import annotations

import hashlib
import json
import os
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

try:
    import uvicorn
    from fastapi import Request
    from ghostcap_v06.authorization import ActionAuthorizationGate
    from ghostcap_v06.authorization_policy_verifier import create_signed_policy_bundle
    from ghostcap_v06.authorization_witness import (
        AuthorizationDecisionWitness,
        AuthorizationWitnessClient,
        create_app as create_witness_app,
    )
    from ghostcap_v06.context_attestation import canonical_json
    from ghostcap_v06.sqlite_effect_service import (
        AuthorizationWitnessReceiptVerifier,
        SQLiteEffectOperation,
        SQLiteEffectService,
        SQLiteEffectServiceAuthenticationError,
        SQLiteEffectServiceClient,
        create_sqlite_effect_service_app,
    )
    from ghostcap_v06.sqlite_effect_store import (
        SQLiteEffectIdentity,
        SQLiteTransactionalEffectStore,
    )
    HTTP_AVAILABLE = True
except ImportError:
    HTTP_AVAILABLE = False


def key_pair():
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


class _ThreadedASGIServer:
    """Run one ASGI application on a real loopback TCP listener in a thread."""

    def __init__(self, app):
        self.app = app
        self.socket = None
        self.server = None
        self.thread = None
        self.url = None

    def __enter__(self):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen(128)
        self.socket.setblocking(True)
        port = self.socket.getsockname()[1]
        config = uvicorn.Config(
            self.app,
            host="127.0.0.1",
            port=port,
            log_level="critical",
            access_log=False,
            log_config=None,
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(
            target=self.server.run,
            kwargs={"sockets": [self.socket]},
            daemon=True,
        )
        self.thread.start()
        for _ in range(800):
            if self.server.started:
                self.url = f"http://127.0.0.1:{port}"
                return self.url
            if not self.thread.is_alive():
                raise RuntimeError("ASGI server exited before starting")
            time.sleep(0.01)
        self.server.should_exit = True
        self.thread.join(timeout=8)
        raise TimeoutError("ASGI server did not start within the test budget")

    def __exit__(self, exc_type, exc, tb):
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout=8)
            if self.thread.is_alive():
                raise RuntimeError("ASGI server did not stop cleanly")
        if self.socket is not None:
            self.socket.close()


@unittest.skipUnless(HTTP_AVAILABLE, "install the test dependencies for the HTTP boundary tests")
class SQLiteEffectServiceHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="ghostcap-effect-http-")
        self.database_path = os.path.join(self.temp_dir.name, "orders.sqlite3")
        self.witness_database = os.path.join(self.temp_dir.name, "witness.sqlite3")

        self.witness_private, self.witness_public = key_pair()
        self.effect_private, self.effect_public = key_pair()
        self.policy_private, self.policy_public = key_pair()

        self.policy = {
            "schema_version": "1.0",
            "policy_id": "remote-order-effects-v1",
            "default_decision": "DENY",
            "rules": [{
                "id": "refund-write",
                "tool": "issue_refund",
                "principal_ids": ["support-agent-1"],
                "tenant_ids": ["tenant-1"],
                "allowed_argument_paths": ["order_id", "amount_cents", "idempotency_key"],
                "required_argument_paths": ["order_id", "amount_cents", "idempotency_key"],
                "numeric_limits": {"amount_cents": {"min": 1, "max": 5000}},
                "idempotency_argument": "idempotency_key",
                "approval_required": False,
            }],
        }
        self.policy_bundle = create_signed_policy_bundle(
            self.policy,
            issuer_id="ghostcap-policy-issuer",
            key_id="policy-key-1",
            private_key_pem=self.policy_private,
        )
        self.policy_sha256 = self.policy_bundle["policy_sha256"]

        self.witness = AuthorizationDecisionWitness(
            self.witness_database,
            private_key_pem=self.witness_private,
            witness_id="remote-witness-1",
            key_id="witness-key-1",
            bearer_token="witness-http-token-that-is-long-enough-32",
            trusted_policy_issuers={
                "ghostcap-policy-issuer": {"policy-key-1": self.policy_public}
            },
            trusted_policy_bundles=[self.policy_bundle],
        )
        self.effect_store = SQLiteTransactionalEffectStore(
            dsn=self.database_path,
            database_id="orders-system-of-record",
            issuer_id="orders-effect-service",
            key_id="orders-effect-key-1",
            private_key_pem=self.effect_private,
            authorization_verifier=AuthorizationWitnessReceiptVerifier(
                trusted_public_key=self.witness_public,
                expected_witness_id="remote-witness-1",
                expected_key_id="witness-key-1",
                require_policy_validation=True,
                max_age_seconds=300,
            ),
            timeout_seconds=10,
        )
        setup = sqlite3.connect(self.database_path)
        try:
            self.effect_store.install_schema(setup)
            setup.execute(
                """
                CREATE TABLE orders (
                    tenant_id TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    remaining_cents INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, order_id)
                )
                """
            )
            setup.commit()
        finally:
            setup.close()

        def snapshot(tx, identity, _tool, arguments):
            row = tx.execute(
                "SELECT remaining_cents, status FROM orders WHERE tenant_id = ? AND order_id = ?",
                (identity.tenant_id, arguments["order_id"]),
            ).fetchone()
            if row is None:
                raise RuntimeError("authoritative order not found")
            return {"remaining_cents": row[0], "status": row[1]}

        def execute_refund(tx, identity, _tool, arguments):
            row = tx.execute(
                "UPDATE orders SET remaining_cents = remaining_cents - ?, status = 'refunded' "
                "WHERE tenant_id = ? AND order_id = ? AND status = 'authorized' "
                "RETURNING remaining_cents",
                (arguments["amount_cents"], identity.tenant_id, arguments["order_id"]),
            ).fetchone()
            if row is None:
                raise RuntimeError("order is not refundable")
            return {
                "order_id": arguments["order_id"],
                "refund_cents": arguments["amount_cents"],
                "remaining_cents": row[0],
            }

        def observe(_tx, _identity, _tool, arguments, before, after, _result):
            if after["remaining_cents"] != before["remaining_cents"] - arguments["amount_cents"]:
                raise RuntimeError("system-of-record observation differs from requested refund")
            return [{
                "path": "orders.remaining_cents",
                "before": before["remaining_cents"],
                "after": after["remaining_cents"],
                "status_after": after["status"],
            }]

        self.service = SQLiteEffectService(
            store=self.effect_store,
            operations={
                "issue_refund": SQLiteEffectOperation(
                    policy_sha256=self.policy_sha256,
                    idempotency_argument="idempotency_key",
                    execute=execute_refund,
                    state_snapshot=snapshot,
                    effect_observer=observe,
                )
            },
        )
        self.identities_by_token = {}
        self.effect_bearers = {}
        self.witness_server = None
        self.effect_server = None

    def tearDown(self):
        self._stop_services()
        self.temp_dir.cleanup()

    def _start_services(self):
        self.witness_server = _ThreadedASGIServer(
            create_witness_app(
                self.witness,
                bearer_token="witness-http-token-that-is-long-enough-32",
            )
        )
        witness_url = self.witness_server.__enter__()
        self.witness_client = AuthorizationWitnessClient(
            witness_url,
            "witness-http-token-that-is-long-enough-32",
            trusted_public_key=self.witness_public,
            expected_witness_id="remote-witness-1",
            expected_key_id="witness-key-1",
            require_policy_validation=True,
        )
        effect_app = create_sqlite_effect_service_app(
            self.service,
            identity_resolver=self._resolve_identity,
        )
        self.effect_server = _ThreadedASGIServer(effect_app)
        self.effect_url = self.effect_server.__enter__()

    def _stop_services(self):
        if self.effect_server is not None:
            self.effect_server.__exit__(None, None, None)
            self.effect_server = None
        if self.witness_server is not None:
            self.witness_server.__exit__(None, None, None)
            self.witness_server = None

    def _resolve_identity(self, request: Request):
        authorization = request.headers.get("authorization", "")
        token = authorization.removeprefix("Bearer ")
        return self.identities_by_token.get(token)

    def _register_identity(self, identity):
        token = "effect-service-token-" + uuid.uuid4().hex
        self.identities_by_token[token] = identity
        self.effect_bearers[identity.run_id] = token
        return token

    def _insert_order(self, identity, order_id, remaining):
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute(
                "INSERT INTO orders (tenant_id, order_id, remaining_cents, status) "
                "VALUES (?, ?, ?, 'authorized')",
                (identity.tenant_id, order_id, remaining),
            )
            connection.commit()
        finally:
            connection.close()

    def _client(self):
        return SQLiteEffectServiceClient(
            self.effect_url,
            authorization_header_provider=lambda identity, _call, _tool, _args: (
                "Bearer " + self.effect_bearers[identity.run_id]
            ),
            trusted_effect_issuers={
                "orders-effect-service": {
                    "orders-effect-key-1": self.effect_public
                }
            },
            expected_database_id="orders-system-of-record",
        )

    def _gate(self):
        return ActionAuthorizationGate(
            self.policy,
            decision_witness=self.witness_client.record_decision,
            require_decision_witness=True,
        )

    def test_real_witness_to_remote_effect_service_commits_and_verifies_receipt(self):
        self._start_services()
        identity = SQLiteEffectIdentity(
            run_id="run-http-" + uuid.uuid4().hex,
            principal_id="support-agent-1",
            tenant_id="tenant-1",
        )
        self._register_identity(identity)
        order_id = "ORD-HTTP-" + uuid.uuid4().hex
        self._insert_order(identity, order_id, 10000)
        arguments = {
            "order_id": order_id,
            "amount_cents": 1750,
            "idempotency_key": "refund-http-" + uuid.uuid4().hex,
        }
        call_id = "call-http-" + uuid.uuid4().hex
        decision = self._gate().authorize(
            run_id=identity.run_id,
            call_id=call_id,
            principal_id=identity.principal_id,
            tenant_id=identity.tenant_id,
            tool="issue_refund",
            arguments=arguments,
        )
        self.assertEqual(decision.decision, "ALLOW")
        self.assertEqual(decision.witness_receipt["scheme"], "ghostcap-authorization-decision-policy-verified-v2")
        self.assertEqual(decision.witness_receipt["witness_id"], "remote-witness-1")

        client = self._client()
        first = client.execute_once(
            identity=identity,
            call_id=call_id,
            tool="issue_refund",
            idempotency_key=arguments["idempotency_key"],
            arguments=arguments,
            authorization_decision=decision,
        )
        self.assertFalse(first.replayed)
        self.assertEqual(first.result["remaining_cents"], 8250)
        self.assertEqual(first.effects[0]["before"], 10000)
        self.assertEqual(first.effects[0]["after"], 8250)
        self.assertEqual(first.receipt["body"]["database_id"], "orders-system-of-record")
        self.assertEqual(first.receipt["body"]["run_id"], identity.run_id)
        self.assertEqual(first.receipt["body"]["call_id"], call_id)

        retry = client.execute_once(
            identity=identity,
            call_id=call_id,
            tool="issue_refund",
            idempotency_key=arguments["idempotency_key"],
            arguments=arguments,
            authorization_decision=decision,
        )
        self.assertTrue(retry.replayed)
        self.assertEqual(retry.receipt, first.receipt)

        connection = sqlite3.connect(self.database_path)
        try:
            row = connection.execute(
                "SELECT remaining_cents, status FROM orders WHERE tenant_id = ? AND order_id = ?",
                (identity.tenant_id, order_id),
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row, (8250, "refunded"))
        self.assertTrue(self.witness.verify_stored_chain())

    def test_cross_run_retry_returns_original_effect_receipt_without_second_mutation(self):
        self._start_services()
        first_identity = SQLiteEffectIdentity(
            run_id="run-http-original-" + uuid.uuid4().hex,
            principal_id="support-agent-1",
            tenant_id="tenant-1",
        )
        retry_identity = SQLiteEffectIdentity(
            run_id="run-http-retry-" + uuid.uuid4().hex,
            principal_id="support-agent-1",
            tenant_id="tenant-1",
        )
        self._register_identity(first_identity)
        self._register_identity(retry_identity)
        order_id = "ORD-CROSS-RUN-" + uuid.uuid4().hex
        self._insert_order(first_identity, order_id, 9000)
        arguments = {
            "order_id": order_id,
            "amount_cents": 800,
            "idempotency_key": "refund-cross-run-" + uuid.uuid4().hex,
        }
        client = self._client()

        first_call = "call-original-" + uuid.uuid4().hex
        first_decision = self._gate().authorize(
            run_id=first_identity.run_id,
            call_id=first_call,
            principal_id=first_identity.principal_id,
            tenant_id=first_identity.tenant_id,
            tool="issue_refund",
            arguments=arguments,
        )
        first = client.execute_once(
            identity=first_identity,
            call_id=first_call,
            tool="issue_refund",
            idempotency_key=arguments["idempotency_key"],
            arguments=arguments,
            authorization_decision=first_decision,
        )

        retry_call = "call-retry-" + uuid.uuid4().hex
        retry_decision = self._gate().authorize(
            run_id=retry_identity.run_id,
            call_id=retry_call,
            principal_id=retry_identity.principal_id,
            tenant_id=retry_identity.tenant_id,
            tool="issue_refund",
            arguments=arguments,
        )
        retry = client.execute_once(
            identity=retry_identity,
            call_id=retry_call,
            tool="issue_refund",
            idempotency_key=arguments["idempotency_key"],
            arguments=arguments,
            authorization_decision=retry_decision,
        )
        self.assertTrue(retry.replayed)
        self.assertEqual(retry.receipt, first.receipt)
        self.assertEqual(retry.receipt["body"]["run_id"], first_identity.run_id)
        self.assertEqual(retry.receipt["body"]["call_id"], first_call)

        connection = sqlite3.connect(self.database_path)
        try:
            balance = connection.execute(
                "SELECT remaining_cents FROM orders WHERE tenant_id = ? AND order_id = ?",
                (first_identity.tenant_id, order_id),
            ).fetchone()[0]
            ledger_count = connection.execute(
                "SELECT count(*) FROM ghostcap_effect_idempotency "
                "WHERE tenant_id = ? AND tool = ?",
                (first_identity.tenant_id, "issue_refund"),
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(balance, 8200)
        self.assertEqual(ledger_count, 1)

    def test_tampered_witness_receipt_is_rejected_before_effect_mutation(self):
        self._start_services()
        identity = SQLiteEffectIdentity(
            run_id="run-http-forged-" + uuid.uuid4().hex,
            principal_id="support-agent-1",
            tenant_id="tenant-1",
        )
        self._register_identity(identity)
        order_id = "ORD-FORGED-" + uuid.uuid4().hex
        self._insert_order(identity, order_id, 6000)
        arguments = {
            "order_id": order_id,
            "amount_cents": 500,
            "idempotency_key": "refund-forged-" + uuid.uuid4().hex,
        }
        decision = self._gate().authorize(
            run_id=identity.run_id,
            call_id="call-forged-" + uuid.uuid4().hex,
            principal_id=identity.principal_id,
            tenant_id=identity.tenant_id,
            tool="issue_refund",
            arguments=arguments,
        ).to_dict()
        signature = decision["witness_receipt"]["signature"]
        decision["witness_receipt"]["signature"] = ("A" if signature[0] != "A" else "B") + signature[1:]
        client = self._client()
        with self.assertRaises(PermissionError):
            client.execute_once(
                identity=identity,
                call_id=decision["call_id"],
                tool="issue_refund",
                idempotency_key=arguments["idempotency_key"],
                arguments=arguments,
                authorization_decision=decision,
            )
        connection = sqlite3.connect(self.database_path)
        try:
            state = connection.execute(
                "SELECT remaining_cents, status FROM orders WHERE tenant_id = ? AND order_id = ?",
                (identity.tenant_id, order_id),
            ).fetchone()
            ledger = connection.execute(
                "SELECT count(*) FROM ghostcap_effect_idempotency"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(state, (6000, "authorized"))
        self.assertEqual(ledger, 0)

    def test_request_identity_is_never_taken_from_body_and_bad_bearer_is_rejected(self):
        self._start_services()
        identity = SQLiteEffectIdentity(
            run_id="run-http-identity-" + uuid.uuid4().hex,
            principal_id="support-agent-1",
            tenant_id="tenant-1",
        )
        token = self._register_identity(identity)
        body = {
            "call_id": "call-identity",
            "tool": "issue_refund",
            "idempotency_key": "id-identity",
            "arguments": {"order_id": "ORD-IDENTITY", "amount_cents": 10, "idempotency_key": "id-identity"},
            "authorization_decision": {},
            "principal_id": "attacker",
            "tenant_id": "tenant-attacker",
            "run_id": "run-attacker",
        }
        request = urllib.request.Request(
            self.effect_url + "/v1/effects/execute",
            data=canonical_json(body),
            method="POST",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 400)

        bad_client = SQLiteEffectServiceClient(
            self.effect_url,
            authorization_header_provider=lambda *_: "Bearer invalid",
            trusted_effect_issuers={"orders-effect-service": {"orders-effect-key-1": self.effect_public}},
            expected_database_id="orders-system-of-record",
        )
        from ghostcap_v06.authorization import AuthorizationDecision
        fake_decision = {
            "decision_id": "fake",
            "policy_id": "remote-order-effects-v1",
            "policy_sha256": self.policy_sha256,
            "run_id": identity.run_id,
            "call_id": "call-bad-token",
            "principal_id": identity.principal_id,
            "tenant_id": identity.tenant_id,
            "tool": "issue_refund",
            "arguments_sha256": hashlib.sha256(canonical_json({
                "order_id": "ORD-IDENTITY", "amount_cents": 10, "idempotency_key": "id-bad-token"
            })).hexdigest(),
            "decision": "ALLOW",
            "reason_code": "policy_allow",
            "rule_id": "refund-write",
            "decided_at": "2027-01-01T00:00:00+00:00",
            "witness_receipt": {"not": "verified"},
        }
        with self.assertRaises(SQLiteEffectServiceAuthenticationError):
            bad_client.execute_once(
                identity=identity,
                call_id="call-bad-token",
                tool="issue_refund",
                idempotency_key="id-bad-token",
                arguments={"order_id": "ORD-IDENTITY", "amount_cents": 10, "idempotency_key": "id-bad-token"},
                authorization_decision=fake_decision,
            )

    def test_policy_pinned_idempotency_path_cannot_be_overridden_by_client(self):
        self._start_services()
        identity = SQLiteEffectIdentity(
            run_id="run-http-idem-path-" + uuid.uuid4().hex,
            principal_id="support-agent-1",
            tenant_id="tenant-1",
        )
        self._register_identity(identity)
        order_id = "ORD-IDEM-PATH-" + uuid.uuid4().hex
        self._insert_order(identity, order_id, 2000)
        arguments = {
            "order_id": order_id,
            "amount_cents": 200,
            "idempotency_key": "actual-argument-value",
        }
        decision = self._gate().authorize(
            run_id=identity.run_id,
            call_id="call-idem-path-" + uuid.uuid4().hex,
            principal_id=identity.principal_id,
            tenant_id=identity.tenant_id,
            tool="issue_refund",
            arguments=arguments,
        )
        with self.assertRaises(PermissionError):
            self._client().execute_once(
                identity=identity,
                call_id=decision.call_id,
                tool="issue_refund",
                idempotency_key="client-substituted-value",
                arguments=arguments,
                authorization_decision=decision,
            )

    def test_remote_http_requires_tls_and_out_of_band_receipt_key_pins(self):
        with self.assertRaisesRegex(ValueError, "remote effect services require HTTPS"):
            SQLiteEffectServiceClient(
                "http://example.com",
                authorization_header_provider=lambda *_: "Bearer x",
                trusted_effect_issuers={"orders-effect-service": {"orders-effect-key-1": self.effect_public}},
                expected_database_id="orders-system-of-record",
            )
        with self.assertRaisesRegex(ValueError, "out-of-band trusted_effect_issuers"):
            SQLiteEffectServiceClient(
                "http://127.0.0.1:9000",
                authorization_header_provider=lambda *_: "Bearer x",
                trusted_effect_issuers={},
                expected_database_id="orders-system-of-record",
            )


if __name__ == "__main__":
    unittest.main()
