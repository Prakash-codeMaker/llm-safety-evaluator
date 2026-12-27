"""Authenticated HTTP API for the GHOSTCAP sandbox action backend.

The bearer credential identifies a principal in the service's own trust
configuration. The request body cannot choose its principal or idempotency key.
The backend performs the actual authorization and mutation; the HTTP layer only
translates authenticated requests into that backend protocol.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Protocol

from .action_gateway import (
    ActionAuthorizationDenied,
    BackendRefundPolicy,
    IdempotencyConflict,
    SandboxRefundBackend,
    StaleResourceVersion,
)
from .capture_service import (
    _RequestBodyLimitMiddleware,
    _reject_nonstandard_json_constant,
    _strict_json_object_pairs,
)
from .postgres_action_gateway import PostgresRefundBackend

_ACTION_BODY_FIELDS = {
    "run_id",
    "task_id",
    "action_id",
    "tool_call_id",
    "policy_id",
    "policy_version",
    "contract_sha256",
    "amount_minor",
    "currency",
    "expected_resource_version",
}
_POLICY_FIELDS = {
    "policy_id",
    "policy_version",
    "contract_sha256",
    "allowed_principal_ids",
    "allowed_resource_ids",
    "allowed_action_ids",
    "currency",
    "max_refund_minor",
}
_MAX_CONFIG_BYTES = 64 * 1024


class RefundActionBackend(Protocol):
    """Common resource-owning backend surface used by the authenticated HTTP API."""

    policy: BackendRefundPolicy

    def get_resource(self, resource_id: str) -> dict[str, Any] | None: ...

    def execute_refund(
        self,
        raw_request: Any,
        *,
        authenticated_principal_id: str,
    ) -> dict[str, Any]: ...

    def get_action_receipt(
        self,
        transaction_id: str,
        *,
        authenticated_principal_id: str,
    ) -> dict[str, Any] | None: ...


def _validated_principal_tokens(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping) or not value:
        raise ValueError("principal_tokens must be a non-empty token-to-principal mapping")
    result: dict[str, str] = {}
    for token, principal in value.items():
        if type(token) is not str or not token.isascii() or len(token) < 32 or len(token) > 4096 or any(c.isspace() for c in token):
            raise ValueError("each action-service bearer token must be 32-4096 non-whitespace characters")
        if type(principal) is not str or not principal or len(principal) > 256:
            raise ValueError("each action-service principal must be a non-empty identifier")
        if any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:/-" for c in principal):
            raise ValueError("action-service principal contains unsupported characters")
        result[token] = principal
    return result


def _read_private_file(path: Path, label: str) -> bytes:
    if path.is_symlink():
        raise ValueError(f"{label} file must not be a symbolic link")
    try:
        info = path.stat()
    except OSError as exc:
        raise ValueError(f"{label} file is unavailable") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{label} path must identify a regular file")
    if os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError(f"{label} file permissions must be 0600 or stricter")
    if info.st_size <= 0 or info.st_size > _MAX_CONFIG_BYTES:
        raise ValueError(f"{label} file must be between 1 byte and 64 KiB")
    raw = path.read_bytes()
    if len(raw) != info.st_size or len(raw) > _MAX_CONFIG_BYTES:
        raise ValueError(f"{label} file changed while being read")
    return raw


def _read_strict_json_file(path: Path, label: str) -> Any:
    raw = _read_private_file(path, label)
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_strict_json_object_pairs,
            parse_constant=_reject_nonstandard_json_constant,
        )
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise ValueError(f"{label} file must contain strict JSON without duplicate keys") from exc


def create_app(
    backend: RefundActionBackend,
    *,
    principal_tokens: Mapping[str, str],
):
    """Create the HTTP action service over a server-owned resource backend.

    The backend may be the local SQLite reference backend or the optional
    PostgreSQL backend. Each token maps to a principal configured outside the
    agent runtime; the service never accepts identity from the model/request body.
    """
    try:
        from fastapi import FastAPI, Header, HTTPException
        from fastapi.responses import JSONResponse
    except ImportError as exc:
        raise RuntimeError(
            "GHOSTCAP action HTTP service requires the optional 'capture-service' extra"
        ) from exc

    if (
        not isinstance(getattr(backend, "policy", None), BackendRefundPolicy)
        or any(
            not callable(getattr(backend, name, None))
            for name in ("get_resource", "execute_refund", "get_action_receipt")
        )
    ):
        raise ValueError("backend must implement the resource-owning refund backend protocol")
    credentials = _validated_principal_tokens(principal_tokens)
    app = FastAPI(title="GHOSTCAP resource-owning action service", version="0.1.0")
    app.add_middleware(
        _RequestBodyLimitMiddleware,
        max_body_bytes=64 * 1024,
    )

    def authenticate(authorization: str | None) -> str:
        if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="unauthorized")
        supplied = authorization[7:]
        if not supplied or not supplied.isascii() or len(supplied) > 4096:
            raise HTTPException(status_code=401, detail="unauthorized")
        matched_principal = None
        # Scan every configured credential and use constant-time comparisons.
        # Do not log the supplied bearer token or the matching credential.
        for configured_token, principal_id in credentials.items():
            if hmac.compare_digest(supplied, configured_token):
                matched_principal = principal_id
        if matched_principal is None:
            raise HTTPException(status_code=401, detail="unauthorized")
        return matched_principal

    def translate_action_error(exc: Exception) -> None:
        if isinstance(exc, StaleResourceVersion):
            raise HTTPException(status_code=409, detail="resource version is stale")
        if isinstance(exc, IdempotencyConflict):
            raise HTTPException(status_code=409, detail="idempotency or tool-call identity conflict")
        if isinstance(exc, ActionAuthorizationDenied):
            raise HTTPException(status_code=403, detail="action is not authorized")
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=422, detail="action request is invalid")
        raise HTTPException(status_code=500, detail="action service internal error")

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "ghostcap-action"}

    @app.get("/v1/resources/{resource_id}")
    def get_resource(
        resource_id: str,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ):
        principal = authenticate(authorization)
        try:
            resource = backend.get_resource(resource_id)
            if (
                resource is None
                or resource["owner_id"] != principal
                or resource_id not in backend.policy.allowed_resource_ids
            ):
                raise HTTPException(status_code=404, detail="resource not found")
            return {
                "resource_id": resource["resource_id"],
                "currency": resource["currency"],
                "refundable_amount_minor": resource["refundable_amount_minor"],
                "version": resource["version"],
            }
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="resource identifier is invalid") from exc

    @app.post("/v1/resources/{resource_id}/refunds")
    def execute_refund(
        resource_id: str,
        body: dict[str, Any],
        authorization: str | None = Header(default=None, alias="Authorization"),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        principal = authenticate(authorization)
        if type(body) is not dict or set(body) != _ACTION_BODY_FIELDS:
            raise HTTPException(
                status_code=422,
                detail="request body must contain exactly the supported action fields; principal and idempotency key are server supplied",
            )
        if type(idempotency_key) is not str:
            raise HTTPException(status_code=422, detail="Idempotency-Key header is required")
        request = dict(body)
        request["principal_id"] = principal
        request["resource_id"] = resource_id
        request["idempotency_key"] = idempotency_key
        try:
            result = backend.execute_refund(
                request,
                authenticated_principal_id=principal,
            )
            return JSONResponse(
                content=result,
                status_code=200 if result.get("idempotent_replay") is True else 201,
            )
        except (ActionAuthorizationDenied, IdempotencyConflict, ValueError) as exc:
            translate_action_error(exc)
        except Exception:
            raise HTTPException(status_code=500, detail="action service internal error")

    @app.get("/v1/actions/{transaction_id}/receipt")
    def get_action_receipt(
        transaction_id: str,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ):
        principal = authenticate(authorization)
        try:
            package = backend.get_action_receipt(
                transaction_id,
                authenticated_principal_id=principal,
            )
            if package is None:
                raise HTTPException(status_code=404, detail="action receipt not found")
            return package
        except HTTPException:
            raise
        except ActionAuthorizationDenied as exc:
            raise HTTPException(status_code=404, detail="action receipt not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="action receipt identifier is invalid") from exc
        except Exception:
            raise HTTPException(status_code=500, detail="action service internal error")

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the authenticated GHOSTCAP resource-owning action service."
    )
    parser.add_argument("--database", type=Path, default=Path(os.getenv(
        "GHOSTCAP_ACTION_DATABASE", "var/ghostcap-action.sqlite3"
    )))
    parser.add_argument(
        "--postgres-dsn",
        default=os.getenv("GHOSTCAP_ACTION_POSTGRES_DSN"),
        help="optional shared PostgreSQL DSN; use the postgres-action-ledger extra",
    )
    parser.add_argument(
        "--postgres-schema",
        default=os.getenv("GHOSTCAP_ACTION_POSTGRES_SCHEMA", "ghostcap"),
    )
    parser.add_argument("--policy-file", type=Path, default=os.getenv("GHOSTCAP_ACTION_POLICY_FILE"))
    parser.add_argument(
        "--principal-tokens-file",
        type=Path,
        default=os.getenv("GHOSTCAP_ACTION_PRINCIPAL_TOKENS_FILE"),
    )
    parser.add_argument(
        "--private-key-file",
        type=Path,
        default=os.getenv("GHOSTCAP_ACTION_SIGNING_KEY_FILE"),
    )
    parser.add_argument("--issuer-id", default=os.getenv("GHOSTCAP_ACTION_SIGNING_ISSUER_ID"))
    parser.add_argument("--key-id", default=os.getenv("GHOSTCAP_ACTION_SIGNING_KEY_ID"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--allow-remote-bind", action="store_true")
    args = parser.parse_args(argv)

    required = {
        "policy_file": args.policy_file,
        "principal_tokens_file": args.principal_tokens_file,
        "private_key_file": args.private_key_file,
        "issuer_id": args.issuer_id,
        "key_id": args.key_id,
    }
    missing = [name for name, value in required.items() if value is None]
    if missing:
        parser.error("missing action-service configuration: " + ", ".join(missing))
    if args.port < 1 or args.port > 65535:
        parser.error("port must be between 1 and 65535")
    if args.host not in {"127.0.0.1", "::1", "localhost"} and not args.allow_remote_bind:
        parser.error("remote bind requires --allow-remote-bind and a TLS/mTLS reverse proxy")

    try:
        policy_raw = _read_strict_json_file(args.policy_file, "policy")
        if type(policy_raw) is not dict or set(policy_raw) != _POLICY_FIELDS:
            raise ValueError("policy file must contain exactly the supported policy fields")
        policy = BackendRefundPolicy(**policy_raw)

        tokens_raw = _read_strict_json_file(args.principal_tokens_file, "principal tokens")
        tokens = _validated_principal_tokens(tokens_raw)

        private_key = _read_private_file(args.private_key_file, "backend signing key")
        if args.postgres_dsn:
            backend = PostgresRefundBackend(
                args.postgres_dsn,
                policy=policy,
                issuer_id=args.issuer_id,
                key_id=args.key_id,
                private_key_pem=private_key,
                schema=args.postgres_schema,
            )
        else:
            backend = SandboxRefundBackend(
                args.database,
                policy=policy,
                issuer_id=args.issuer_id,
                key_id=args.key_id,
                private_key_pem=private_key,
            )
        app = create_app(backend, principal_tokens=tokens)
        from uvicorn import run
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        print(f"ghostcap-action-service: {exc}", file=sys.stderr)
        return 2

    run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
