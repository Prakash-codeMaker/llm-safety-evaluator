"""PostgreSQL-backed source-context issuer for GHOSTCAP."""
from __future__ import annotations
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from .context_attestation import create_signed_context_attestation, wrap_context_attestation
from .signing import Ed25519Signer, resolve_ed25519_signer, verify_signer_key_id

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_SELECT = re.compile(r"^\s*SELECT\b", re.IGNORECASE)


class SourceContextIssuerError(RuntimeError):
    """Source lookup or transport failed; authorization must fail closed."""


class SourceContextNotFound(SourceContextIssuerError):
    """No source record matched the lookup."""


class SourceContextAmbiguous(SourceContextIssuerError):
    """The configured query returned multiple rows."""


@dataclass(frozen=True)
class AuthenticatedSourceIdentity:
    principal_id: str
    tenant_id: str

    def __post_init__(self):
        for name, value in (("principal_id", self.principal_id), ("tenant_id", self.tenant_id)):
            if type(value) is not str or not value or len(value) > 256:
                raise ValueError(f"{name} is invalid")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _query(value: str) -> str:
    if type(value) is not str or not value or len(value) > 8192:
        raise ValueError("context_query must be a bounded SELECT")
    sql = value.strip()
    if not _SELECT.match(sql) or any(x in sql for x in (";", "\x00", "--", "/*")):
        raise ValueError("context_query must be one operator-owned SELECT")
    return sql


def _arg_params(arguments: Mapping[str, Any]) -> dict[str, Any]:
    result = {}
    for key, value in arguments.items():
        if type(key) is str and _IDENTIFIER.fullmatch(key) and (type(value) in (str, int, float, bool) or value is None):
            result["arg_" + key] = value
    return result


def _column_names(description: Any) -> list[str]:
    names = []
    for item in description or ():
        name = getattr(item, "name", None)
        if name is None:
            name = item[0]
        if type(name) is not str or not name or name in names:
            raise SourceContextIssuerError("source query returned invalid column names")
        names.append(name)
    if not names:
        raise SourceContextIssuerError("source query returned no named columns")
    return names


