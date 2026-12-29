# SPDX-License-Identifier: Apache-2.0
"""Transport policy tests for the standalone GHOSTCAP gateway audit client."""
from __future__ import annotations

import base64
import os
import ssl
import tempfile
import unittest

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.gateway_audit_service import GatewayAuditClient


class GatewayAuditClientTlsTests(unittest.TestCase):
    def setUp(self) -> None:
        key = Ed25519PrivateKey.generate()
        self.public_key_b64 = base64.b64encode(
            key.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        ).decode("ascii")
        self.token = "gateway-client-token-" + ("x" * 48)

    def test_remote_http_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            GatewayAuditClient(
                base_url="http://gateway.example.com",
                bearer_token=self.token,
                trusted_public_key_b64=self.public_key_b64,
            )

    def test_loopback_http_requires_explicit_test_override(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            GatewayAuditClient(
                base_url="http://127.0.0.1:8765",
                bearer_token=self.token,
                trusted_public_key_b64=self.public_key_b64,
            )
        client = GatewayAuditClient(
            base_url="http://127.0.0.1:8765",
            bearer_token=self.token,
            trusted_public_key_b64=self.public_key_b64,
            allow_insecure_localhost_for_testing=True,
        )
        self.assertEqual(client.base_url, "http://127.0.0.1:8765")

    def test_mutual_tls_certificate_and_key_must_be_paired(self):
        with self.assertRaisesRegex(ValueError, "must be supplied together"):
            GatewayAuditClient(
                base_url="https://gateway.example.com",
                bearer_token=self.token,
                trusted_public_key_b64=self.public_key_b64,
                client_certificate_file="/tmp/client.crt",
            )
        with self.assertRaisesRegex(ValueError, "must be supplied together"):
            GatewayAuditClient(
                base_url="https://gateway.example.com",
                bearer_token=self.token,
                trusted_public_key_b64=self.public_key_b64,
                client_private_key_file="/tmp/client.key",
            )

    def test_https_uses_certificate_validating_ssl_context(self):
        client = GatewayAuditClient(
            base_url="https://gateway.example.com",
            bearer_token=self.token,
            trusted_public_key_b64=self.public_key_b64,
        )
        self.assertEqual(client._ssl_context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(client._ssl_context.check_hostname)

    @unittest.skipIf(os.name == "nt", "POSIX key file mode check")
    def test_mtls_client_private_key_must_be_owner_only(self):
        with tempfile.TemporaryDirectory() as directory:
            certificate = os.path.join(directory, "client.crt")
            private_key = os.path.join(directory, "client.key")
            with open(certificate, "w", encoding="ascii") as stream:
                stream.write("not parsed before private-key permissions are checked")
            with open(private_key, "w", encoding="ascii") as stream:
                stream.write("not a private key")
            os.chmod(private_key, 0o644)

            with self.assertRaisesRegex(PermissionError, "owner-only"):
                GatewayAuditClient(
                    base_url="https://gateway.example.com",
                    bearer_token=self.token,
                    trusted_public_key_b64=self.public_key_b64,
                    client_certificate_file=certificate,
                    client_private_key_file=private_key,
                )


if __name__ == "__main__":
    unittest.main()
