"""Tests for the RS256/JWKS OIDC effect-service identity resolver."""
from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from ghostcap_v06.oidc_identity import OIDCAuthenticationError, OIDCIdentityResolver
    JWT_AVAILABLE = True
except ImportError:
    JWT_AVAILABLE = False


@unittest.skipUnless(JWT_AVAILABLE, "install PyJWT[crypto] for OIDC identity tests")
class OIDCIdentityResolverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(cls.private_key.public_key()))
        jwk.update({"kid": "ghostcap-test-key", "use": "sig", "alg": "RS256"})
        cls.jwks_body = json.dumps({"keys": [jwk]}).encode("utf-8")

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/.well-known/jwks.json":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "public, max-age=60")
                self.send_header("Content-Length", str(len(cls.jwks_body)))
                self.end_headers()
                self.wfile.write(cls.jwks_body)

            def log_message(self, *_args):
                return

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.jwks_url = f"http://127.0.0.1:{cls.server.server_port}/.well-known/jwks.json"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        self.resolver = OIDCIdentityResolver(
            issuer="https://identity.example.test/",
            audience="ghostcap-effects",
            jwks_url=self.jwks_url,
            max_token_lifetime_seconds=300,
            leeway_seconds=0,
        )

    def token(self, **overrides):
        now = int(time.time())
        payload = {
            "iss": "https://identity.example.test/",
            "aud": "ghostcap-effects",
            "sub": "support-agent-7",
            "tenant_id": "tenant-42",
            "ghostcap_run_id": "run-2027-0001",
            "iat": now,
            "exp": now + 120,
        }
        payload.update(overrides)
        return jwt.encode(
            payload,
            self.private_key,
            algorithm="RS256",
            headers={"kid": "ghostcap-test-key"},
        )

    @staticmethod
    def request(token, *, extra_headers=None):
        headers = {"authorization": "Bearer " + token}
        headers.update(extra_headers or {})
        return type("Request", (), {"headers": headers})()

    def test_valid_signed_token_derives_exact_principal_tenant_and_run(self):
        token = self.token()
        identity = self.resolver(self.request(token))
        self.assertEqual(identity.principal_id, "support-agent-7")
        self.assertEqual(identity.tenant_id, "tenant-42")
        self.assertEqual(identity.run_id, "run-2027-0001")

    def test_caller_supplied_identity_headers_are_ignored(self):
        token = self.token()
        identity = self.resolver(self.request(
            token,
            extra_headers={
                "x-principal-id": "attacker",
                "x-tenant-id": "tenant-attacker",
                "x-run-id": "run-attacker",
            },
        ))
        self.assertEqual(identity.principal_id, "support-agent-7")
        self.assertEqual(identity.tenant_id, "tenant-42")
        self.assertEqual(identity.run_id, "run-2027-0001")

    def test_wrong_issuer_audience_or_signature_fails_closed(self):
        for token in (
            self.token(iss="https://attacker.example/"),
            self.token(aud="other-api"),
            jwt.encode(
                {
                    "iss": "https://identity.example.test/",
                    "aud": "ghostcap-effects",
                    "sub": "support-agent-7",
                    "tenant_id": "tenant-42",
                    "ghostcap_run_id": "run-2027-0001",
                    "iat": int(time.time()),
                    "exp": int(time.time()) + 120,
                },
                "not-the-private-key",
                algorithm="HS256",
                headers={"kid": "ghostcap-test-key"},
            ),
        ):
            with self.subTest(token_prefix=token[:16]):
                with self.assertRaises(OIDCAuthenticationError):
                    self.resolver(self.request(token))

    def test_expiry_missing_tenant_missing_run_and_excessive_lifetime_fail_closed(self):
        now = int(time.time())
        invalid_payloads = [
            {"exp": now - 5, "iat": now - 120},
            {"exp": now + 120, "iat": now - 600},
            {"tenant_id": None},
            {"ghostcap_run_id": None},
            {"sub": ""},
        ]
        for overrides in invalid_payloads:
            with self.subTest(overrides=overrides):
                with self.assertRaises(OIDCAuthenticationError):
                    self.resolver(self.request(self.token(**overrides)))

    def test_missing_bearer_and_unknown_claim_shape_fail_closed(self):
        with self.assertRaises(OIDCAuthenticationError):
            self.resolver(type("Request", (), {"headers": {}})())
        with self.assertRaises(OIDCAuthenticationError):
            self.resolver(self.request("not.a.jwt"))

    def test_issuer_must_be_https_and_identity_claims_must_be_normalized(self):
        with self.assertRaisesRegex(ValueError, "issuer must be an exact HTTPS URL"):
            OIDCIdentityResolver(
                issuer="http://identity.example.test/",
                audience="ghostcap-effects",
                jwks_url=self.jwks_url,
            )
        for claim_name, value in (("sub", " "), ("tenant_id", " tenant "), ("ghostcap_run_id", " ")):
            with self.subTest(claim=claim_name):
                with self.assertRaises(OIDCAuthenticationError):
                    self.resolver(self.request(self.token(**{claim_name: value})))

    def test_remote_jwks_must_use_https(self):
        with self.assertRaisesRegex(ValueError, "remote JWKS endpoints require HTTPS"):
            OIDCIdentityResolver(
                issuer="https://identity.example.test/",
                audience="ghostcap-effects",
                jwks_url="http://jwks.example.test/keys",
            )

    def test_tenant_and_run_claim_names_cannot_alias_reserved_claims(self):
        with self.assertRaisesRegex(ValueError, "reserved JWT claim"):
            OIDCIdentityResolver(
                issuer="https://identity.example.test/",
                audience="ghostcap-effects",
                jwks_url=self.jwks_url,
                tenant_id_claim="sub",
            )
        with self.assertRaisesRegex(ValueError, "reserved or tenant claim"):
            OIDCIdentityResolver(
                issuer="https://identity.example.test/",
                audience="ghostcap-effects",
                jwks_url=self.jwks_url,
                run_id_claim="tenant_id",
            )


if __name__ == "__main__":
    unittest.main()