class PostgresSourceContextIssuer:
    """Read minimal context in a read-only PostgreSQL transaction and sign it."""

    def __init__(
        self, *, dsn: str, context_query: str, issuer_id: str, key_id: str,
        private_key_pem: str | bytes | None = None,
        signer: Ed25519Signer | None = None,
        audience: str, policy_sha256: str,
        ttl_seconds: int = 60, statement_timeout_ms: int = 2000,
        connect_factory: Callable[[str], Any] | None = None,
    ):
        if type(dsn) is not str or not dsn or len(dsn) > 4096:
            raise ValueError("PostgreSQL DSN is invalid")
        for field, value, limit in (("issuer_id", issuer_id, 128), ("key_id", key_id, 128), ("audience", audience, 256)):
            if type(value) is not str or not value or len(value) > limit:
                raise ValueError(f"{field} is invalid")
        if type(policy_sha256) is not str or not re.fullmatch(r"[0-9a-f]{64}", policy_sha256):
            raise ValueError("policy_sha256 is invalid")
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 300:
            raise ValueError("ttl_seconds must be 1..300")
        if type(statement_timeout_ms) is not int or not 100 <= statement_timeout_ms <= 30000:
            raise ValueError("statement_timeout_ms is invalid")
        resolved_signer = resolve_ed25519_signer(
            private_key_pem=private_key_pem,
            signer=signer,
        )
        verify_signer_key_id(signer=resolved_signer, key_id=key_id)
        self.dsn = dsn
        self.context_query = _query(context_query)
        self.issuer_id, self.key_id = issuer_id, key_id
        self._signer = resolved_signer
        self.audience, self.policy_sha256 = audience, policy_sha256
        self.ttl_seconds, self.statement_timeout_ms = ttl_seconds, statement_timeout_ms
        self.connect_factory = connect_factory

    def _connect(self):
        if self.connect_factory:
            return self.connect_factory(self.dsn)
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("install ghostcap-eval[postgres-context-issuer] for PostgreSQL support") from exc
        return psycopg.connect(self.dsn, autocommit=True)

    def _lookup(self, identity: AuthenticatedSourceIdentity, run_id: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        params = _arg_params(arguments)
        params.update({"principal_id": identity.principal_id, "tenant_id": identity.tenant_id, "run_id": run_id, "tool": tool})
        conn = cur = None
        try:
            conn = self._connect()
            cur = conn.cursor()
            cur.execute("BEGIN READ ONLY")
            cur.execute("SELECT set_config('statement_timeout', %s, true)", (f"{self.statement_timeout_ms}ms",))
            cur.execute(self.context_query, params)
            row = cur.fetchone()
            if row is None:
                raise SourceContextNotFound("source record not found")
            names = _column_names(cur.description)
            record = ({name: row[name] for name in names} if isinstance(row, Mapping) else dict(zip(names, row)))
            if len(record) != len(names):
                raise SourceContextIssuerError("source row shape invalid")
            if cur.fetchone() is not None:
                raise SourceContextAmbiguous("source query was ambiguous")
            context = {"verified": record}
            _canonical(context)
            conn.rollback()
            return context
        except (SourceContextNotFound, SourceContextAmbiguous, SourceContextIssuerError):
            if conn is not None:
                try: conn.rollback()
                except Exception: pass
            raise
        except Exception:
            if conn is not None:
                try: conn.rollback()
                except Exception: pass
            raise SourceContextIssuerError("source-of-truth lookup failed") from None
        finally:
            if cur is not None:
                try: cur.close()
                except Exception: pass
            if conn is not None:
                try: conn.close()
                except Exception: pass

    def issue(self, *, identity: AuthenticatedSourceIdentity, run_id: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(identity, AuthenticatedSourceIdentity):
            raise TypeError("identity must come from the configured authentication resolver")
        if type(run_id) is not str or not run_id or len(run_id) > 256:
            raise ValueError("run_id is invalid")
        if type(tool) is not str or not tool or len(tool) > 256:
            raise ValueError("tool is invalid")
        if type(arguments) is not dict or len(_canonical(arguments)) > 131072:
            raise ValueError("arguments must be an object under 128 KiB")
        context = self._lookup(identity, run_id, tool, arguments)
        return create_signed_context_attestation(
            context, issuer_id=self.issuer_id, key_id=self.key_id, private_key_pem=None,
            signer=self._signer,
            audience=self.audience, run_id=run_id, principal_id=identity.principal_id,
            tenant_id=identity.tenant_id, tool=tool, arguments=arguments,
            policy_sha256=self.policy_sha256, ttl_seconds=self.ttl_seconds,
        )


def create_postgres_context_issuer_app(issuer: PostgresSourceContextIssuer, *, identity_resolver: Callable[[Any], AuthenticatedSourceIdentity]) -> Any:
    """FastAPI app requiring an independently verified request identity."""
    from fastapi import FastAPI, Header, HTTPException
    if not isinstance(issuer, PostgresSourceContextIssuer) or not callable(identity_resolver):
        raise TypeError("issuer and mandatory identity_resolver are required")
    app = FastAPI(title="GHOSTCAP PostgreSQL context issuer", docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/v1/context/attest")
    def attest(body: dict[str, Any], authorization: str | None = Header(default=None)):
        if type(body) is not dict or set(body) != {"run_id", "tool", "arguments"}:
            raise HTTPException(status_code=400, detail="invalid request")
        try:
            if len(_canonical(body)) > 192 * 1024:
                raise HTTPException(status_code=413, detail="request too large")
        except (TypeError, ValueError, RecursionError):
            raise HTTPException(status_code=400, detail="invalid JSON payload") from None
        try:
            identity = identity_resolver(authorization)
        except Exception:
            raise HTTPException(status_code=401, detail="unauthorized") from None
        if not isinstance(identity, AuthenticatedSourceIdentity):
            raise HTTPException(status_code=401, detail="unauthorized")
        try:
            token = issuer.issue(identity=identity, run_id=body["run_id"], tool=body["tool"], arguments=body["arguments"])
        except SourceContextNotFound:
            raise HTTPException(status_code=404, detail="source record not found") from None
        except SourceContextAmbiguous:
            raise HTTPException(status_code=409, detail="source query ambiguous") from None
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="invalid request") from None
        except Exception:
            raise HTTPException(status_code=503, detail="source context unavailable") from None
        return {"attestation": token}
    return app


class PostgresContextIssuerClient:
    """Trusted-context-provider client; source service derives identity from credentials."""

    def __init__(
        self, base_url: str, *, policy_sha256: str, bearer_token: str | None = None,
        authorization_header_provider: Callable[[str, str, str, str, dict[str, Any]], str] | None = None,
        timeout: float = 5.0,
    ):
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("source issuer URL must be HTTP(S), without credentials, query or fragment")
        if parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError("remote source issuers require HTTPS")
        if (bearer_token is None) == (authorization_header_provider is None):
            raise ValueError("configure one bearer_token or authorization_header_provider")
        if bearer_token is not None and (type(bearer_token) is not str or len(bearer_token) < 32):
            raise ValueError("source bearer token must contain at least 32 characters")
        if authorization_header_provider is not None and not callable(authorization_header_provider):
            raise TypeError("authorization_header_provider must be callable")
        if type(policy_sha256) is not str or not re.fullmatch(r"[0-9a-f]{64}", policy_sha256):
            raise ValueError("policy_sha256 is invalid")
        if not isinstance(timeout, (int, float)) or timeout <= 0 or timeout > 60:
            raise ValueError("timeout must be >0 and <=60 seconds")
        self.base_url, self.policy_sha256 = base_url.rstrip("/"), policy_sha256
        self.bearer_token, self.authorization_header_provider = bearer_token, authorization_header_provider
        self.timeout = float(timeout)

    def __call__(self, run_id: str, principal_id: str, tenant_id: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        auth = self.authorization_header_provider(run_id, principal_id, tenant_id, tool, deepcopy(arguments)) if self.authorization_header_provider else "Bearer " + str(self.bearer_token)
        if type(auth) is not str or not auth or len(auth) > 8192:
            raise SourceContextIssuerError("source issuer credential unavailable")
        payload = {"run_id": run_id, "tool": tool, "arguments": deepcopy(arguments)}
        req = urllib.request.Request(self.base_url + "/v1/context/attest", data=_canonical(payload), method="POST", headers={"Authorization": auth, "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                raw = response.read(256 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            raise SourceContextIssuerError(f"source issuer rejected request (HTTP {exc.code})") from None
        except (urllib.error.URLError, TimeoutError):
            raise SourceContextIssuerError("source issuer request failed") from None
        if len(raw) > 256 * 1024:
            raise SourceContextIssuerError("source issuer response too large")
        try:
            result = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise SourceContextIssuerError("source issuer returned invalid JSON") from None
        token = result.get("attestation") if type(result) is dict else None
        body = token.get("body") if type(token) is dict else None
        if type(body) is not dict or body.get("run_id") != run_id or body.get("tool") != tool or body.get("policy_sha256") != self.policy_sha256 or body.get("arguments_sha256") != hashlib.sha256(_canonical(arguments)).hexdigest():
            raise SourceContextIssuerError("source attestation is not bound to this request")
        return wrap_context_attestation(token)
