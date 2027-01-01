"""OIDC/JWKS-backed identity resolver for the GHOSTCAP effect service.

The resolver validates a signed bearer token against an HTTPS JWKS endpoint,
issuer and audience, then derives run/principal/tenant only from verified
claims. Caller-supplied identity headers and effect request bodies are ignored.
"""
from __future__ import annotations

import re
from typing import Any

from .sqlite_effect_store import SQLiteEffectIdentity


class OIDCAuthenticationError(PermissionError):
    """A bearer token is absent, invalid, expired or not scoped to this service."""


_CLAIM_NAME = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")


class OIDCIdentityResolver:
    """Resolve effect-service identity from a short-lived, signed OIDC JWT.

    Use one token per agent run. The default claims are:
      - sub: authenticated principal
      - tenant_id: tenant boundary
      - ghostcap_run_id: immutable agent run ID

    The signing algorithm is pinned to RS256. Configure the JWKS URL, exact
    issuer and audience out of band; never accept these values from a token.
    """

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        jwks_url: str,
        tenant_id_claim: str = "tenant_id",
        run_id_claim: str = "ghostcap_run_id",
        max_token_lifetime_seconds: int = 300,
        leeway_seconds: int = 10,
        jwks_timeout_seconds: float = 5.0,
        jwks_cache_seconds: int = 300,
    ) -> None:
        if type(issuer) is not str or not issuer or len(issuer) > 2048:
            raise ValueError("OIDC issuer must be a non-empty exact URL")
        import urllib.parse
        issuer_url = urllib.parse.urlparse(issuer)
        if (
            issuer_url.scheme != "https"
            or not issuer_url.hostname
            or issuer_url.username
            or issuer_url.password
            or issuer_url.query
            or issuer_url.fragment
        ):
            raise ValueError("OIDC issuer must be an exact HTTPS URL without credentials, query or fragment")
        if type(audience) is not str or not audience or len(audience) > 512:
            raise ValueError("OIDC audience must be a non-empty string")
        if type(tenant_id_claim) is not str or not _CLAIM_NAME.fullmatch(tenant_id_claim):
            raise ValueError("tenant_id_claim is invalid")
        if type(run_id_claim) is not str or not _CLAIM_NAME.fullmatch(run_id_claim):
            raise ValueError("run_id_claim is invalid")
        if tenant_id_claim in {"iss", "aud", "exp", "iat", "nbf", "sub"}:
            raise ValueError("tenant_id_claim conflicts with a reserved JWT claim")
        if run_id_claim in {"iss", "aud", "exp", "iat", "nbf", "sub"} or run_id_claim == tenant_id_claim:
            raise ValueError("run_id_claim conflicts with a reserved or tenant claim")
        if type(max_token_lifetime_seconds) is not int or not 1 <= max_token_lifetime_seconds <= 3600:
            raise ValueError("max_token_lifetime_seconds must be between 1 and 3600")
        if type(leeway_seconds) is not int or not 0 <= leeway_seconds <= 60:
            raise ValueError("leeway_seconds must be between 0 and 60")
        if type(jwks_timeout_seconds) not in (int, float) or not 0.1 <= jwks_timeout_seconds <= 30:
            raise ValueError("jwks_timeout_seconds must be between 0.1 and 30")
        if type(jwks_cache_seconds) is not int or not 1 <= jwks_cache_seconds <= 3600:
            raise ValueError("jwks_cache_seconds must be between 1 and 3600")

        # PyJWT is an optional service dependency; import only when this
        # production resolver is instantiated.
        try:
            from jwt import PyJWKClient
        except ImportError as exc:
            raise RuntimeError(
                "OIDC identity validation requires PyJWT; install ghostcap-eval[sqlite-effect-service]"
            ) from exc

        parsed = urllib.parse.urlparse(jwks_url)
        if (
            parsed.scheme not in {"https", "http"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
        ):
            raise ValueError("JWKS URL must be HTTP(S), without embedded credentials or fragment")
        if parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError("remote JWKS endpoints require HTTPS")
        if parsed.query:
            raise ValueError("JWKS URL must not contain a query string")

        self.issuer = issuer
        self.audience = audience
        self.tenant_id_claim = tenant_id_claim
        self.run_id_claim = run_id_claim
        self.max_token_lifetime_seconds = max_token_lifetime_seconds
        self.leeway_seconds = leeway_seconds
        self._jwks = PyJWKClient(
            jwks_url,
            cache_jwk_set=True,
            lifespan=jwks_cache_seconds,
            timeout=float(jwks_timeout_seconds),
        )

    def __call__(self, request: Any) -> SQLiteEffectIdentity:
        """Validate the Authorization header and return its bound identity."""
        authorization = request.headers.get("authorization", "")
        if type(authorization) is not str or len(authorization) > 16384:
            raise OIDCAuthenticationError("unauthorized")
        parts = authorization.split()
        if len(parts) != 2 or parts[0].lower() != "bearer" or len(parts[1]) > 12000:
            raise OIDCAuthenticationError("unauthorized")

        try:
            import jwt

            signing_key = self._jwks.get_signing_key_from_jwt(parts[1])
            claims = jwt.decode(
                parts[1],
                signing_key.key,
                algorithms=["RS256"],
                audience=self.audience,
                issuer=self.issuer,
                leeway=self.leeway_seconds,
                options={
                    "require": [
                        "iss",
                        "aud",
                        "exp",
                        "iat",
                        "sub",
                        self.tenant_id_claim,
                        self.run_id_claim,
                    ],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_iat": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
            issued_at = claims.get("iat")
            expires_at = claims.get("exp")
            if (
                type(issued_at) is not int
                or type(expires_at) is not int
                or expires_at <= issued_at
                or expires_at - issued_at > self.max_token_lifetime_seconds
            ):
                raise ValueError("token lifetime is invalid")

            principal_id = claims.get("sub")
            tenant_id = claims.get(self.tenant_id_claim)
            run_id = claims.get(self.run_id_claim)
            for name, value in (
                ("sub", principal_id),
                (self.tenant_id_claim, tenant_id),
                (self.run_id_claim, run_id),
            ):
                if type(value) is not str or not value.strip() or value != value.strip() or len(value) > 256:
                    raise ValueError(f"{name} claim is invalid")
            return SQLiteEffectIdentity(
                run_id=run_id,
                principal_id=principal_id,
                tenant_id=tenant_id,
            )
        except OIDCAuthenticationError:
            raise
        except Exception:
            # Do not reveal whether signature, issuer, audience, expiry, JWKS
            # lookup or claim validation failed to an unauthenticated caller.
            raise OIDCAuthenticationError("unauthorized") from None
