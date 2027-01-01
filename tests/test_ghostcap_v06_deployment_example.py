"""Smoke tests for the runnable reference effect-service configuration."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def _key_pair():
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


class DeploymentExampleTests(unittest.TestCase):
    def test_reference_service_builds_with_mounted_keys_and_explicit_oidc_pins(self):
        with tempfile.TemporaryDirectory(prefix="ghostcap-deploy-example-") as temp:
            root = Path(temp)
            witness_private, witness_public = _key_pair()
            effect_private, _effect_public = _key_pair()
            witness_private_path = root / "witness-private.pem"
            witness_public_path = root / "witness-public.pem"
            effect_private_path = root / "effect-private.pem"
            webhook_secret_path = root / "razorpay-webhook-secret"
            witness_private_path.write_bytes(witness_private)
            witness_public_path.write_bytes(witness_public)
            effect_private_path.write_bytes(effect_private)
            webhook_secret_path.write_text("test-webhook-secret\n", encoding="utf-8")
            witness_private_path.chmod(0o400)
            effect_private_path.chmod(0o400)
            witness_public_path.chmod(0o400)
            webhook_secret_path.chmod(0o400)
            database_path = root / "data" / "orders.sqlite3"

            env = {
                "GHOSTCAP_EFFECT_DB_PATH": str(database_path),
                "GHOSTCAP_AUTH_WITNESS_PUBLIC_KEY_FILE": str(witness_public_path),
                "GHOSTCAP_EFFECT_PRIVATE_KEY_FILE": str(effect_private_path),
                "GHOSTCAP_RAZORPAY_WEBHOOK_SECRET_FILE": str(webhook_secret_path),
                "GHOSTCAP_AUTH_WITNESS_ID": "witness-production-test",
                "GHOSTCAP_AUTH_WITNESS_KEY_ID": "witness-key-test",
                "GHOSTCAP_EFFECT_DATABASE_ID": "orders-production-test",
                "GHOSTCAP_EFFECT_ISSUER_ID": "orders-effect-test",
                "GHOSTCAP_EFFECT_KEY_ID": "effect-key-test",
                "GHOSTCAP_EFFECT_POLICY_SHA256": "a" * 64,
                "GHOSTCAP_OIDC_ISSUER": "https://identity.example.test/",
                "GHOSTCAP_OIDC_AUDIENCE": "ghostcap-effects",
                "GHOSTCAP_OIDC_JWKS_URL": "https://identity.example.test/.well-known/jwks.json",
            }
            old_umask = os.umask(0)
            os.umask(old_umask)
            try:
                with patch.dict(os.environ, env, clear=False):
                    from ghostcap_v06.deployment_example import (
                        _validate_refund_arguments,
                        build_app_from_environment,
                    )

                    app = build_app_from_environment()
                    _validate_refund_arguments({
                        "order_id": "ORD-001",
                        "amount_cents": 2500,
                        "idempotency_key": "refund-001",
                    })
                    for invalid in (
                        {"order_id": "ORD-001", "amount_cents": True, "idempotency_key": "k"},
                        {"order_id": " ORD-001", "amount_cents": 1, "idempotency_key": "k"},
                        {"order_id": "ORD-001", "amount_cents": 5001, "idempotency_key": "k"},
                        {"order_id": "ORD-001", "amount_cents": 1, "idempotency_key": " "},
                        {"order_id": "ORD-001", "amount_cents": 1, "idempotency_key": "k", "extra": True},
                    ):
                        with self.assertRaises(ValueError):
                            _validate_refund_arguments(invalid)
                self.assertTrue(any(route.path == "/v1/effects/execute" for route in app.routes))
                self.assertTrue(any(route.path == "/webhooks/razorpay" for route in app.routes))
                from fastapi.testclient import TestClient
                with TestClient(app) as client:
                    response = client.post(
                        "/webhooks/razorpay",
                        content=b'{"entity":"event","event":"refund.processed"}',
                        headers={
                            "content-type": "application/json",
                            "x-razorpay-signature": "0" * 64,
                            "x-razorpay-event-id": "evt_TEST000001",
                        },
                    )
                    self.assertEqual(response.status_code, 401)
                connection = sqlite3.connect(database_path)
                try:
                    tables = {
                        row[0]
                        for row in connection.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        ).fetchall()
                    }
                    order_columns = {
                        row[1] for row in connection.execute("PRAGMA table_info(orders)").fetchall()
                    }
                finally:
                    connection.close()
                self.assertIn("orders", tables)
                self.assertIn("ghostcap_effect_idempotency", tables)
                self.assertIn("ghostcap_external_effect_outbox", tables)
                self.assertTrue({
                    "payment_id",
                    "pending_refund_id",
                    "provider_refund_id",
                    "last_refund_error_code",
                }.issubset(order_columns))
                if os.name == "posix":
                    import stat
                    self.assertEqual(
                        stat.S_IMODE(database_path.parent.stat().st_mode),
                        0o700,
                    )
                    self.assertEqual(stat.S_IMODE(database_path.stat().st_mode), 0o600)
            finally:
                os.umask(old_umask)


if __name__ == "__main__":
    unittest.main()
