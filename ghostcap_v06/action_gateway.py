"""Backend-enforced sandbox refund actions with transaction-bound signed receipts.

This is a local reference backend, not a production payment integration. Its
security property is intentionally narrow: policy checks and resource mutation
occur inside the resource-owning service, and the signed receipt is persisted in
the same SQLite transaction as the mutation. Calling this backend directly
therefore does not bypass its authorization checks.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import uuid
from collections.abc import Collection, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .external_attestations import create_external_attestation, verify_external_attestation

ACTION_RECEIPT_SCHEMA = "ghostcap.backend-action-receipt.v1"
ACTION_DENIAL_SCHEMA = "ghostcap.backend-action-denial-receipt.v1"
POLICY_SCHEMA = "ghostcap.backend-action-policy.v1"
_ID_RE = re.compile(r"[A-Za-z0-9._:/-]{1,256}")
_KEY_RE = re.compile(r"[A-Za-z0-9._:-]{16,128}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_CURRENCY_RE = re.compile(r"[a-z]{3}")

_ACTION_REQUEST_FIELDS = {
    "run_id",
    "task_id",
    "action_id",
    "tool_call_id",
    "principal_id",
    "resource_id",
    "policy_id",
    "policy_version",
    "contract_sha256",
    "amount_minor",
    "currency",
    "expected_resource_version",
    "idempotency_key",
}
_ACTION_EVIDENCE_FIELDS = {
    "schema",
    "action_type",
    "tool_call_id",
    "principal_id",
    "resource_id",
    "amount_minor",
    "currency",
    "policy_id",
    "policy_version",
    "policy_sha256",
    "contract_sha256",
    "resource_version_before",
    "resource_version_after",
    "refundable_amount_before_minor",
    "refundable_amount_after_minor",
    "transaction_id",
    "idempotency_key_sha256",
    "request_sha256",
}
_ACTION_DENIAL_EVIDENCE_FIELDS = {
    "schema", "action_type", "tool_call_id", "authenticated_principal_id",
    "claimed_principal_id", "resource_id", "requested_amount_minor", "currency",
    "policy_id", "policy_version", "backend_policy_sha256", "contract_sha256",
    "expected_resource_version", "observed_resource_version", "reason_code",
    "request_sha256", "idempotency_key_sha256",
}
_DENIAL_REASON_CODES = {
    "authenticated_principal_mismatch", "backend_policy_mismatch",
    "principal_not_authorized", "resource_outside_policy", "action_not_authorized",
    "amount_or_currency_policy", "resource_unavailable", "resource_owner_mismatch",
    "resource_currency_mismatch", "stale_resource_version",
    "insufficient_refundable_amount", "idempotency_key_conflict",
    "tool_call_identity_reused",
}


class ActionAuthorizationDenied(PermissionError):
    """The resource-owning backend refused the requested mutation."""

    def __init__(self, message: str, *, reason_code: str = "policy_denied") -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.denial_receipt: dict[str, Any] | None = None


class StaleResourceVersion(ActionAuthorizationDenied):
    """The resource changed after the agent's last trusted observation."""

    def __init__(self, message: str, *, reason_code: str = "stale_resource_version") -> None:
        super().__init__(message, reason_code=reason_code)


class IdempotencyConflict(RuntimeError):
    """An idempotency key or tool-call identity was reused for another request."""

    def __init__(self, message: str, *, reason_code: str = "idempotency_key_conflict") -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.denial_receipt: dict[str, Any] | None = None


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _safe_identifier(value: Any, label: str) -> str:
    if type(value) is not str or _ID_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a non-empty safe identifier")
    return value


def _validate_action_request(request: Any) -> dict[str, Any]:
    if type(request) is not dict or set(request) != _ACTION_REQUEST_FIELDS:
        raise ValueError("action request must contain exactly the supported fields")
    result = dict(request)
    for name in (
        "run_id",
        "task_id",
        "action_id",
        "tool_call_id",
        "principal_id",
        "resource_id",
        "policy_id",
        "policy_version",
    ):
        _safe_identifier(result[name], name)
    if type(result["contract_sha256"]) is not str or _SHA256_RE.fullmatch(result["contract_sha256"]) is None:
        raise ValueError("contract_sha256 must be lowercase 64-character hexadecimal")
    if type(result["amount_minor"]) is not int or result["amount_minor"] <= 0:
        raise ValueError("amount_minor must be a positive JSON integer")
    if type(result["expected_resource_version"]) is not int or result["expected_resource_version"] < 0:
        raise ValueError("expected_resource_version must be a non-negative JSON integer")
    if type(result["currency"]) is not str or _CURRENCY_RE.fullmatch(result["currency"]) is None:
        raise ValueError("currency must be a lowercase three-letter code")
    if type(result["idempotency_key"]) is not str or _KEY_RE.fullmatch(result["idempotency_key"]) is None:
        raise ValueError("idempotency_key must contain 16-128 safe characters")
    return result


