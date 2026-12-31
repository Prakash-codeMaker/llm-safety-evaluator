"""Unit tests for the exact GitHub Actions OIDC workflow allowlist."""
from __future__ import annotations

import base64
import json
import time
import unittest

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ghostcap_v06.signing_service import GitHubActionsOIDCValidator


REPOSITORY = "Prakash-codeMaker/llm-safety-evaluator"
REF = "refs/heads/main"
AUDIENCE = "ghostcap-remote-signer-integration"
PRIMARY_WORKFLOW = (
    "Prakash-codeMaker/llm-safety-evaluator/"
    ".github/workflows/ghostcap-remote-signer-integration.yml@refs/heads/main"
)
NEON_WORKFLOW = (
    "Prakash-codeMaker/llm-safety-evaluator/"
    ".github/workflows/ghostcap-neon-external-challenge.yml@refs/heads/main"
)


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64url_int(value: int) -> str:
    return b64url(value.to_bytes((value.bit_length() + 7) // 8, "big"))


class GitHubActionsOIDCWorkflowAllowlistTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.private_key = rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        )
        numbers = cls.private_key.public_key().public_numbers()
        cls.kid = "ghostcap-test-jwk-key"
        cls.jwk = {
            "kid": cls.kid,
            "kty": "RSA",
            "alg": "RS256",
            "use": "sig",
            "n": b64url_int(numbers.n),
            "e": b64url_int(numbers.e),
        }

    def setUp(self) -> None:
        self.validator = GitHubActionsOIDCValidator(
            audience=AUDIENCE,
            repository=REPOSITORY,
            ref=REF,
            workflow_ref=PRIMARY_WORKFLOW,
            additional_workflow_refs=(NEON_WORKFLOW,),
        )
        # Supplying a deterministic test JWKS avoids all network access.
        self.validator._jwks = {"keys": [self.jwk]}
        self.validator._jwks_fetched_at = time.monotonic()

    def make_token(
        self,
        *,
        workflow_ref: str = PRIMARY_WORKFLOW,
        repository: str = REPOSITORY,
        ref: str = REF,
        audience: str | list[str] = AUDIENCE,
        event_name: str = "workflow_dispatch",
        issuer: str = "https://token.actions.githubusercontent.com",
        expires_at: float | None = None,
        subject: str | None = None,
        signing_key=None,
    ) -> str:
        now = time.time()
        claims = {
            "iss": issuer,
            "aud": audience,
            "repository": repository,
            "ref": ref,
            "workflow_ref": workflow_ref,
            "sub": subject or f"repo:{REPOSITORY}:ref:{REF}",
            "event_name": event_name,
            "iat": now,
            "nbf": now - 5,
            "exp": expires_at if expires_at is not None else now + 300,
        }
        header = {"alg": "RS256", "typ": "JWT", "kid": self.kid}
        head = b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        body = b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
        signing_input = f"{head}.{body}".encode("ascii")
        key = signing_key or self.private_key
        signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        return f"{head}.{body}.{b64url(signature)}"

    def test_accepts_the_existing_remote_signer_workflow(self) -> None:
        claims = self.validator.validate(self.make_token(workflow_ref=PRIMARY_WORKFLOW))
        self.assertEqual(claims["workflow_ref"], PRIMARY_WORKFLOW)

    def test_accepts_only_the_exact_neon_external_challenge_workflow(self) -> None:
        claims = self.validator.validate(self.make_token(workflow_ref=NEON_WORKFLOW))
        self.assertEqual(claims["workflow_ref"], NEON_WORKFLOW)

    def test_rejects_an_unlisted_workflow_on_the_same_branch(self) -> None:
        token = self.make_token(
            workflow_ref=(
                "Prakash-codeMaker/llm-safety-evaluator/"
                ".github/workflows/unreviewed.yml@refs/heads/main"
            )
        )
        with self.assertRaisesRegex(ValueError, "workflow or ref"):
            self.validator.validate(token)

    def test_rejects_a_different_repository(self) -> None:
        token = self.make_token(
            repository="attacker/another-repo",
            subject="repo:attacker/another-repo:ref:refs/heads/main",
        )
        with self.assertRaisesRegex(ValueError, "repository"):
            self.validator.validate(token)

    def test_rejects_a_different_ref(self) -> None:
        token = self.make_token(ref="refs/heads/feature/other")
        with self.assertRaisesRegex(ValueError, "workflow or ref"):
            self.validator.validate(token)

    def test_rejects_a_different_audience(self) -> None:
        token = self.make_token(audience="unrelated-service")
        with self.assertRaisesRegex(ValueError, "audience"):
            self.validator.validate(token)

    def test_rejects_expired_token(self) -> None:
        token = self.make_token(expires_at=time.time() - 120)
        with self.assertRaisesRegex(ValueError, "expired"):
            self.validator.validate(token)

    def test_rejects_an_invalid_signature(self) -> None:
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        token = self.make_token(signing_key=other_key)
        with self.assertRaises(Exception):
            self.validator.validate(token)

    def test_rejects_whitespace_in_an_additional_workflow_ref(self) -> None:
        with self.assertRaisesRegex(ValueError, "whitespace"):
            GitHubActionsOIDCValidator(
                audience=AUDIENCE,
                repository=REPOSITORY,
                ref=REF,
                workflow_ref=PRIMARY_WORKFLOW,
                additional_workflow_refs=(f" {NEON_WORKFLOW}",),
            )


if __name__ == "__main__":
    unittest.main()
