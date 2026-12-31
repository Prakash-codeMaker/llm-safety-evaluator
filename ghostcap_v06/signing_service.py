"""Remote Ed25519 signing service for the bounded PostgreSQL observer.

This service isolates private-key custody from the observer process. It signs only
canonical GHOSTCAP PostgreSQL order-observer receipt payloads for one configured
observer identity. It does not independently query PostgreSQL or validate that
the observer's claims are true; it is a key-custody boundary, not a second
independent source of state.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import stat
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

from fastapi import FastAPI, Header, HTTPException
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .provenance import EFFECT_OBSERVER_SCHEME, RUN_FINALIZATION_SCHEME, _canonical


_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_SIGNATURE = re.compile(r"^[A-Za-z0-9_-]{80,100}$")
_MAX_PAYLOAD_BYTES = 1024 * 1024


class SigningServiceError(RuntimeError):
    """Remote signing service rejected a request or returned an invalid result."""


def _decode_urlsafe(value: str, field: str) -> bytes:
    if not isinstance(value, str) or not _SIGNATURE.fullmatch(value):
        raise SigningServiceError(f"{field} is not a valid URL-safe base64 value")
    try:
        decoded = base64.b64decode(
            value + ("=" * (-len(value) % 4)),
            altchars=b"-_",
            validate=True,
        )
    except (ValueError, base64.binascii.Error) as exc:
        raise SigningServiceError(f"{field} is not valid base64") from exc
    return decoded


def _validate_digest(payload: dict[str, Any], field: str) -> None:
    if not isinstance(payload.get(field), str) or not _DIGEST.fullmatch(payload[field]):
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")


def _validate_common_coverage(coverage: Any) -> None:
    if not isinstance(coverage, dict):
        raise ValueError("coverage must be an object")
    if coverage.get("complete") is not True:
        raise ValueError("coverage must be complete")
    if coverage.get("source") != "postgresql.public.ghostcap_effect_audit":
        raise ValueError("signing service only accepts the configured PostgreSQL audit source")
    if coverage.get("scope") != "public.orders.*" or coverage.get("state_path") != "orders":
        raise ValueError("signing service only accepts the configured public.orders scope")
    before = coverage.get("audit_watermark_before")
    after = coverage.get("audit_watermark_after")
    if type(before) is not int or type(after) is not int or before < 0 or after < before:
        raise ValueError("coverage audit watermarks are invalid")


def _validate_payload(raw_payload: bytes, *, key_id: str, observer_id: str) -> dict[str, Any]:
    if not isinstance(raw_payload, bytes) or not raw_payload or len(raw_payload) > _MAX_PAYLOAD_BYTES:
        raise ValueError("signing payload must contain 1 byte to 1 MiB")
    payload = json.loads(raw_payload.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("signing payload must be a JSON object")
    # Requiring exact canonical bytes rejects duplicate keys, alternate number
    # encodings, extra whitespace and non-canonical encodings before signing.
    if _canonical(payload) != raw_payload:
        raise ValueError("signing payload must use canonical GHOSTCAP JSON encoding")
    if payload.get("key_id") != key_id or payload.get("observer_id") != observer_id:
        raise ValueError("signing payload identity does not match this signing service")

    scheme = payload.get("scheme")
    if scheme == EFFECT_OBSERVER_SCHEME:
        required = {
            "scheme", "observer_id", "key_id", "run_id", "call_id", "tool",
            "arguments_sha256", "result_sha256", "effects", "coverage",
            "state_before_sha256", "state_after_sha256",
        }
        if set(payload) != required:
            raise ValueError("effect receipt contains missing or unsupported fields")
        for field in ("run_id", "call_id"):
            if not isinstance(payload.get(field), str) or not payload[field] or len(payload[field]) > 256:
                raise ValueError(f"{field} is invalid")
        if payload.get("tool") not in {"lookup_order", "issue_refund"}:
            raise ValueError("unsupported observer tool")
        for field in ("arguments_sha256", "result_sha256", "state_before_sha256", "state_after_sha256"):
            _validate_digest(payload, field)
        effects = payload.get("effects")
        if not isinstance(effects, list) or len(effects) > 10000:
            raise ValueError("effects must be a bounded array")
        for effect in effects:
            if (
                not isinstance(effect, dict)
                or set(effect) != {"path", "before", "after"}
                or not isinstance(effect.get("path"), str)
                or not effect["path"].startswith("orders.")
                or len(effect["path"]) > 512
            ):
                raise ValueError("effect entry is outside the supported orders scope")
            _canonical(effect)
        _validate_common_coverage(payload.get("coverage"))
        return payload

    if scheme == RUN_FINALIZATION_SCHEME:
        required = {
            "scheme", "observer_id", "key_id", "run_id", "trace_sha256",
            "state_sha256", "coverage", "finalized_at",
        }
        if set(payload) != required:
            raise ValueError("finalization receipt contains missing or unsupported fields")
        if not isinstance(payload.get("run_id"), str) or not payload["run_id"] or len(payload["run_id"]) > 256:
            raise ValueError("run_id is invalid")
        for field in ("trace_sha256", "state_sha256"):
            _validate_digest(payload, field)
        if not isinstance(payload.get("finalized_at"), str) or not payload["finalized_at"] or len(payload["finalized_at"]) > 128:
            raise ValueError("finalized_at is invalid")
        coverage = payload.get("coverage")
        _validate_common_coverage(coverage)
        required_coverage = {
            "snapshot_method": "postgresql_atomic_audit_clock_fence",
            "snapshot_boundary": "observer_run_finalization",
            "all_calls_completed": True,
            "no_unobserved_audit_rows_since_last_call": True,
            "same_run_writes_after_finalization_rejected": True,
        }
        if not isinstance(coverage, dict) or any(
            coverage.get(field) != expected for field, expected in required_coverage.items()
        ):
            raise ValueError("finalization coverage does not match the supported database fence")
        if type(coverage.get("observed_call_count")) is not int or coverage["observed_call_count"] < 0:
            raise ValueError("observed_call_count is invalid")
        return payload

    raise ValueError("unsupported signing scheme")


class RemoteEd25519SignerClient:
    """HTTP client that keeps the observer's signing key outside its process.

    Authentication can use a static bearer token or a fresh GitHub Actions OIDC
    token. OIDC tokens are exchanged for each request so a long-running observer
    does not outlive GitHub's short token lifetime.
    """

    def __init__(
        self,
        base_url: str,
        bearer_token: str | None,
        *,
        key_id: str,
        observer_id: str,
        timeout: float = 5.0,
        oidc_audience: str | None = None,
        oidc_request_url: str | None = None,
        oidc_request_token: str | None = None,
    ) -> None:
        if not isinstance(base_url, str) or not base_url:
            raise ValueError("signing service URL must be non-empty")
        parsed = urlparse(base_url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("signing service URL must be an HTTP(S) URL without embedded credentials")
        if parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError("remote signing service connections must use HTTPS")
        if parsed.query or parsed.fragment:
            raise ValueError("signing service URL must not contain a query or fragment")
        oidc_values = (oidc_audience, oidc_request_url, oidc_request_token)
        if any(value is not None for value in oidc_values) and not all(
            isinstance(value, str) and value for value in oidc_values
        ):
            raise ValueError("GitHub OIDC mode requires audience, request URL and request token")
        if all(value is None for value in oidc_values):
            if not isinstance(bearer_token, str) or len(bearer_token) < 32:
                raise ValueError("signing service bearer token must contain at least 32 characters")
        elif bearer_token is not None:
            raise ValueError("configure either a static bearer token or GitHub OIDC, not both")
        if not isinstance(timeout, (int, float)) or timeout <= 0 or timeout > 60:
            raise ValueError("signing service timeout must be greater than 0 and at most 60 seconds")
        self.base_url = base_url.rstrip("/")
        self.bearer_token = bearer_token
        self.oidc_audience = oidc_audience
        self.oidc_request_url = oidc_request_url
        self.oidc_request_token = oidc_request_token
        self.key_id = key_id
        self.observer_id = observer_id
        self.timeout = float(timeout)

    @staticmethod
    def request_github_oidc_token(
        audience: str,
        request_url: str,
        request_token: str,
        *,
        timeout: float = 5.0,
    ) -> str:
        """Exchange GitHub runner metadata for a short-lived OIDC JWT."""
        if not all(isinstance(value, str) and value for value in (audience, request_url, request_token)):
            raise SigningServiceError("GitHub Actions OIDC request metadata is incomplete")
        parsed = urlsplit(request_url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise SigningServiceError("GitHub Actions OIDC request URL must use HTTPS")
        query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key != "audience"]
        query.append(("audience", audience))
        token_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), ""))
        request = urllib.request.Request(
            token_url,
            headers={"Authorization": "Bearer " + request_token, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read(64 * 1024 + 1)
        except (urllib.error.URLError, TimeoutError) as exc:
            raise SigningServiceError(f"GitHub OIDC token request failed: {exc}") from exc
        if len(raw) > 64 * 1024:
            raise SigningServiceError("GitHub OIDC response exceeded the size limit")
        try:
            value = json.loads(raw.decode("utf-8")).get("value")
        except (UnicodeError, json.JSONDecodeError, AttributeError) as exc:
            raise SigningServiceError("GitHub OIDC response was invalid") from exc
        if not isinstance(value, str) or len(value) < 32 or len(value) > 16 * 1024:
            raise SigningServiceError("GitHub OIDC response did not contain a valid JWT")
        return value

    def _authorization_token(self) -> str:
        if self.oidc_audience is None:
            assert self.bearer_token is not None
            return self.bearer_token
        assert self.oidc_request_url is not None and self.oidc_request_token is not None
        return self.request_github_oidc_token(
            self.oidc_audience,
            self.oidc_request_url,
            self.oidc_request_token,
            timeout=self.timeout,
        )

    def _request(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None if body is None else json.dumps(
            body, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method="GET" if body is None else "POST",
            headers={
                "Authorization": "Bearer " + self._authorization_token(),
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            detail = exc.read(1024).decode("utf-8", errors="replace")
            raise SigningServiceError(f"signing service returned HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise SigningServiceError(f"signing service request failed: {exc}") from exc
        if len(raw) > 2 * 1024 * 1024:
            raise SigningServiceError("signing service response exceeds the 2 MiB limit")
        try:
            result = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise SigningServiceError("signing service returned invalid JSON") from exc
        if not isinstance(result, dict):
            raise SigningServiceError("signing service response must be an object")
        return result

    def health(self) -> dict[str, Any]:
        result = self._request("/v1/identity")
        if result.get("status") != "ok" or result.get("key_id") != self.key_id:
            raise SigningServiceError("signing service identity does not match the pinned key ID")
        if result.get("observer_id") != self.observer_id:
            raise SigningServiceError("signing service observer identity does not match")
        return result

    def sign(self, message: bytes) -> bytes:
        if not isinstance(message, bytes) or not message or len(message) > _MAX_PAYLOAD_BYTES:
            raise SigningServiceError("signing request payload must contain 1 byte to 1 MiB")
        payload_b64 = base64.urlsafe_b64encode(message).decode("ascii").rstrip("=")
        result = self._request(
            "/v1/sign",
            {"key_id": self.key_id, "payload_b64": payload_b64},
        )
        digest = hashlib.sha256(message).hexdigest()
        if result.get("key_id") != self.key_id or result.get("payload_sha256") != digest:
            raise SigningServiceError("signing service response is not bound to the requested payload")
        signature = _decode_urlsafe(result.get("signature"), "signature")
        if len(signature) != 64:
            raise SigningServiceError("signing service returned an invalid Ed25519 signature length")
        return signature


class Ed25519SigningService:
    """Narrow signing endpoint for one observer ID and one Ed25519 key."""

    def __init__(
        self,
        *,
        private_key_pem: bytes,
        key_id: str,
        observer_id: str,
        bearer_token: str | None,
    ) -> None:
        try:
            key = serialization.load_pem_private_key(private_key_pem, password=None)
        except (TypeError, ValueError) as exc:
            raise ValueError("signing service requires an unencrypted Ed25519 PEM private key") from exc
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("signing service requires an Ed25519 PEM private key")
        if not isinstance(key_id, str) or not key_id or len(key_id) > 128:
            raise ValueError("key_id must be a non-empty string of at most 128 characters")
        if not isinstance(observer_id, str) or not observer_id or len(observer_id) > 128:
            raise ValueError("observer_id must be a non-empty string of at most 128 characters")
        if bearer_token is not None and (
            not isinstance(bearer_token, str) or len(bearer_token) < 32
        ):
            raise ValueError("signing service bearer token must contain at least 32 characters")
        self._private_key = key
        self.key_id = key_id
        self.observer_id = observer_id
        self.bearer_token = bearer_token

    def sign(self, raw_payload: bytes) -> tuple[str, str]:
        payload = _validate_payload(
            raw_payload,
            key_id=self.key_id,
            observer_id=self.observer_id,
        )
        signature = self._private_key.sign(_canonical(payload))
        encoded = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
        return hashlib.sha256(raw_payload).hexdigest(), encoded


def create_app(
    service: Ed25519SigningService,
    *,
    oidc_validator: "GitHubActionsOIDCValidator | None" = None,
    validation_bearer_token: str | None = None,
) -> FastAPI:
    app = FastAPI(title="GHOSTCAP detached signer", docs_url=None, redoc_url=None, openapi_url=None)
    public_key_pem = service._private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    if validation_bearer_token is not None and len(validation_bearer_token) < 32:
        raise ValueError("temporary validation bearer token must contain at least 32 characters")

    def authenticate(authorization: str | None) -> None:
        if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="unauthorized")
        presented = authorization[7:]
        if oidc_validator is not None:
            try:
                oidc_validator.validate(presented)
                return
            except Exception:
                # A separately provisioned one-run validation credential can
                # authorize only this same tightly scoped identity/sign API.
                # Remove it immediately after the disposable DB challenge.
                pass
        elif service.bearer_token is not None and hmac.compare_digest(
            presented, service.bearer_token
        ):
            return
        if validation_bearer_token is not None and hmac.compare_digest(
            presented, validation_bearer_token
        ):
            return
        raise HTTPException(status_code=401, detail="unauthorized")

    # Render (and similar hosts) need an unauthenticated liveness probe. Keep
    # this response intentionally minimal; identity and signing remain private.
    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    @app.get("/v1/identity")
    def identity(authorization: str | None = Header(default=None)):
        authenticate(authorization)
        return {
            "status": "ok",
            "key_id": service.key_id,
            "observer_id": service.observer_id,
            "public_key_pem": public_key_pem,
            "schemes": [EFFECT_OBSERVER_SCHEME, RUN_FINALIZATION_SCHEME],
        }

    @app.post("/v1/sign")
    def sign(body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        if set(body) != {"key_id", "payload_b64"} or body.get("key_id") != service.key_id:
            raise HTTPException(status_code=400, detail="invalid signing request identity or fields")
        encoded = body.get("payload_b64")
        if not isinstance(encoded, str) or len(encoded) > 2 * ((_MAX_PAYLOAD_BYTES + 2) // 3) + 8:
            raise HTTPException(status_code=413, detail="signing payload is too large")
        try:
            raw_payload = base64.b64decode(
                encoded + ("=" * (-len(encoded) % 4)),
                altchars=b"-_",
                validate=True,
            )
            digest, signature = service.sign(raw_payload)
        except (ValueError, UnicodeError, json.JSONDecodeError, base64.binascii.Error) as exc:
            raise HTTPException(status_code=422, detail="signing payload failed validation") from exc
        return {
            "key_id": service.key_id,
            "payload_sha256": digest,
            "signature": signature,
        }

    return app


def _load_private_key_file(path: Path) -> bytes:
    if not path.is_file():
        raise ValueError("signing service private-key file does not exist")
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("signing service private-key file permissions must be 0600 or stricter")
    if path.stat().st_size > 64 * 1024:
        raise ValueError("signing service private-key file exceeds 64 KiB")
    return path.read_bytes()


class GitHubActionsOIDCValidator:
    """Verify short-lived GitHub Actions workload identity before signing."""

    JWKS_URL = "https://token.actions.githubusercontent.com/.well-known/jwks"

    def __init__(
        self,
        *,
        audience: str,
        repository: str,
        ref: str,
        workflow_ref: str,
        additional_workflow_refs: tuple[str, ...] = (),
    ) -> None:
        values = (audience, repository, ref, workflow_ref, *additional_workflow_refs)
        if not all(isinstance(value, str) and value for value in values):
            raise ValueError("GitHub OIDC policy values must be non-empty")
        if any(value.strip() != value for value in additional_workflow_refs):
            raise ValueError("GitHub OIDC workflow refs must not contain surrounding whitespace")
        self.audience = audience
        self.repository = repository
        self.ref = ref
        self.workflow_refs = frozenset((workflow_ref, *additional_workflow_refs))
        self._jwks: dict[str, Any] | None = None
        self._jwks_fetched_at = 0.0

    @staticmethod
    def _jwt_part(value: str) -> bytes:
        return base64.b64decode(
            value + ("=" * (-len(value) % 4)),
            altchars=b"-_",
            validate=True,
        )

    def _load_jwks(self, *, force: bool = False) -> dict[str, Any]:
        if self._jwks is not None and not force and time.monotonic() - self._jwks_fetched_at < 600:
            return self._jwks
        request = urllib.request.Request(
            self.JWKS_URL,
            headers={"Accept": "application/json", "User-Agent": "ghostcap-oidc-verifier"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            raw = response.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError("GitHub OIDC JWKS response exceeded the size limit")
        document = json.loads(raw.decode("utf-8"))
        if not isinstance(document, dict) or not isinstance(document.get("keys"), list):
            raise ValueError("GitHub OIDC JWKS document is invalid")
        self._jwks = document
        self._jwks_fetched_at = time.monotonic()
        return document

    def validate(self, token: str) -> dict[str, Any]:
        if not isinstance(token, str) or len(token) < 32 or len(token) > 16 * 1024:
            raise ValueError("OIDC token is invalid")
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("OIDC token must be a JWT")
        header = json.loads(self._jwt_part(parts[0]).decode("utf-8"))
        claims = json.loads(self._jwt_part(parts[1]).decode("utf-8"))
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise ValueError("OIDC JWT header and claims must be objects")
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise ValueError("OIDC JWT algorithm or key identifier is unsupported")
        signature = self._jwt_part(parts[2])
        jwks = self._load_jwks()
        jwk = next((item for item in jwks["keys"] if item.get("kid") == header["kid"]), None)
        if jwk is None:
            jwks = self._load_jwks(force=True)
            jwk = next((item for item in jwks["keys"] if item.get("kid") == header["kid"]), None)
        if not isinstance(jwk, dict) or jwk.get("kty") != "RSA":
            raise ValueError("OIDC signing key is not present in GitHub JWKS")
        modulus = int.from_bytes(self._jwt_part(jwk["n"]), "big")
        exponent = int.from_bytes(self._jwt_part(jwk["e"]), "big")
        public_key = rsa.RSAPublicNumbers(exponent, modulus).public_key()
        signed = (parts[0] + "." + parts[1]).encode("ascii")
        public_key.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())

        now = time.time()
        audience = claims.get("aud")
        audiences = audience if isinstance(audience, list) else [audience]
        if claims.get("iss") != "https://token.actions.githubusercontent.com":
            raise ValueError("OIDC issuer is not GitHub Actions")
        if self.audience not in audiences:
            raise ValueError("OIDC audience does not match")
        if claims.get("repository") != self.repository:
            raise ValueError("OIDC repository is not allowed")
        if claims.get("ref") != self.ref or claims.get("workflow_ref") not in self.workflow_refs:
            raise ValueError("OIDC workflow or ref is not allowed")
        if claims.get("sub") != f"repo:{self.repository}:ref:{self.ref}":
            raise ValueError("OIDC subject is not allowed")
        if claims.get("event_name") not in {"push", "workflow_dispatch"}:
            raise ValueError("OIDC event is not allowed")
        if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] <= now - 30:
            raise ValueError("OIDC token is expired")
        if isinstance(claims.get("nbf"), (int, float)) and claims["nbf"] > now + 30:
            raise ValueError("OIDC token is not yet valid")
        if not isinstance(claims.get("iat"), (int, float)) or claims["iat"] > now + 30 or claims["iat"] < now - 600:
            raise ValueError("OIDC token issue time is outside the accepted window")
        return claims


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the separate GHOSTCAP Ed25519 signing service.")
    parser.add_argument("--private-key-file", type=Path, default=os.getenv("GHOSTCAP_SIGNING_PRIVATE_KEY_FILE"))
    parser.add_argument("--key-id", default=os.getenv("GHOSTCAP_SIGNING_KEY_ID"))
    parser.add_argument("--observer-id", default=os.getenv("GHOSTCAP_SIGNING_OBSERVER_ID"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--allow-remote-bind", action="store_true")
    args = parser.parse_args(argv)
    auth_mode = os.getenv("GHOSTCAP_SIGNING_AUTH_MODE", "bearer")
    token = os.getenv("GHOSTCAP_SIGNING_BEARER_TOKEN")
    private_key_b64 = os.getenv("GHOSTCAP_SIGNING_PRIVATE_KEY_B64")
    oidc_validator = None
    if auth_mode not in {"bearer", "github_oidc"}:
        parser.error("GHOSTCAP_SIGNING_AUTH_MODE must be bearer or github_oidc")

    if auth_mode == "github_oidc":
        if os.getenv("GHOSTCAP_SIGNING_EPHEMERAL_KEY") != "1":
            parser.error("GitHub OIDC signer mode requires GHOSTCAP_SIGNING_EPHEMERAL_KEY=1")
        if args.private_key_file is not None or private_key_b64 is not None:
            parser.error("ephemeral GitHub OIDC mode refuses configured private-key material")
        if args.observer_id is None:
            parser.error("set GHOSTCAP_SIGNING_OBSERVER_ID")
        if args.host not in {"127.0.0.1", "::1", "localhost"} and not args.allow_remote_bind:
            parser.error("remote bind requires --allow-remote-bind behind TLS/mTLS ingress")
        try:
            oidc_validator = GitHubActionsOIDCValidator(
                audience=os.environ["GHOSTCAP_SIGNING_OIDC_AUDIENCE"],
                repository=os.environ["GHOSTCAP_SIGNING_GITHUB_REPOSITORY"],
                ref=os.environ["GHOSTCAP_SIGNING_GITHUB_REF"],
                workflow_ref=os.environ["GHOSTCAP_SIGNING_GITHUB_WORKFLOW_REF"],
                additional_workflow_refs=tuple(
                    value for value in os.getenv("GHOSTCAP_SIGNING_GITHUB_WORKFLOW_REFS", "").split(",")
                    if value
                ),
            )
        except (KeyError, ValueError) as exc:
            parser.error(f"GitHub OIDC policy is incomplete: {exc}")
        ephemeral_key = Ed25519PrivateKey.generate()
        private_key_pem = ephemeral_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        public_key_pem = ephemeral_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        key_id = "github-oidc-" + hashlib.sha256(public_key_pem).hexdigest()[:20]
        token = None
    else:
        if (args.private_key_file is None) == (private_key_b64 is None):
            parser.error("configure exactly one of GHOSTCAP_SIGNING_PRIVATE_KEY_FILE or GHOSTCAP_SIGNING_PRIVATE_KEY_B64")
        if args.key_id is None or args.observer_id is None:
            parser.error("set GHOSTCAP_SIGNING_KEY_ID and GHOSTCAP_SIGNING_OBSERVER_ID")
        if token is None or len(token) < 32:
            parser.error("GHOSTCAP_SIGNING_BEARER_TOKEN must contain at least 32 characters")
        if args.host not in {"127.0.0.1", "::1", "localhost"} and not args.allow_remote_bind:
            parser.error("remote bind requires --allow-remote-bind behind TLS/mTLS ingress")
        key_id = args.key_id
        try:
            if private_key_b64 is not None:
                if len(private_key_b64) > 100_000:
                    raise ValueError("signing service base64 private key exceeds the size limit")
                private_key_pem = base64.b64decode(
                    private_key_b64 + ("=" * (-len(private_key_b64) % 4)),
                    validate=True,
                )
                if len(private_key_pem) > 64 * 1024:
                    raise ValueError("signing service private key exceeds 64 KiB")
            else:
                private_key_pem = _load_private_key_file(args.private_key_file)
        except ValueError as exc:
            parser.error(str(exc))

    try:
        from uvicorn import run
        service = Ed25519SigningService(
            private_key_pem=private_key_pem,
            key_id=key_id,
            observer_id=args.observer_id,
            bearer_token=token,
        )
        validation_bearer_token = os.getenv("GHOSTCAP_SIGNING_VALIDATION_BEARER_TOKEN")
        app = create_app(
            service,
            oidc_validator=oidc_validator,
            validation_bearer_token=validation_bearer_token,
        )
    except (ImportError, RuntimeError, ValueError) as exc:
        print(f"ghostcap-signing-service: {exc}", file=sys.stderr)
        return 2
    run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