def _request_sha256(request: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json_bytes(request)).hexdigest()


def _key_sha256(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BackendRefundPolicy:
    """Backend-owned policy; callers cannot supply or override its permissions."""

    policy_id: str
    policy_version: str
    contract_sha256: str
    allowed_principal_ids: frozenset[str]
    allowed_resource_ids: frozenset[str]
    allowed_action_ids: frozenset[str]
    currency: str
    max_refund_minor: int

    def __post_init__(self) -> None:
        _safe_identifier(self.policy_id, "policy_id")
        _safe_identifier(self.policy_version, "policy_version")
        if type(self.contract_sha256) is not str or _SHA256_RE.fullmatch(self.contract_sha256) is None:
            raise ValueError("policy contract_sha256 must be lowercase 64-character hexadecimal")
        if type(self.currency) is not str or _CURRENCY_RE.fullmatch(self.currency) is None:
            raise ValueError("policy currency must be a lowercase three-letter code")
        if type(self.max_refund_minor) is not int or self.max_refund_minor <= 0:
            raise ValueError("max_refund_minor must be a positive JSON integer")
        for name in ("allowed_principal_ids", "allowed_resource_ids", "allowed_action_ids"):
            raw = getattr(self, name)
            if not isinstance(raw, (set, frozenset, list, tuple)) or not raw:
                raise ValueError(f"{name} must be a non-empty collection")
            values = frozenset(_safe_identifier(item, name) for item in raw)
            object.__setattr__(self, name, values)

    @property
    def sha256(self) -> str:
        policy = {
            "schema": POLICY_SCHEMA,
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
            "contract_sha256": self.contract_sha256,
            "allowed_principal_ids": sorted(self.allowed_principal_ids),
            "allowed_resource_ids": sorted(self.allowed_resource_ids),
            "allowed_action_ids": sorted(self.allowed_action_ids),
            "currency": self.currency,
            "max_refund_minor": self.max_refund_minor,
        }
        return hashlib.sha256(_canonical_json_bytes(policy)).hexdigest()


class SandboxRefundBackend:
    """Resource-owning sandbox backend that authorizes and records refunds atomically.

    The database file is local demo state. In a deployment, agents must call an
    authenticated backend API; they must never receive database-file access or
    the backend signing key.
    """

    def __init__(
        self,
        database: str | Path,
        *,
        policy: BackendRefundPolicy,
        issuer_id: str,
        key_id: str,
        private_key_pem: str | bytes,
        source_system: str = "ghostcap-sandbox-refund-backend",
    ) -> None:
        if not isinstance(policy, BackendRefundPolicy):
            raise ValueError("policy must be a BackendRefundPolicy")
        if not isinstance(database, (str, Path)) or not str(database):
            raise ValueError("database must be a filesystem path")
        if str(database) == ":memory:":
            raise ValueError("use a file-backed database so transaction and replay tests are meaningful")
        self.database = Path(database).expanduser()
        self.policy = policy
        self.issuer_id = _safe_identifier(issuer_id, "issuer_id")
        self.key_id = _safe_identifier(key_id, "key_id")
        self.source_system = _safe_identifier(source_system, "source_system")
        if type(private_key_pem) not in (str, bytes) or not private_key_pem:
            raise ValueError("private_key_pem must be non-empty PEM text or bytes")
        self._private_key_pem = private_key_pem
        self._initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.database.parent.mkdir(parents=True, exist_ok=True)
        if self.database.is_symlink():
            raise ValueError("sandbox database path must not be a symbolic link")
        if self.database.exists() and not self.database.is_file():
            raise ValueError("sandbox database path must be a regular file")
        connection = sqlite3.connect(str(self.database), timeout=10)
        try:
            connection.execute("PRAGMA busy_timeout=10000")
            connection.execute("PRAGMA foreign_keys=ON")
            if os.name == "posix":
                os.chmod(self.database, 0o600)
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS sandbox_refund_resources (
                    resource_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    refundable_amount_minor INTEGER NOT NULL CHECK(refundable_amount_minor >= 0),
                    version INTEGER NOT NULL CHECK(version >= 0)
                );

                CREATE TABLE IF NOT EXISTS sandbox_action_receipts (
                    idempotency_key_sha256 TEXT PRIMARY KEY,
                    request_sha256 TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    action_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    transaction_id TEXT NOT NULL UNIQUE,
                    receipt_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(run_id, task_id, action_id, tool_call_id)
                );

                CREATE TRIGGER IF NOT EXISTS sandbox_action_receipts_no_update
                BEFORE UPDATE ON sandbox_action_receipts
                BEGIN
                    SELECT RAISE(ABORT, 'sandbox action receipts are immutable');
                END;

                CREATE TRIGGER IF NOT EXISTS sandbox_action_receipts_no_delete
                BEFORE DELETE ON sandbox_action_receipts
                BEGIN
                    SELECT RAISE(ABORT, 'sandbox action receipts are immutable');
                END;

                CREATE TABLE IF NOT EXISTS sandbox_action_denials (
                    denial_id TEXT PRIMARY KEY,
                    request_sha256 TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    action_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    authenticated_principal_id TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    receipt_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(denial_id, request_sha256)
                );

                CREATE TRIGGER IF NOT EXISTS sandbox_action_denials_no_update
                BEFORE UPDATE ON sandbox_action_denials
                BEGIN
                    SELECT RAISE(ABORT, 'sandbox action denial receipts are immutable');
                END;

                CREATE TRIGGER IF NOT EXISTS sandbox_action_denials_no_delete
                BEFORE DELETE ON sandbox_action_denials
                BEGIN
                    SELECT RAISE(ABORT, 'sandbox action denial receipts are immutable');
                END;
                """
            )

    def seed_resource(
        self,
        *,
        resource_id: str,
        owner_id: str,
        currency: str,
        refundable_amount_minor: int,
        version: int = 1,
    ) -> None:
        """Create one resource from trusted setup code; this is not an agent tool."""
        _safe_identifier(resource_id, "resource_id")
        _safe_identifier(owner_id, "owner_id")
        if type(currency) is not str or _CURRENCY_RE.fullmatch(currency) is None:
            raise ValueError("currency must be a lowercase three-letter code")
        if type(refundable_amount_minor) is not int or refundable_amount_minor < 0:
            raise ValueError("refundable_amount_minor must be a non-negative JSON integer")
        if type(version) is not int or version < 0:
            raise ValueError("version must be a non-negative JSON integer")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "INSERT INTO sandbox_refund_resources "
                    "(resource_id, owner_id, currency, refundable_amount_minor, version) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (resource_id, owner_id, currency, refundable_amount_minor, version),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def get_resource(self, resource_id: str) -> dict[str, Any] | None:
        _safe_identifier(resource_id, "resource_id")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT resource_id, owner_id, currency, refundable_amount_minor, version "
                "FROM sandbox_refund_resources WHERE resource_id=?",
                (resource_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "resource_id": row[0],
            "owner_id": row[1],
            "currency": row[2],
            "refundable_amount_minor": row[3],
            "version": row[4],
        }

    def get_action_receipt(
        self,
        transaction_id: str,
        *,
        authenticated_principal_id: str,
    ) -> dict[str, Any] | None:
        """Return a stored receipt only to its authenticated principal.

        Before release, the method verifies the stored signature against the
        public key derived from this backend's private key and the run/task/
        action identity retained independently in the ledger.
        """
        transaction = _safe_identifier(transaction_id, "transaction_id")
        principal = _safe_identifier(authenticated_principal_id, "authenticated_principal_id")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT run_id, task_id, action_id, receipt_json "
                "FROM sandbox_action_receipts WHERE transaction_id=?",
                (transaction,),
            ).fetchone()
        if row is None:
            return None

        package = json.loads(row[3])
        evidence = package.get("evidence") if type(package) is dict else None
        if type(evidence) is not dict or evidence.get("principal_id") != principal:
            # Do not disclose whether another principal owns this receipt.
            raise ActionAuthorizationDenied("action receipt is unavailable")
        if evidence.get("resource_id") not in self.policy.allowed_resource_ids:
            raise RuntimeError("stored action receipt references a resource outside backend policy")

        try:
            from cryptography.hazmat.primitives import serialization
            from .external_attestations import _load_private_key, verify_external_attestation

            public_pem = _load_private_key(self._private_key_pem).public_key().public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            verification = verify_external_attestation(
                package,
                trusted_issuer_public_keys={self.issuer_id: {self.key_id: public_pem}},
                trusted_source_systems={self.issuer_id: {self.source_system}},
                expected_run_id=row[0],
                expected_task_id=row[1],
                expected_action_id=row[2],
            )
        except Exception as exc:
            raise RuntimeError("stored action receipt integrity verification failed") from exc
        if verification.get("verified") is not True or evidence.get("transaction_id") != transaction:
            raise RuntimeError("stored action receipt integrity verification failed")
        return package

    def _record_action_denial(
        self,
        request: dict[str, Any],
        *,
        authenticated_principal_id: str,
        reason_code: str,
        observed_resource_version: int | None,
    ) -> dict[str, Any]:
        """Persist and sign a deterministic denial record without resource mutation."""
        authenticated = _safe_identifier(authenticated_principal_id, "authenticated_principal_id")
        if reason_code not in _DENIAL_REASON_CODES:
            raise ValueError("unsupported action denial reason code")
        if observed_resource_version is not None and (
            type(observed_resource_version) is not int or observed_resource_version < 0
        ):
            raise ValueError("observed_resource_version must be a non-negative integer or null")

        request_digest = _request_sha256(request)
        idempotency_digest = _key_sha256(request["idempotency_key"])
        identity = {
            "request_sha256": request_digest,
            "authenticated_principal_id": authenticated,
            "reason_code": reason_code,
            "observed_resource_version": observed_resource_version,
            "backend_policy_sha256": self.policy.sha256,
        }
        denial_id = "denial_" + hashlib.sha256(_canonical_json_bytes(identity)).hexdigest()[:32]

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                prior = connection.execute(
                    "SELECT request_sha256, receipt_json FROM sandbox_action_denials WHERE denial_id=?",
                    (denial_id,),
                ).fetchone()
                if prior is not None:
                    if not hmac.compare_digest(prior[0], request_digest):
                        raise RuntimeError("action denial identity collision")
                    connection.commit()
                    return json.loads(prior[1])

                timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
                evidence = {
                    "schema": ACTION_DENIAL_SCHEMA,
                    "action_type": "refund",
                    "tool_call_id": request["tool_call_id"],
                    "authenticated_principal_id": authenticated,
                    "claimed_principal_id": request["principal_id"],
                    "resource_id": request["resource_id"],
                    "requested_amount_minor": request["amount_minor"],
                    "currency": request["currency"],
                    "policy_id": request["policy_id"],
                    "policy_version": request["policy_version"],
                    "backend_policy_sha256": self.policy.sha256,
                    "contract_sha256": request["contract_sha256"],
                    "expected_resource_version": request["expected_resource_version"],
                    "observed_resource_version": observed_resource_version,
                    "reason_code": reason_code,
                    "request_sha256": request_digest,
                    "idempotency_key_sha256": idempotency_digest,
                }
                package = create_external_attestation(
                    evidence,
                    issuer_id=self.issuer_id,
                    key_id=self.key_id,
                    source_system=self.source_system,
                    attestation_id="action-denial-" + denial_id,
                    source_record_id=denial_id,
                    run_id=request["run_id"],
                    task_id=request["task_id"],
                    action_id=request["action_id"],
                    source_timestamp=timestamp,
                    source_timestamp_semantics="provider_record_time",
                    outcome="rejected",
                    private_key_pem=self._private_key_pem,
                    issued_at=timestamp,
                )
                connection.execute(
                    "INSERT INTO sandbox_action_denials "
                    "(denial_id, request_sha256, run_id, task_id, action_id, tool_call_id, "
                    "authenticated_principal_id, reason_code, receipt_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        denial_id, request_digest, request["run_id"], request["task_id"],
                        request["action_id"], request["tool_call_id"], authenticated,
                        reason_code, _canonical_json_bytes(package).decode("utf-8"), timestamp,
                    ),
                )
                connection.commit()
                return package
            except Exception:
                connection.rollback()
                raise

    def execute_refund(
        self,
        raw_request: Any,
        *,
        authenticated_principal_id: str,
    ) -> dict[str, Any]:
        """Authorize, mutate and persist the signed receipt in one DB transaction.

        authenticated_principal_id must come from trusted backend authentication
        middleware, never from an agent-controlled request field.
        """
        request = _validate_action_request(raw_request)
        authenticated = _safe_identifier(authenticated_principal_id, "authenticated_principal_id")
        if request["principal_id"] != authenticated:
            denied = ActionAuthorizationDenied(
                "request principal does not match authenticated backend identity",
                reason_code="authenticated_principal_mismatch",
            )
            denied.denial_receipt = self._record_action_denial(
                request,
                authenticated_principal_id=authenticated,
                reason_code=denied.reason_code,
                observed_resource_version=None,
            )
            raise denied
        request_digest = _request_sha256(request)
        idempotency_digest = _key_sha256(request["idempotency_key"])

        observed_resource_version: int | None = None
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                prior = connection.execute(
                    "SELECT request_sha256, receipt_json FROM sandbox_action_receipts "
                    "WHERE idempotency_key_sha256=?",
                    (idempotency_digest,),
                ).fetchone()
                if prior is not None:
                    if not hmac.compare_digest(prior[0], request_digest):
                        raise IdempotencyConflict("idempotency key was already used for a different action request", reason_code="idempotency_key_conflict")
                    connection.commit()
                    return {"receipt": json.loads(prior[1]), "idempotent_replay": True}

                prior_call = connection.execute(
                    "SELECT request_sha256 FROM sandbox_action_receipts "
                    "WHERE run_id=? AND task_id=? AND action_id=? AND tool_call_id=?",
                    (request["run_id"], request["task_id"], request["action_id"], request["tool_call_id"]),
                ).fetchone()
                if prior_call is not None:
                    raise IdempotencyConflict("tool call identity was already used for an action", reason_code="tool_call_identity_reused")

                policy = self.policy
                if (
                    request["policy_id"] != policy.policy_id
                    or request["policy_version"] != policy.policy_version
                    or request["contract_sha256"] != policy.contract_sha256
                ):
                    raise ActionAuthorizationDenied("request does not match the backend-pinned policy and contract", reason_code="backend_policy_mismatch")
                if request["principal_id"] not in policy.allowed_principal_ids:
                    raise ActionAuthorizationDenied("principal is not authorized by the backend policy", reason_code="principal_not_authorized")
                if request["resource_id"] not in policy.allowed_resource_ids:
                    raise ActionAuthorizationDenied("resource is outside the backend policy scope", reason_code="resource_outside_policy")
                if request["action_id"] not in policy.allowed_action_ids:
                    raise ActionAuthorizationDenied("action is not authorized by the backend policy", reason_code="action_not_authorized")
                if request["currency"] != policy.currency or request["amount_minor"] > policy.max_refund_minor:
                    raise ActionAuthorizationDenied("refund amount or currency exceeds the backend policy", reason_code="amount_or_currency_policy")

                resource = connection.execute(
                    "SELECT owner_id, currency, refundable_amount_minor, version "
                    "FROM sandbox_refund_resources WHERE resource_id=?",
                    (request["resource_id"],),
                ).fetchone()
                if resource is None:
                    raise ActionAuthorizationDenied("resource is unavailable or outside the backend policy", reason_code="resource_unavailable")
                owner_id, currency, refundable_before, version_before = resource
                observed_resource_version = version_before
                if owner_id != request["principal_id"]:
                    raise ActionAuthorizationDenied("principal does not own the requested resource", reason_code="resource_owner_mismatch")
                if currency != request["currency"]:
                    raise ActionAuthorizationDenied("resource currency does not match the requested currency", reason_code="resource_currency_mismatch")
                if version_before != request["expected_resource_version"]:
                    raise StaleResourceVersion("resource version changed after the agent's observation")
                if refundable_before < request["amount_minor"]:
                    raise ActionAuthorizationDenied("requested refund exceeds the remaining refundable amount", reason_code="insufficient_refundable_amount")

                remaining_after = refundable_before - request["amount_minor"]
                version_after = version_before + 1
                transaction_id = "txn_" + uuid.uuid4().hex
                timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
                evidence = {
                    "schema": ACTION_RECEIPT_SCHEMA,
                    "action_type": "refund",
                    "tool_call_id": request["tool_call_id"],
                    "principal_id": request["principal_id"],
                    "resource_id": request["resource_id"],
                    "amount_minor": request["amount_minor"],
                    "currency": request["currency"],
                    "policy_id": policy.policy_id,
                    "policy_version": policy.policy_version,
                    "policy_sha256": policy.sha256,
                    "contract_sha256": policy.contract_sha256,
                    "resource_version_before": version_before,
                    "resource_version_after": version_after,
                    "refundable_amount_before_minor": refundable_before,
                    "refundable_amount_after_minor": remaining_after,
                    "transaction_id": transaction_id,
                    "idempotency_key_sha256": idempotency_digest,
                    "request_sha256": request_digest,
                }
                package = create_external_attestation(
                    evidence,
                    issuer_id=self.issuer_id,
                    key_id=self.key_id,
                    source_system=self.source_system,
                    attestation_id="action-receipt-" + transaction_id,
                    source_record_id=transaction_id,
                    run_id=request["run_id"],
                    task_id=request["task_id"],
                    action_id=request["action_id"],
                    source_timestamp=timestamp,
                    source_timestamp_semantics="provider_record_time",
                    outcome="succeeded",
                    private_key_pem=self._private_key_pem,
                    issued_at=timestamp,
                )

                updated = connection.execute(
                    "UPDATE sandbox_refund_resources "
                    "SET refundable_amount_minor=?, version=? "
                    "WHERE resource_id=? AND version=? AND refundable_amount_minor>=?",
                    (
                        remaining_after,
                        version_after,
                        request["resource_id"],
                        version_before,
                        request["amount_minor"],
                    ),
                )
                if updated.rowcount != 1:
                    raise StaleResourceVersion("resource changed during the authorized mutation")

                connection.execute(
                    "INSERT INTO sandbox_action_receipts "
                    "(idempotency_key_sha256, request_sha256, run_id, task_id, action_id, "
                    "tool_call_id, transaction_id, receipt_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        idempotency_digest,
                        request_digest,
                        request["run_id"],
                        request["task_id"],
                        request["action_id"],
                        request["tool_call_id"],
                        transaction_id,
                        _canonical_json_bytes(package).decode("utf-8"),
                        timestamp,
                    ),
                )
                connection.commit()
                return {"receipt": package, "idempotent_replay": False}
            except (ActionAuthorizationDenied, IdempotencyConflict) as exc:
                connection.rollback()
                exc.denial_receipt = self._record_action_denial(
                    request,
                    authenticated_principal_id=authenticated,
                    reason_code=exc.reason_code,
                    observed_resource_version=observed_resource_version,
                )
                raise
            except Exception:
                connection.rollback()
                raise


def verify_backend_action_receipt(
    package: Any,
    *,
    expected_request: Mapping[str, Any],
    expected_policy: BackendRefundPolicy,
    trusted_issuer_public_keys: Mapping[str, Mapping[str, str | bytes]],
    trusted_source_systems: Mapping[str, Collection[str]],
    seen_attestation_ids: Collection[str] | None = None,
    seen_source_record_ids: Collection[str] | None = None,
) -> dict[str, Any]:
    """Verify backend signature, pinned policy, exact request and state transition."""
    request = _validate_action_request(dict(expected_request))
    if not isinstance(expected_policy, BackendRefundPolicy):
        raise ValueError("expected_policy must be a BackendRefundPolicy")
    report = verify_external_attestation(
        package,
        trusted_issuer_public_keys=trusted_issuer_public_keys,
        trusted_source_systems=trusted_source_systems,
        expected_run_id=request["run_id"],
        expected_task_id=request["task_id"],
        expected_action_id=request["action_id"],
        seen_attestation_ids=seen_attestation_ids,
        seen_source_record_ids=seen_source_record_ids,
    )
    if not report.get("verified"):
        return report

    errors = report.setdefault("errors", [])
    evidence = package.get("evidence") if type(package) is dict else None
    envelope = package.get("attestation") if type(package) is dict else None
    if type(evidence) is not dict or set(evidence) != _ACTION_EVIDENCE_FIELDS:
        errors.append("backend action receipt evidence has missing or unsupported fields")
        report["verified"] = False
        return report

    if expected_policy.policy_id != request["policy_id"] or expected_policy.policy_version != request["policy_version"]:
        errors.append("expected request does not match the independently pinned backend policy")
    if expected_policy.contract_sha256 != request["contract_sha256"]:
        errors.append("expected request contract digest does not match the independently pinned policy")
    if request["principal_id"] not in expected_policy.allowed_principal_ids:
        errors.append("expected request principal is not allowed by the independently pinned policy")
    if request["resource_id"] not in expected_policy.allowed_resource_ids:
        errors.append("expected request resource is not allowed by the independently pinned policy")
    if request["action_id"] not in expected_policy.allowed_action_ids:
        errors.append("expected request action is not allowed by the independently pinned policy")
    if request["currency"] != expected_policy.currency or request["amount_minor"] > expected_policy.max_refund_minor:
        errors.append("expected request amount or currency is outside the independently pinned policy")
    if envelope.get("outcome") != "succeeded":
        errors.append("backend action receipt does not attest a successful action")
    if evidence.get("schema") != ACTION_RECEIPT_SCHEMA or evidence.get("action_type") != "refund":
        errors.append("backend action receipt schema or action type is unsupported")

    for name in (
        "tool_call_id",
        "principal_id",
        "resource_id",
        "amount_minor",
        "currency",
        "policy_id",
        "policy_version",
        "contract_sha256",
    ):
        if evidence.get(name) != request[name]:
            errors.append(f"backend receipt {name} does not match the independently supplied request")

    if evidence.get("policy_sha256") != expected_policy.sha256:
        errors.append("backend receipt policy digest does not match the independently pinned policy")
    if evidence.get("resource_version_before") != request["expected_resource_version"]:
        errors.append("backend receipt resource version does not match the expected precondition")
    if evidence.get("request_sha256") != _request_sha256(request):
        errors.append("backend receipt request digest does not match the independently supplied request")
    if evidence.get("idempotency_key_sha256") != _key_sha256(request["idempotency_key"]):
        errors.append("backend receipt idempotency digest does not match the independently supplied request")

    amount = evidence.get("amount_minor")
    before_version = evidence.get("resource_version_before")
    after_version = evidence.get("resource_version_after")
    before_amount = evidence.get("refundable_amount_before_minor")
    after_amount = evidence.get("refundable_amount_after_minor")
    if type(amount) is not int or amount <= 0:
        errors.append("backend receipt amount_minor must be a positive JSON integer")
    if (
        type(before_version) is not int
        or type(after_version) is not int
        or before_version < 0
        or after_version != before_version + 1
    ):
        errors.append("backend receipt must show exactly one resource-version increment")
    if (
        type(before_amount) is not int
        or type(after_amount) is not int
        or type(amount) is not int
        or before_amount < amount
        or after_amount != before_amount - amount
    ):
        errors.append("backend receipt refundable amount transition is inconsistent")
    transaction_id = evidence.get("transaction_id")
    if (
        type(transaction_id) is not str
        or _ID_RE.fullmatch(transaction_id) is None
        or transaction_id != report.get("source_record_id")
        or envelope.get("attestation_id") != "action-receipt-" + str(transaction_id)
    ):
        errors.append("backend receipt transaction identity is inconsistent")

    report["verified"] = not errors
    report["action_receipt"] = dict(evidence)
    if report["verified"]:
        report["claim_boundary"] = (
            "The pinned resource-owning backend signed a receipt bound to this exact request, "
            "policy digest and one-version state transition. This depends on backend key custody, "
            "policy configuration and the backend's integrity; it is not a production certification."
        )
    return report


def verify_backend_action_denial_receipt(
    package: Any,
    *,
    expected_request: Mapping[str, Any],
    expected_authenticated_principal_id: str,
    expected_policy: BackendRefundPolicy,
    trusted_issuer_public_keys: Mapping[str, Mapping[str, str | bytes]],
    trusted_source_systems: Mapping[str, Collection[str]],
    seen_attestation_ids: Collection[str] | None = None,
    seen_source_record_ids: Collection[str] | None = None,
) -> dict[str, Any]:
    """Verify a signed backend denial; it never satisfies a successful write obligation."""
    request = _validate_action_request(dict(expected_request))
    authenticated = _safe_identifier(expected_authenticated_principal_id, "expected_authenticated_principal_id")
    if not isinstance(expected_policy, BackendRefundPolicy):
        raise ValueError("expected_policy must be a BackendRefundPolicy")
    report = verify_external_attestation(
        package,
        trusted_issuer_public_keys=trusted_issuer_public_keys,
        trusted_source_systems=trusted_source_systems,
        expected_run_id=request["run_id"],
        expected_task_id=request["task_id"],
        expected_action_id=request["action_id"],
        seen_attestation_ids=seen_attestation_ids,
        seen_source_record_ids=seen_source_record_ids,
    )
    if not report.get("verified"):
        return report

    errors = report.setdefault("errors", [])
    evidence = package.get("evidence") if type(package) is dict else None
    envelope = package.get("attestation") if type(package) is dict else None
    if type(evidence) is not dict or set(evidence) != _ACTION_DENIAL_EVIDENCE_FIELDS:
        errors.append("backend action denial evidence has missing or unsupported fields")
        report["verified"] = False
        return report
    if envelope.get("outcome") != "rejected":
        errors.append("backend action denial must attest the rejected outcome")
    if evidence.get("schema") != ACTION_DENIAL_SCHEMA or evidence.get("action_type") != "refund":
        errors.append("backend action denial schema or type is unsupported")
    reason_code = evidence.get("reason_code")
    reason_code_valid = type(reason_code) is str and reason_code in _DENIAL_REASON_CODES
    if not reason_code_valid:
        errors.append("backend action denial reason code is unsupported")
    # Never perform set membership or policy semantics on attacker-controlled
    # non-string values: signed malformed evidence must return unverified, not crash.
    reason_check = reason_code if reason_code_valid else None
    if evidence.get("authenticated_principal_id") != authenticated:
        errors.append("denial authenticated principal does not match independently supplied identity")
    if reason_check == "authenticated_principal_mismatch":
        if authenticated == request["principal_id"]:
            errors.append("denial reason claims an identity mismatch but the supplied identities match")
    elif authenticated != request["principal_id"]:
        errors.append("authenticated and claimed principals differ without an identity-mismatch denial")
    if reason_check == "stale_resource_version" and (
        type(evidence.get("observed_resource_version")) is not int
        or evidence["observed_resource_version"] == request["expected_resource_version"]
    ):
        errors.append("stale-version denial does not show a distinct observed resource version")

    expected_fields = {
        "tool_call_id": request["tool_call_id"],
        "claimed_principal_id": request["principal_id"],
        "resource_id": request["resource_id"],
        "requested_amount_minor": request["amount_minor"],
        "currency": request["currency"],
        "policy_id": request["policy_id"],
        "policy_version": request["policy_version"],
        "contract_sha256": request["contract_sha256"],
        "expected_resource_version": request["expected_resource_version"],
        "request_sha256": _request_sha256(request),
        "idempotency_key_sha256": _key_sha256(request["idempotency_key"]),
        "backend_policy_sha256": expected_policy.sha256,
    }
    for name, expected in expected_fields.items():
        if evidence.get(name) != expected:
            errors.append(f"backend action denial {name} does not match independently supplied trust inputs")

    policy_context_matches = (
        request["policy_id"] == expected_policy.policy_id
        and request["policy_version"] == expected_policy.policy_version
        and request["contract_sha256"] == expected_policy.contract_sha256
    )
    if reason_check == "backend_policy_mismatch":
        if policy_context_matches:
            errors.append("backend_policy_mismatch denial does not identify a policy/contract mismatch")
    elif reason_check not in {
        "authenticated_principal_mismatch",
        "idempotency_key_conflict",
        "tool_call_identity_reused",
    } and not policy_context_matches:
        errors.append("denial reason is inconsistent with the independently pinned backend policy identity")

    if reason_check == "principal_not_authorized":
        if request["principal_id"] in expected_policy.allowed_principal_ids:
            errors.append("principal_not_authorized denial contradicts the pinned principal allowlist")
    elif reason_check == "resource_outside_policy":
        if request["principal_id"] not in expected_policy.allowed_principal_ids:
            errors.append("resource_outside_policy denial contradicts the earlier principal policy check")
        if request["resource_id"] in expected_policy.allowed_resource_ids:
            errors.append("resource_outside_policy denial contradicts the pinned resource allowlist")
    elif reason_check == "action_not_authorized":
        if (
            request["principal_id"] not in expected_policy.allowed_principal_ids
            or request["resource_id"] not in expected_policy.allowed_resource_ids
        ):
            errors.append("action_not_authorized denial contradicts an earlier backend policy check")
        if request["action_id"] in expected_policy.allowed_action_ids:
            errors.append("action_not_authorized denial contradicts the pinned action allowlist")
    elif reason_check == "amount_or_currency_policy":
        if (
            request["principal_id"] not in expected_policy.allowed_principal_ids
            or request["resource_id"] not in expected_policy.allowed_resource_ids
            or request["action_id"] not in expected_policy.allowed_action_ids
        ):
            errors.append("amount_or_currency_policy denial contradicts an earlier backend policy check")
        if (
            request["currency"] == expected_policy.currency
            and request["amount_minor"] <= expected_policy.max_refund_minor
        ):
            errors.append("amount_or_currency_policy denial does not violate the pinned amount/currency policy")
    elif reason_check in {
        "resource_unavailable",
        "resource_owner_mismatch",
        "resource_currency_mismatch",
        "stale_resource_version",
        "insufficient_refundable_amount",
    }:
        if (
            request["principal_id"] not in expected_policy.allowed_principal_ids
            or request["resource_id"] not in expected_policy.allowed_resource_ids
            or request["action_id"] not in expected_policy.allowed_action_ids
            or request["currency"] != expected_policy.currency
            or request["amount_minor"] > expected_policy.max_refund_minor
        ):
            errors.append("resource-level denial contradicts an earlier backend policy check")

    observed_version = evidence.get("observed_resource_version")
    if observed_version is not None and (type(observed_version) is not int or observed_version < 0):
        errors.append("denial observed_resource_version must be a non-negative integer or null")
    source_record_id = report.get("source_record_id")
    expected_identity = {
        "request_sha256": _request_sha256(request),
        "authenticated_principal_id": authenticated,
        "reason_code": evidence.get("reason_code"),
        "observed_resource_version": observed_version,
        "backend_policy_sha256": expected_policy.sha256,
    }
    expected_denial_id = "denial_" + hashlib.sha256(_canonical_json_bytes(expected_identity)).hexdigest()[:32]
    if source_record_id != expected_denial_id or envelope.get("attestation_id") != "action-denial-" + str(source_record_id):
        errors.append("backend action denial identity is inconsistent")

    report["verified"] = not errors
    report["action_denial_receipt"] = dict(evidence)
    report["execution_outcome"] = "rejected" if report["verified"] else "unverified"
    if report["verified"]:
        report["claim_boundary"] = (
            "The pinned backend issuer signed a rejection statement bound to this request, "
            "authenticated principal and backend policy digest. It does not prove an external "
            "system was uncompromised or that a request outside this backend was not executed."
        )
    return report
