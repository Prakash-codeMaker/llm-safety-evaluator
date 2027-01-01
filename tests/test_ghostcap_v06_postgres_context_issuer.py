"""Tests for the PostgreSQL context issuer and separate witness HTTP flow."""
import hashlib
import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from ghostcap_v06 import ActionAuthorizationGate
from ghostcap_v06.authorization_policy_verifier import create_signed_policy_bundle
from ghostcap_v06.authorization_witness import AuthorizationDecisionWitness, AuthorizationWitnessClient, create_app as create_witness_app
from ghostcap_v06.postgres_context_issuer import (
    AuthenticatedSourceIdentity,
    PostgresContextIssuerClient,
    PostgresSourceContextIssuer,
    create_postgres_context_issuer_app,
)


POLICY_ISSUER = "orders-policy-authority"
POLICY_KEY_ID = "policy-key-1"
SOURCE_ID = "postgres-orders-source"
SOURCE_KEY_ID = "orders-source-key-1"
WITNESS_ID = "remote-witness"
WITNESS_KEY_ID = "witness-key-1"
SOURCE_TOKEN = "user-scoped-source-token-which-is-long-enough"
WITNESS_TOKEN = "separate-witness-token-which-is-long-enough"
IDENTITY = AuthenticatedSourceIdentity("support-agent-7", "tenant-pune-1")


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


def policy():
    return {
        "schema_version": "1.0",
        "policy_id": "orders-read-v1",
        "default_decision": "DENY",
        "rules": [{
            "id": "orders-read",
            "tool": "lookup_order",
            "principal_ids": [IDENTITY.principal_id],
            "tenant_ids": [IDENTITY.tenant_id],
            "allowed_argument_paths": ["order_id"],
            "required_argument_paths": ["order_id"],
            "argument_equals_context": {"order_id": "verified.order_id"},
            "approval_required": False,
        }],
    }


