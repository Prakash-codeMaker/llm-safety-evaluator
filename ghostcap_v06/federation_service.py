"""Authenticated cross-organization API for GHOSTCAP verifier receipts.

This alpha service exposes receipt metadata and cryptographic inclusion proofs.
It never publishes raw agent traces or evidence bundles.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from .capture_service import (
    _RequestBodyLimitMiddleware,
    _strict_json_object_pairs,
    _reject_nonstandard_json_constant,
)
from .transparency_log import (
    _connect_log,
    append_receipt,
    create_inclusion_proof,
    create_signed_checkpoint,
)
from .verification_bundle import (
    _canonical_json_bytes,
    _load_private_key,
    _load_public_key,
    verify_verification_receipt,
)

_ORG_ID = re.compile(r"[a-z0-9][a-z0-9._-]{1,63}")
_IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9._:-]{16,128}")
_RECEIPT_SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_RECEIPT_BYTES = 256 * 1024
MAX_CONFIG_BYTES = 1024 * 1024
MAX_PAGE_SIZE = 100


class FederationConfigurationError(ValueError):
    """The federation service has an unsafe or inconsistent configuration."""


def _load_private_file(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise FederationConfigurationError("private-key path must be a regular non-symlink file")
    if path.stat().st_size > 64 * 1024:
        raise FederationConfigurationError("private-key file exceeds 64 KiB")
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise FederationConfigurationError("private-key file permissions must be 0600 or stricter")
    raw = path.read_bytes()
    _load_private_key(raw)
    return raw


def _normalize_organizations(
    organizations: Mapping[str, Mapping[str, Any]],
    trusted_verifier_public_keys: Mapping[str, str | bytes],
) -> dict[str, dict[str, Any]]:
    if not isinstance(organizations, Mapping) or not organizations:
        raise FederationConfigurationError("at least one organization must be configured")
    if not isinstance(trusted_verifier_public_keys, Mapping) or not trusted_verifier_public_keys:
        raise FederationConfigurationError("at least one trusted verifier public key is required")

    trusted_keys: dict[str, bytes] = {}
    for key_id, pem in trusted_verifier_public_keys.items():
        if type(key_id) is not str or re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key_id) is None:
            raise FederationConfigurationError("trusted verifier key IDs must contain 1-128 letters, digits, dot, underscore, colon or hyphen")
        if isinstance(pem, str):
            pem = pem.encode("utf-8")
        if type(pem) is not bytes or not pem or len(pem) > 64 * 1024:
            raise FederationConfigurationError(f"trusted verifier public key {key_id!r} must be PEM bytes up to 64 KiB")
        try:
            _load_public_key(pem)
        except (ValueError, RuntimeError) as exc:
            raise FederationConfigurationError(f"trusted verifier public key {key_id!r} is invalid") from exc
        trusted_keys[key_id] = pem

    normalized: dict[str, dict[str, Any]] = {}
    seen_tokens: list[str] = []
    assigned_key_ids: set[str] = set()
    for organization_id, config in organizations.items():
        if type(organization_id) is not str or _ORG_ID.fullmatch(organization_id) is None:
            raise FederationConfigurationError("organization IDs must be 2-64 lowercase letters, digits, dot, underscore or hyphen")
        if not isinstance(config, Mapping):
            raise FederationConfigurationError(f"organization {organization_id!r} configuration must be an object")
        token = config.get("token")
        if type(token) is not str or re.fullmatch(r"[A-Za-z0-9._~-]{32,4096}", token) is None:
            raise FederationConfigurationError(f"organization {organization_id!r} token must be 32-4096 ASCII bearer-token characters")
        if any(hmac.compare_digest(token, previous) for previous in seen_tokens):
            raise FederationConfigurationError("organization bearer tokens must be unique")
        seen_tokens.append(token)
        can_submit = config.get("can_submit", True)
        read_all = config.get("read_all", False)
        if type(can_submit) is not bool or type(read_all) is not bool:
            raise FederationConfigurationError("can_submit and read_all must be booleans")
        key_ids = config.get("verifier_key_ids", [])
        if type(key_ids) is not list or (can_submit and not key_ids) or any(type(item) is not str for item in key_ids):
            raise FederationConfigurationError(f"organization {organization_id!r} must have verifier_key_ids when submissions are enabled")
        if len(set(key_ids)) != len(key_ids):
            raise FederationConfigurationError(f"organization {organization_id!r} has duplicate verifier key IDs")
        unknown = set(key_ids) - set(trusted_keys)
        if unknown:
            raise FederationConfigurationError(
                f"organization {organization_id!r} references untrusted verifier key IDs: {', '.join(sorted(unknown))}"
            )
        if assigned_key_ids.intersection(key_ids):
            raise FederationConfigurationError("each verifier key ID must be assigned to only one organization")
        assigned_key_ids.update(key_ids)
        if type(can_submit) is not bool or type(read_all) is not bool:
            raise FederationConfigurationError("can_submit and read_all must be booleans")
        normalized[organization_id] = {
            "token": token,
            "verifier_key_ids": tuple(key_ids),
            "can_submit": can_submit,
            "read_all": read_all,
        }
    return {"organizations": normalized, "trusted_keys": trusted_keys}


def create_federation_app(
    database: str | Path,
    *,
    organizations: Mapping[str, Mapping[str, Any]],
    trusted_verifier_public_keys: Mapping[str, str | bytes],
    log_key_id: str,
    log_private_key_pem: str | bytes,
    requests_per_window: int = 120,
    rate_limit_window_seconds: int = 60,
    max_body_bytes: int = 512 * 1024,
):
    """Create an authenticated federation API over the append-only receipt log.

    Each organization is configured with a unique bearer token, the verifier
    key IDs it may submit, a submit permission and optional cross-organization
    read permission. Tokens and key assignments are supplied out of band.
    """
    try:
        from fastapi import FastAPI, Header, HTTPException, Query
        from fastapi.responses import JSONResponse
    except ImportError as exc:
        raise RuntimeError("GHOSTCAP federation API requires the optional 'capture-service' extra") from exc

    database_path = Path(database)
    if type(log_key_id) is not str or re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", log_key_id) is None:
        raise FederationConfigurationError("log_key_id must contain 1-128 letters, digits, dot, underscore, colon or hyphen")
    _load_private_key(log_private_key_pem)
    if type(requests_per_window) is not int or requests_per_window < 1:
        raise FederationConfigurationError("requests_per_window must be a positive integer")
    if type(rate_limit_window_seconds) is not int or rate_limit_window_seconds < 1:
        raise FederationConfigurationError("rate_limit_window_seconds must be a positive integer")
    if type(max_body_bytes) is not int or max_body_bytes < 1024 or max_body_bytes > 5 * 1024 * 1024:
        raise FederationConfigurationError("max_body_bytes must be between 1 KiB and 5 MiB")

    validated = _normalize_organizations(organizations, trusted_verifier_public_keys)
    orgs = validated["organizations"]
    trusted_keys = validated["trusted_keys"]

    # Initialize the same database/schema used by the local log CLI. The
    # federation idempotency row and Merkle leaf are committed atomically.
    with _connect_log(database_path):
        pass

    app = FastAPI(title="GHOSTCAP federation receipt API", version="0.1.0")
    app.add_middleware(_RequestBodyLimitMiddleware, max_body_bytes=max_body_bytes)

    def authenticate(authorization: str | None) -> tuple[str, dict[str, Any]]:
        if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="unauthorized")
        presented = authorization[7:]
        if len(presented) < 32 or len(presented) > 4096 or not presented.isascii():
            raise HTTPException(status_code=401, detail="unauthorized")
        principal = None
        for organization_id, config in orgs.items():
            if hmac.compare_digest(presented, config["token"]):
                principal = (organization_id, config)
        if principal is None:
            raise HTTPException(status_code=401, detail="unauthorized")
        return principal

    def apply_rate_limit(organization_id: str) -> None:
        window_number = int(time.time()) // rate_limit_window_seconds
        with _connect_log(database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                previous = connection.execute(
                    "SELECT window_number, request_count FROM federation_rate_windows WHERE organization_id = ?",
                    (organization_id,),
                ).fetchone()
                if previous is None or previous[0] != window_number:
                    connection.execute(
                        "INSERT INTO federation_rate_windows(organization_id, window_number, request_count) "
                        "VALUES(?, ?, 1) ON CONFLICT(organization_id) DO UPDATE SET "
                        "window_number=excluded.window_number, request_count=1",
                        (organization_id, window_number),
                    )
                    count = 1
                else:
                    count = previous[1] + 1
                    if count > requests_per_window:
                        connection.rollback()
                        raise HTTPException(status_code=429, detail="organization request rate limit exceeded")
                    connection.execute(
                        "UPDATE federation_rate_windows SET request_count = ? WHERE organization_id = ?",
                        (count, organization_id),
                    )
                connection.commit()
            except HTTPException:
                raise
            except Exception:
                connection.rollback()
                raise

    def authorized(authorization: str | None) -> tuple[str, dict[str, Any]]:
        organization_id, config = authenticate(authorization)
        apply_rate_limit(organization_id)
        return organization_id, config

    def read_submission(organization_id: str, config: dict[str, Any], receipt_sha256: str):
        with _connect_log(database_path) as connection:
            row = connection.execute(
                "SELECT f.organization_id, f.receipt_sha256, f.leaf_index, f.submitted_at, "
                "l.receipt_json, l.leaf_hash "
                "FROM log_federation_submissions AS f "
                "JOIN log_leaves AS l ON l.leaf_index = f.leaf_index "
                "WHERE f.receipt_sha256 = ?",
                (receipt_sha256,),
            ).fetchone()
        if row is None or (row[0] != organization_id and not config["read_all"]):
            raise HTTPException(status_code=404, detail="receipt not found")
        try:
            receipt = json.loads(row[4])
            if type(receipt) is not dict:
                raise ValueError("receipt is not a JSON object")
            encoded = _canonical_json_bytes(receipt)
        except (TypeError, ValueError, json.JSONDecodeError):
            raise HTTPException(status_code=500, detail="stored receipt failed integrity validation") from None
        if hashlib.sha256(encoded).hexdigest() != row[1] or hashlib.sha256(b"\x00" + encoded).hexdigest() != row[5]:
            raise HTTPException(status_code=500, detail="stored receipt failed integrity validation")
        return {
            "organization_id": row[0],
            "receipt_sha256": row[1],
            "leaf_index": row[2],
            "submitted_at": row[3],
            "receipt": receipt,
        }

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "ghostcap-federation"}

    @app.post("/v1/receipts")
    def submit_receipt(
        body: dict[str, Any],
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        organization_id, config = authorized(authorization)
        if not config["can_submit"]:
            raise HTTPException(status_code=403, detail="organization is not permitted to submit receipts")
        if type(idempotency_key) is not str or _IDEMPOTENCY_KEY.fullmatch(idempotency_key) is None:
            raise HTTPException(status_code=400, detail="a valid Idempotency-Key header is required")
        if type(body) is not dict or set(body) != {"receipt"} or type(body.get("receipt")) is not dict:
            raise HTTPException(status_code=422, detail="request must contain exactly one receipt object")
        receipt = body["receipt"]
        try:
            encoded = _canonical_json_bytes(receipt)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        if len(encoded) > MAX_RECEIPT_BYTES:
            raise HTTPException(status_code=413, detail="receipt exceeds the federation size limit")
        verifier_key_id = receipt.get("verifier_key_id")
        if type(verifier_key_id) is not str or verifier_key_id not in config["verifier_key_ids"]:
            raise HTTPException(status_code=403, detail="receipt verifier key is not assigned to this organization")
        run_id = receipt.get("run_id")
        if type(run_id) is not str or not run_id:
            raise HTTPException(status_code=422, detail="receipt run_id is missing or malformed")
        allowed_keys = {key_id: trusted_keys[key_id] for key_id in config["verifier_key_ids"]}
        result = verify_verification_receipt(
            receipt,
            trusted_verifier_public_keys=allowed_keys,
            expected_run_id=run_id,
        )
        if not result.get("verified"):
            raise HTTPException(status_code=422, detail="receipt signature or structure is invalid")
        try:
            appended = append_receipt(
                database_path,
                receipt,
                trusted_verifier_public_keys=allowed_keys,
                expected_run_id=run_id,
                organization_id=organization_id,
                idempotency_key=idempotency_key,
            )
        except ValueError as exc:
            message = str(exc)
            if "already present" in message or "idempotency key" in message:
                raise HTTPException(status_code=409, detail=message) from None
            raise HTTPException(status_code=422, detail=message) from None
        status_code = 200 if appended.get("idempotent_replay") else 201
        return JSONResponse(status_code=status_code, content=appended)

    @app.get("/v1/receipts")
    def list_receipts(
        authorization: str | None = Header(default=None),
        cursor: int = Query(default=-1, ge=-1, le=9223372036854775807),
        limit: int = Query(default=50, ge=1, le=MAX_PAGE_SIZE),
    ):
        organization_id, config = authorized(authorization)
        with _connect_log(database_path) as connection:
            if config["read_all"]:
                rows = connection.execute(
                    "SELECT f.organization_id, f.receipt_sha256, f.leaf_index, f.submitted_at, l.receipt_json, l.leaf_hash "
                    "FROM log_federation_submissions AS f JOIN log_leaves AS l ON l.leaf_index=f.leaf_index "
                    "WHERE f.leaf_index > ? ORDER BY f.leaf_index LIMIT ?",
                    (cursor, limit + 1),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT f.organization_id, f.receipt_sha256, f.leaf_index, f.submitted_at, l.receipt_json, l.leaf_hash "
                    "FROM log_federation_submissions AS f JOIN log_leaves AS l ON l.leaf_index=f.leaf_index "
                    "WHERE f.organization_id = ? AND f.leaf_index > ? ORDER BY f.leaf_index LIMIT ?",
                    (organization_id, cursor, limit + 1),
                ).fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        records = []
        for row in rows:
            try:
                receipt = json.loads(row[4])
                if type(receipt) is not dict:
                    raise ValueError("receipt is not a JSON object")
                encoded = _canonical_json_bytes(receipt)
            except (TypeError, ValueError, json.JSONDecodeError):
                raise HTTPException(status_code=500, detail="stored receipt failed integrity validation") from None
            if hashlib.sha256(encoded).hexdigest() != row[1] or hashlib.sha256(b"\x00" + encoded).hexdigest() != row[5]:
                raise HTTPException(status_code=500, detail="stored receipt failed integrity validation")
            receipt_verification = verify_verification_receipt(
                receipt,
                trusted_verifier_public_keys=trusted_keys,
                expected_run_id=receipt.get("run_id"),
            )
            if not receipt_verification.get("verified"):
                raise HTTPException(status_code=500, detail="stored receipt failed signature validation")
            records.append({
                "organization_id": row[0],
                "receipt_sha256": row[1],
                "leaf_index": row[2],
                "submitted_at": row[3],
                "run_id": receipt.get("run_id"),
                "task_id": receipt.get("task_id"),
                "verifier_key_id": receipt.get("verifier_key_id"),
                "receipt_schema": receipt.get("schema"),
                "strict_success": receipt.get("strict_success"),
                "action_receipt_assurance": receipt_verification.get("action_receipt_assurance"),
                "assured_success": receipt_verification.get("assured_success"),
                "assurance_scope": receipt_verification.get("assurance_scope"),
            })
        return {
            "records": records,
            "next_cursor": records[-1]["leaf_index"] if has_more and records else None,
        }

    @app.get("/v1/receipts/{receipt_sha256}")
    def get_receipt(
        receipt_sha256: str,
        authorization: str | None = Header(default=None),
    ):
        organization_id, config = authorized(authorization)
        if _RECEIPT_SHA256.fullmatch(receipt_sha256) is None:
            raise HTTPException(status_code=404, detail="receipt not found")
        record = read_submission(organization_id, config, receipt_sha256)
        checkpoint = create_signed_checkpoint(
            database_path,
            log_key_id=log_key_id,
            log_private_key_pem=log_private_key_pem,
        )
        proof = create_inclusion_proof(
            database_path, record["leaf_index"], tree_size=checkpoint["tree_size"],
        )
        if proof["root_hash"] != checkpoint["root_hash"] or proof["tree_size"] != checkpoint["tree_size"]:
            raise HTTPException(status_code=503, detail="could not produce a proof against the current checkpoint")
        return {
            "record": {key: value for key, value in record.items() if key != "receipt"},
            "receipt": record["receipt"],
            "checkpoint": checkpoint,
            "inclusion_proof": proof,
        }

    @app.get("/v1/checkpoint")
    def get_checkpoint(authorization: str | None = Header(default=None)):
        authorized(authorization)
        return create_signed_checkpoint(
            database_path,
            log_key_id=log_key_id,
            log_private_key_pem=log_private_key_pem,
        )

    return app


def _load_config(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise FederationConfigurationError("config path must be a regular non-symlink file")
    if path.stat().st_size > MAX_CONFIG_BYTES:
        raise FederationConfigurationError("config file exceeds 1 MiB")
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise FederationConfigurationError("federation config file permissions must be 0600 or stricter")
    raw = path.read_bytes()
    try:
        config = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_strict_json_object_pairs,
            parse_constant=_reject_nonstandard_json_constant,
        )
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise FederationConfigurationError(f"invalid federation config JSON: {exc}") from exc
    if type(config) is not dict:
        raise FederationConfigurationError("federation config must be a JSON object")

    base = path.resolve().parent

    def relative_path(value: Any, name: str) -> Path:
        if type(value) is not str or not value:
            raise FederationConfigurationError(f"{name} must be a non-empty path string")
        candidate = Path(value)
        return candidate if candidate.is_absolute() else base / candidate

    database = relative_path(config.get("database"), "database")
    private_key_path = relative_path(config.get("log_private_key_file"), "log_private_key_file")
    trusted_paths = config.get("trusted_verifier_public_key_files")
    if type(trusted_paths) is not dict or not trusted_paths:
        raise FederationConfigurationError("trusted_verifier_public_key_files must be a non-empty object")
    trusted_keys: dict[str, bytes] = {}
    for key_id, value in trusted_paths.items():
        key_path = relative_path(value, f"trusted verifier public key {key_id}")
        if key_path.is_symlink() or not key_path.is_file() or key_path.stat().st_size > 64 * 1024:
            raise FederationConfigurationError(f"trusted verifier public key {key_id!r} must be a regular file up to 64 KiB")
        trusted_keys[key_id] = key_path.read_bytes()
    return {
        "database": database,
        "log_key_id": config.get("log_key_id"),
        "log_private_key_pem": _load_private_file(private_key_path),
        "organizations": config.get("organizations"),
        "trusted_verifier_public_keys": trusted_keys,
        "requests_per_window": config.get("requests_per_window", 120),
        "rate_limit_window_seconds": config.get("rate_limit_window_seconds", 60),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the GHOSTCAP cross-organization receipt federation API.")
    parser.add_argument("--config-file", required=True, type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--allow-remote-bind", action="store_true")
    args = parser.parse_args(argv)
    if args.host not in {"127.0.0.1", "::1", "localhost"} and not args.allow_remote_bind:
        parser.error("remote bind requires --allow-remote-bind and a TLS/mTLS reverse proxy")
    try:
        from uvicorn import run
        config = _load_config(args.config_file)
        app = create_federation_app(**config)
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        print(f"ghostcap-federation: {exc}", file=sys.stderr)
        return 2
    run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
