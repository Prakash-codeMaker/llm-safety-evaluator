"""Authenticated HTTP boundary for a separately operated SQLite system of record.

The agent sends an action request and a signed authorization decision. The
service derives tenant/run/principal from a mandatory request authenticator,
looks up an operator-registered operation, verifies the remote witness
signature, executes the database mutation in SQLite's transaction and returns
a separately signed effect receipt. Identity is never accepted from the body.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping

from .authorization_policy_verifier import POLICY_VERIFIED_DECISION
from .authorization_witness import verify_authorization_receipt
from .context_attestation import canonical_json
from .sqlite_effect_store import (
    SQLiteEffectExecution,
    SQLiteEffectIdentity,
    SQLiteEffectIdempotencyConflict,
    SQLiteTransactionalEffectStore,
    verify_sqlite_effect_receipt,
)

_REQUEST_FIELDS = {
    "call_id",
    "tool",
    "idempotency_key",
    "arguments",
    "authorization_decision",
}
_RESPONSE_FIELDS = {"result", "effects", "receipt", "replayed"}
_MAX_REQUEST_BYTES = 256 * 1024
_MAX_RESPONSE_BYTES = 1024 * 1024
_IDENTITY_LIMIT = 256
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


class SQLiteEffectServiceError(RuntimeError):
    """The remote system-of-record effect service could not complete safely."""


class SQLiteEffectServiceAuthenticationError(SQLiteEffectServiceError):
    """The remote system-of-record effect service rejected the client."""


class SQLiteEffectServiceConflict(SQLiteEffectServiceError):
    """A business idempotency key is bound to a different action."""


class SQLiteEffectServiceUnavailable(SQLiteEffectServiceError):
    """The remote effect service or its system of record is unavailable."""


def _path_value(arguments: dict[str, Any], path: str) -> Any:
    value: Any = arguments
    for part in path.split("."):
        if type(value) is not dict or part not in value:
            raise ValueError("configured idempotency argument is missing")
        value = value[part]
    return value


class AuthorizationWitnessReceiptVerifier:
    """Cryptographically verify an independent, policy-validated witness receipt.

    Pin the witness public key, witness ID and key ID out of band. The receipt
    must be fresh and bind exactly to the presented ALLOW decision. Policy
    validation is mandatory by default: the witness must have independently
    evaluated evidence against a signed, pinned policy bundle.
    """

    def __init__(
        self,
        *,
        trusted_public_key: str | bytes,
        expected_witness_id: str,
        expected_key_id: str,
        require_policy_validation: bool = True,
        max_age_seconds: int = 300,
        future_skew_seconds: int = 30,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if type(expected_witness_id) is not str or not expected_witness_id:
            raise ValueError("expected_witness_id is required")
        if type(expected_key_id) is not str or not expected_key_id:
            raise ValueError("expected_key_id is required")
        if type(require_policy_validation) is not bool:
            raise TypeError("require_policy_validation must be a boolean")
        if type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 86400:
            raise ValueError("max_age_seconds must be between 1 and 86400")
        if type(future_skew_seconds) is not int or not 0 <= future_skew_seconds <= 300:
            raise ValueError("future_skew_seconds must be between 0 and 300")
        if not callable(clock):
            raise TypeError("clock must be callable")
        from .authorization_witness import _load_public_key
        _load_public_key(trusted_public_key)
        self.trusted_public_key = trusted_public_key
        self.expected_witness_id = expected_witness_id
        self.expected_key_id = expected_key_id
        self.require_policy_validation = require_policy_validation
        self.max_age_seconds = max_age_seconds
        self.future_skew_seconds = future_skew_seconds
        self.clock = clock

    def __call__(self, decision_with_receipt: dict[str, Any]) -> bool:
        try:
            if type(decision_with_receipt) is not dict:
                return False
            receipt = decision_with_receipt.get("witness_receipt")
            if type(receipt) is not dict:
                return False
            decision = {
                key: value
                for key, value in decision_with_receipt.items()
                if key != "witness_receipt"
            }
            if decision.get("decision") != "ALLOW":
                return False
            if not verify_authorization_receipt(
                receipt,
                decision,
                trusted_public_key=self.trusted_public_key,
                expected_witness_id=self.expected_witness_id,
                expected_key_id=self.expected_key_id,
            ):
                return False
            if self.require_policy_validation:
                if receipt.get("scheme") != POLICY_VERIFIED_DECISION:
                    return False
                if receipt.get("policy_bundle_sha256") != decision.get("policy_sha256"):
                    return False
                if type(receipt.get("evaluation_sha256")) is not str or not _DIGEST.fullmatch(
                    receipt["evaluation_sha256"]
                ):
                    return False
                if type(receipt.get("policy_issuer_id")) is not str or not receipt["policy_issuer_id"]:
                    return False
            witnessed_at = receipt.get("witnessed_at")
            if type(witnessed_at) is not str:
                return False
            witnessed = datetime.fromisoformat(witnessed_at.replace("Z", "+00:00"))
            if witnessed.tzinfo is None:
                return False
            delta = float(self.clock()) - witnessed.timestamp()
            return -self.future_skew_seconds <= delta <= self.max_age_seconds
        except Exception:
            return False


@dataclass(frozen=True)
class SQLiteEffectOperation:
    """One operator-registered operation; callbacks are trusted service code."""

    policy_sha256: str
    idempotency_argument: str
    execute: Callable[..., dict[str, Any]]
    state_snapshot: Callable[..., dict[str, Any] | None]
    effect_observer: Callable[..., list[dict[str, Any]]]
    execute_with_call_id: Callable[..., dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        if type(self.policy_sha256) is not str or not _DIGEST.fullmatch(self.policy_sha256):
            raise ValueError("operation policy_sha256 must be a lowercase SHA-256 digest")
        if (
            type(self.idempotency_argument) is not str
            or not self.idempotency_argument
            or len(self.idempotency_argument) > 512
            or any(not part for part in self.idempotency_argument.split("."))
        ):
            raise ValueError("operation idempotency_argument must be a dotted argument path")
        if self.execute is not None and not callable(self.execute):
            raise TypeError("execute must be callable when configured")
        if self.execute_with_call_id is not None and not callable(self.execute_with_call_id):
            raise TypeError("execute_with_call_id must be callable when configured")
        if self.execute is None and self.execute_with_call_id is None:
            raise TypeError("an execute or execute_with_call_id callback is required")
        if not callable(self.state_snapshot) or not callable(self.effect_observer):
            raise TypeError("state_snapshot and effect_observer callbacks must be callable")


class SQLiteEffectService:
    """Server-side service facade with a closed, operator-owned operation registry."""

    def __init__(
        self,
        *,
        store: SQLiteTransactionalEffectStore,
        operations: Mapping[str, SQLiteEffectOperation],
    ) -> None:
        if not isinstance(store, SQLiteTransactionalEffectStore):
            raise TypeError("store must be a SQLiteTransactionalEffectStore")
        if not isinstance(operations, Mapping) or not operations:
            raise ValueError("at least one registered operation is required")
        cleaned: dict[str, SQLiteEffectOperation] = {}
        for name, operation in operations.items():
            if type(name) is not str or not name or len(name) > _IDENTITY_LIMIT:
                raise ValueError("operation names must be non-empty bounded strings")
            if not isinstance(operation, SQLiteEffectOperation):
                raise TypeError("operations must map names to SQLiteEffectOperation values")
            cleaned[name] = operation
        self.store = store
        self.operations = cleaned

    def execute(self, identity: SQLiteEffectIdentity, body: dict[str, Any]) -> SQLiteEffectExecution:
        if not isinstance(identity, SQLiteEffectIdentity):
            raise PermissionError("authenticated request identity is required")
        if type(body) is not dict or set(body) != _REQUEST_FIELDS:
            raise ValueError("effect request has missing or unsupported fields")
        for field in ("call_id", "tool", "idempotency_key"):
            value = body[field]
            if type(value) is not str or not value or len(value) > _IDENTITY_LIMIT:
                raise ValueError(f"{field} must be a non-empty bounded string")
        tool = body["tool"]
        operation = self.operations.get(tool) if type(tool) is str else None
        if operation is None:
            raise PermissionError("tool is not registered by this system-of-record service")
        arguments = body["arguments"]
        if type(arguments) is not dict:
            raise ValueError("arguments must be an object")
        decision = body["authorization_decision"]
        if type(decision) is not dict:
            raise ValueError("authorization_decision must be an object")
        if decision.get("policy_sha256") != operation.policy_sha256:
            raise PermissionError("authorization policy is not pinned for this operation")
        expected_idempotency_key = _path_value(arguments, operation.idempotency_argument)
        if type(expected_idempotency_key) not in (str, int) or type(expected_idempotency_key) is bool:
            raise ValueError("configured idempotency argument must be a string or integer")
        if str(expected_idempotency_key) != body["idempotency_key"]:
            raise PermissionError("business idempotency key does not match the pinned policy argument")
        execute_callback = operation.execute
        if operation.execute_with_call_id is not None:
            # Preserve the existing four-argument callback contract while
            # allowing transaction callbacks that enqueue external effects to
            # bind those outbox rows to the authenticated tool call ID.
            def execute_callback(tx, effect_identity, effect_tool, effect_arguments):
                return operation.execute_with_call_id(
                    tx,
                    effect_identity,
                    effect_tool,
                    effect_arguments,
                    body["call_id"],
                )
        return self.store.execute_once(
            identity=identity,
            call_id=body["call_id"],
            tool=tool,
            idempotency_key=body["idempotency_key"],
            arguments=arguments,
            authorization_decision=decision,
            execute=execute_callback,
            state_snapshot=operation.state_snapshot,
            effect_observer=operation.effect_observer,
        )


def create_sqlite_effect_service_app(
    service: SQLiteEffectService,
    *,
    identity_resolver: Callable[[Any], SQLiteEffectIdentity],
) -> Any:
    """Create an authenticated ASGI app.

    identity_resolver is the trust boundary: it must authenticate the request
    credential (OIDC/JWT, mTLS-derived principal or equivalent) and return the
    host-authenticated run/principal/tenant. Never derive identity from body
    fields or untrusted forwarding headers.
    """
    from fastapi import FastAPI, HTTPException, Request
    from starlette.concurrency import run_in_threadpool

    if not isinstance(service, SQLiteEffectService) or not callable(identity_resolver):
        raise TypeError("service and mandatory identity_resolver are required")
    app = FastAPI(
        title="GHOSTCAP SQLite system-of-record effect service",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    async def execute_effect(request):
        try:
            identity = identity_resolver(request)
            if inspect.isawaitable(identity):
                identity = await identity
        except Exception:
            raise HTTPException(status_code=401, detail="unauthorized") from None
        if not isinstance(identity, SQLiteEffectIdentity):
            raise HTTPException(status_code=401, detail="unauthorized")
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > _MAX_REQUEST_BYTES:
                    raise HTTPException(status_code=413, detail="request too large")
            except ValueError:
                raise HTTPException(status_code=400, detail="invalid content length") from None
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(status_code=415, detail="application/json required")
        raw = await request.body()
        if len(raw) > _MAX_REQUEST_BYTES:
            raise HTTPException(status_code=413, detail="request too large")
        try:
            body = json.loads(raw.decode("utf-8"))
            if type(body) is not dict or set(body) != _REQUEST_FIELDS:
                raise ValueError("unsupported request shape")
            if len(canonical_json(body)) > _MAX_REQUEST_BYTES:
                raise ValueError("request too large")
        except (UnicodeError, json.JSONDecodeError, TypeError, ValueError, RecursionError):
            raise HTTPException(status_code=400, detail="invalid request") from None
        try:
            result = await run_in_threadpool(service.execute, identity, body)
        except SQLiteEffectIdempotencyConflict:
            raise HTTPException(status_code=409, detail="idempotency conflict") from None
        except PermissionError:
            raise HTTPException(status_code=403, detail="action not authorized") from None
        except ValueError:
            raise HTTPException(status_code=422, detail="invalid effect request") from None
        except Exception:
            raise HTTPException(status_code=503, detail="system-of-record effect unavailable") from None
        return {
            "result": result.result,
            "effects": result.effects,
            "receipt": result.receipt,
            "replayed": result.replayed,
        }

    # Resolve the locally imported optional Request class before FastAPI builds
    # the endpoint dependency graph; postponed annotations otherwise become
    # an unresolved ForwardRef and FastAPI treats request as a query parameter.
    execute_effect.__annotations__["request"] = Request
    app.post("/v1/effects/execute")(execute_effect)

    return app


class SQLiteEffectServiceClient:
    """Agent-side HTTP client that pins and verifies system-of-record receipts."""

    def __init__(
        self,
        base_url: str,
        *,
        authorization_header_provider: Callable[
            [SQLiteEffectIdentity, str, str, dict[str, Any]], str
        ],
        trusted_effect_issuers: Mapping[str, Mapping[str, str | bytes]],
        expected_database_id: str,
        timeout: float = 10.0,
    ) -> None:
        parsed = urllib.parse.urlparse(base_url)
        if (
            parsed.scheme not in {"https", "http"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("effect service URL must be HTTP(S), without credentials, query or fragment")
        if parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError("remote effect services require HTTPS")
        if not callable(authorization_header_provider):
            raise TypeError("authorization_header_provider is mandatory")
        if type(expected_database_id) is not str or not expected_database_id:
            raise ValueError("expected_database_id is required")
        if not isinstance(trusted_effect_issuers, Mapping) or not trusted_effect_issuers:
            raise ValueError("out-of-band trusted_effect_issuers are required")
        if not isinstance(timeout, (int, float)) or timeout <= 0 or timeout > 60:
            raise ValueError("timeout must be >0 and <=60 seconds")
        self.base_url = base_url.rstrip("/")
        self.authorization_header_provider = authorization_header_provider
        self.trusted_effect_issuers = trusted_effect_issuers
        self.expected_database_id = expected_database_id
        self.timeout = float(timeout)

    def _post(self, payload: dict[str, Any], authorization: str) -> dict[str, Any]:
        request = urllib.request.Request(
            self.base_url + "/v1/effects/execute",
            data=canonical_json(payload),
            method="POST",
            headers={
                "Authorization": authorization,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise SQLiteEffectServiceAuthenticationError("effect service rejected client credentials") from None
            if exc.code == 403:
                raise PermissionError("system-of-record service rejected the action") from None
            if exc.code == 409:
                raise SQLiteEffectServiceConflict("system-of-record idempotency conflict") from None
            if exc.code in {400, 413, 415, 422}:
                raise SQLiteEffectServiceError(f"effect service rejected request (HTTP {exc.code})") from None
            raise SQLiteEffectServiceUnavailable(f"effect service failed (HTTP {exc.code})") from None
        except (urllib.error.URLError, TimeoutError):
            raise SQLiteEffectServiceUnavailable("effect service request failed") from None
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise SQLiteEffectServiceUnavailable("effect service response exceeded size limit")
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise SQLiteEffectServiceUnavailable("effect service returned invalid JSON") from None
        if type(value) is not dict or set(value) != _RESPONSE_FIELDS:
            raise SQLiteEffectServiceUnavailable("effect service returned an unsupported response")
        return value

    def execute_once(
        self,
        *,
        identity: SQLiteEffectIdentity,
        call_id: str,
        tool: str,
        idempotency_key: str,
        arguments: dict[str, Any],
        authorization_decision: Any,
    ) -> SQLiteEffectExecution:
        if not isinstance(identity, SQLiteEffectIdentity):
            raise TypeError("identity must be host-authenticated SQLiteEffectIdentity")
        for name, value in (("call_id", call_id), ("tool", tool), ("idempotency_key", idempotency_key)):
            if type(value) is not str or not value or len(value) > _IDENTITY_LIMIT:
                raise ValueError(f"{name} is invalid")
        if type(arguments) is not dict:
            raise ValueError("arguments must be an object")
        if hasattr(authorization_decision, "to_dict") and callable(authorization_decision.to_dict):
            decision = authorization_decision.to_dict()
        else:
            decision = authorization_decision
        if type(decision) is not dict or decision.get("decision") != "ALLOW":
            raise PermissionError("a GHOSTCAP ALLOW decision is required")
        arguments_sha256 = hashlib.sha256(canonical_json(arguments)).hexdigest()
        expected = {
            "run_id": identity.run_id,
            "principal_id": identity.principal_id,
            "tenant_id": identity.tenant_id,
            "call_id": call_id,
            "tool": tool,
            "arguments_sha256": arguments_sha256,
        }
        for field, value in expected.items():
            if decision.get(field) != value:
                raise PermissionError(f"authorization decision binding mismatch: {field}")
        if type(decision.get("witness_receipt")) is not dict:
            raise PermissionError("authorization decision has no witness receipt")
        detached_arguments = json.loads(canonical_json(arguments).decode("utf-8"))
        authorization = self.authorization_header_provider(
            identity, call_id, tool, detached_arguments
        )
        if type(authorization) is not str or not authorization or len(authorization) > 8192:
            raise SQLiteEffectServiceAuthenticationError("effect service credential unavailable")
        payload = {
            "call_id": call_id,
            "tool": tool,
            "idempotency_key": idempotency_key,
            "arguments": detached_arguments,
            "authorization_decision": decision,
        }
        response = self._post(payload, authorization)
        result = response["result"]
        effects = response["effects"]
        receipt = response["receipt"]
        replayed = response["replayed"]
        if type(result) is not dict or type(effects) is not list or type(replayed) is not bool:
            raise SQLiteEffectServiceUnavailable("effect service returned invalid result fields")
        expected_scope = {
            "database_id": self.expected_database_id,
            "tenant_id": identity.tenant_id,
            "principal_id": identity.principal_id,
            "tool": tool,
            "arguments_sha256": arguments_sha256,
            "idempotency_key_sha256": hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest(),
        }
        try:
            body = verify_sqlite_effect_receipt(
                receipt,
                trusted_effect_issuers=self.trusted_effect_issuers,
                result=result,
                effects=effects,
                expected_scope=expected_scope,
            )
        except Exception:
            raise SQLiteEffectServiceUnavailable("system-of-record receipt failed verification") from None
        if not replayed and (
            body["run_id"] != identity.run_id or body["call_id"] != call_id
        ):
            raise SQLiteEffectServiceUnavailable("new effect receipt is not bound to the submitted call")
        return SQLiteEffectExecution(
            result=result,
            effects=effects,
            receipt=receipt,
            replayed=replayed,
        )