def policy_digest(snapshot):
    return hashlib.sha256(json.dumps(
        snapshot, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")).hexdigest()


class FakeCursor:
    def __init__(self):
        self.description = None
        self.row = None
        self.calls = []
        self.fetches = 0
        self.closed = False

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        if sql == "BEGIN READ ONLY" or sql.startswith("SELECT set_config"):
            return
        if sql.startswith("SELECT order_id, customer_id FROM support_authorized_orders"):
            self.description = [SimpleNamespace(name="order_id"), SimpleNamespace(name="customer_id")]
            self.row = (params["arg_order_id"], "C-77")
            return
        raise AssertionError("unexpected SQL sent to fake PostgreSQL connection")

    def fetchone(self):
        self.fetches += 1
        return self.row if self.fetches == 1 else None

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self):
        self.cursor_instance = FakeCursor()
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return self.cursor_instance

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


class PostgresContextIssuerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.snapshot = policy()
        self.policy_sha = policy_digest(self.snapshot)
        self.policy_private, self.policy_public = key_pair()
        self.source_private, self.source_public = key_pair()
        self.witness_private, self.witness_public = key_pair()
        self.bundle = create_signed_policy_bundle(
            self.snapshot, issuer_id=POLICY_ISSUER,
            key_id=POLICY_KEY_ID, private_key_pem=self.policy_private,
        )
        self.connection = FakeConnection()
        self.query = (
            "SELECT order_id, customer_id FROM support_authorized_orders "
            "WHERE order_id = %(arg_order_id)s "
            "AND tenant_id = %(tenant_id)s AND principal_id = %(principal_id)s"
        )
        self.issuer = PostgresSourceContextIssuer(
            dsn="postgresql://readonly@orders-db.internal/orders",
            context_query=self.query,
            issuer_id=SOURCE_ID,
            key_id=SOURCE_KEY_ID,
            private_key_pem=self.source_private,
            audience=WITNESS_ID,
            policy_sha256=self.policy_sha,
            connect_factory=lambda dsn: self.connection,
        )
        self.source_app = create_postgres_context_issuer_app(
            self.issuer,
            identity_resolver=lambda request: (
                IDENTITY if request.headers.get("authorization") == "Bearer " + SOURCE_TOKEN
                else (_ for _ in ()).throw(PermissionError("bad token"))
            ),
        )
        self.witness = AuthorizationDecisionWitness(
            Path(self.tmp.name) / "witness.sqlite3",
            private_key_pem=self.witness_private,
            witness_id=WITNESS_ID,
            key_id=WITNESS_KEY_ID,
            bearer_token=WITNESS_TOKEN,
            trusted_policy_issuers={POLICY_ISSUER: {POLICY_KEY_ID: self.policy_public}},
            trusted_policy_bundles=[self.bundle],
            trusted_context_issuers={SOURCE_ID: {SOURCE_KEY_ID: self.source_public}},
            require_signed_context=True,
        )
        self.witness_app = create_witness_app(self.witness, bearer_token=WITNESS_TOKEN)

    def tearDown(self):
        self.tmp.cleanup()

    def test_postgres_lookup_is_read_only_and_uses_bound_values(self):
        token = self.issuer.issue(
            identity=IDENTITY, run_id="run-1", tool="lookup_order",
            arguments={"order_id": "ORD-1042"},
        )
        self.assertEqual(token["body"]["context"], {
            "verified": {"order_id": "ORD-1042", "customer_id": "C-77"}
        })
        self.assertEqual(self.connection.cursor_instance.calls[0][0], "BEGIN READ ONLY")
        query, params = self.connection.cursor_instance.calls[2]
        self.assertIn("%(arg_order_id)s", query)
        self.assertEqual(params["arg_order_id"], "ORD-1042")
        self.assertEqual(params["tenant_id"], IDENTITY.tenant_id)
        self.assertEqual(params["principal_id"], IDENTITY.principal_id)
        self.assertTrue(self.connection.rolled_back)
        self.assertTrue(self.connection.closed)

    def test_operator_query_must_be_single_select(self):
        bad_queries = [
            "DELETE FROM orders",
            "SELECT 1; DROP TABLE orders",
            "SELECT 1 -- comment",
            "WITH changed AS (DELETE FROM orders RETURNING *) SELECT * FROM changed",
        ]
        for sql in bad_queries:
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                PostgresSourceContextIssuer(
                    dsn="postgresql://readonly@db/orders", context_query=sql,
                    issuer_id=SOURCE_ID, key_id=SOURCE_KEY_ID,
                    private_key_pem=self.source_private, audience=WITNESS_ID,
                    policy_sha256=self.policy_sha,
                    connect_factory=lambda dsn: self.connection,
                )

    def test_issuer_http_authentication_and_body_identity_spoofing(self):
        client = TestClient(self.source_app)
        body = {"run_id": "run-1", "tool": "lookup_order", "arguments": {"order_id": "ORD-1042"}}
        no_auth = client.post("/v1/context/attest", json=body)
        self.assertEqual(no_auth.status_code, 401)
        spoof = {**body, "principal_id": "attacker", "tenant_id": "victim"}
        response = client.post(
            "/v1/context/attest",
            headers={"Authorization": "Bearer " + SOURCE_TOKEN},
            json=spoof,
        )
        self.assertEqual(response.status_code, 400)

    def test_full_issuer_to_remote_witness_http_round_trip(self):
        source_api = TestClient(self.source_app)
        witness_api = TestClient(self.witness_app)

        class BufferedResponse:
            def __init__(self, response):
                self.body = response.content
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, size=-1):
                return self.body if size < 0 else self.body[:size]

        def local_urlopen(request, timeout=5.0):
            parsed = urllib.parse.urlparse(request.full_url)
            api = source_api if parsed.port == 8801 else witness_api
            response = api.request(
                request.get_method(), parsed.path,
                content=request.data, headers=dict(request.header_items()),
            )
            if response.status_code >= 400:
                raise AssertionError("local issuer/witness returned HTTP " + str(response.status_code))
            return BufferedResponse(response)

        source_provider = PostgresContextIssuerClient(
            "http://127.0.0.1:8801",
            bearer_token=SOURCE_TOKEN,
            policy_sha256=self.policy_sha,
        )
        witness_client = AuthorizationWitnessClient(
            "http://127.0.0.1:8802",
            WITNESS_TOKEN,
            trusted_public_key=self.witness_public,
            expected_witness_id=WITNESS_ID,
            expected_key_id=WITNESS_KEY_ID,
            require_policy_validation=True,
        )
        gate = ActionAuthorizationGate(
            self.snapshot,
            trusted_context_provider=source_provider,
            decision_witness=witness_client.record_decision,
        )
        with patch("urllib.request.urlopen", side_effect=local_urlopen):
            result = gate.authorize(
                run_id="run-http-1", call_id="call-http-1",
                principal_id=IDENTITY.principal_id, tenant_id=IDENTITY.tenant_id,
                tool="lookup_order", arguments={"order_id": "ORD-1042"},
            )
        self.assertEqual(result.decision, "ALLOW")
        self.assertEqual(result.witness_receipt["scheme"], "ghostcap-authorization-decision-policy-verified-v2")
        self.assertEqual(self.witness.get_chain()["head_sequence"], 1)

    def test_source_resolved_identity_mismatch_is_denied_by_witness(self):
        wrong_identity = AuthenticatedSourceIdentity("attacker", "victim-tenant")
        wrong_app = create_postgres_context_issuer_app(
            self.issuer, identity_resolver=lambda request: wrong_identity
        )
        source_api, witness_api = TestClient(wrong_app), TestClient(self.witness_app)

        class BufferedResponse:
            def __init__(self, response): self.body = response.content
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, size=-1): return self.body if size < 0 else self.body[:size]

        def local_urlopen(request, timeout=5.0):
            parsed = urllib.parse.urlparse(request.full_url)
            api = source_api if parsed.port == 8801 else witness_api
            response = api.request(request.get_method(), parsed.path, content=request.data, headers=dict(request.header_items()))
            if response.status_code >= 400:
                raise AssertionError("local issuer/witness returned HTTP " + str(response.status_code))
            return BufferedResponse(response)

        source_provider = PostgresContextIssuerClient("http://127.0.0.1:8801", bearer_token=SOURCE_TOKEN, policy_sha256=self.policy_sha)
        witness_client = AuthorizationWitnessClient(
            "http://127.0.0.1:8802", WITNESS_TOKEN,
            trusted_public_key=self.witness_public,
            expected_witness_id=WITNESS_ID, expected_key_id=WITNESS_KEY_ID,
            require_policy_validation=True,
        )
        gate = ActionAuthorizationGate(self.snapshot, trusted_context_provider=source_provider, decision_witness=witness_client.record_decision)
        with patch("urllib.request.urlopen", side_effect=local_urlopen):
            result = gate.authorize(
                run_id="run-http-2", call_id="call-http-2",
                principal_id=IDENTITY.principal_id, tenant_id=IDENTITY.tenant_id,
                tool="lookup_order", arguments={"order_id": "ORD-1042"},
            )
        self.assertEqual(result.decision, "DENY")
        self.assertEqual(result.reason_code, "authorization_witness_unavailable")
        self.assertEqual(self.witness.get_chain()["head_sequence"], 0)


if __name__ == "__main__":
    unittest.main()
