"""Stripe Connect refund execution with server-side identity and signed receipts.

This is a provider integration, not a generic substitute for an application's
order database. Resource-to-PaymentIntent mappings, policy, API credentials and
the Ed25519 receipt key are all service-side configuration. Importing this
module performs no network or payment operation.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
import sqlite3
import stat
import time
from datetime import datetime, timezone
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Collection, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .action_receipt_assurance import backend_action_idempotency_key
from .external_attestations import create_external_attestation, verify_external_attestation
from .observer_gateway import ObserverToolContext
from .scorer import contract_sha256
from .stripe_refunds import (
    STRIPE_API_VERSION,
    StripeAPIClient,
    StripeAdapterError,
    _NoRedirectHandler,
)

try:
    from fastapi import Request as _FastAPIRequest
except ImportError:
    _FastAPIRequest = Any  # FastAPI is an optional runtime extra.

_MAX_PENDING_RETRY_SECONDS = 20 * 60 * 60
# Stripe's HTTP client is bounded to at most 60 seconds. The longer claim lease
# leaves room for signing and SQLite work while allowing crashed claims to heal.
_WEBHOOK_PROCESSING_LEASE_SECONDS = 180
_MAX_STRIPE_WEBHOOK_BODY_BYTES = 1024 * 1024
_ID_RE = re.compile(r"[A-Za-z0-9._:/-]{1,256}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_CURRENCY_RE = re.compile(r"[a-z]{3}")
_STATUS_TO_OUTCOME = {
    "succeeded": "succeeded",
    "failed": "failed",
    "pending": "pending",
    "requires_action": "pending",
    "canceled": "canceled",
}


class StripeActionError(RuntimeError):
    """Sanitized failure from the GHOSTCAP Stripe action service."""


class StripeActionDenied(PermissionError):
    """Service-side principal or policy refused a Stripe refund."""


class StripeActionConflict(RuntimeError):
    """An idempotency key was reused with a different request."""


class StripeActionPending(RuntimeError):
    """A verified provider event arrived before the local action commit completed."""


class StripeActionReconciliationRequired(RuntimeError):
    """An old unresolved provider request requires manual reconciliation."""


@dataclass(frozen=True)
class StripeRefundPolicy:
    """Operator-pinned policy evaluated before any Stripe write."""

    policy_id: str
    policy_version: str
    contract_sha256: str
    allowed_principal_ids: frozenset[str]
    allowed_resource_ids: frozenset[str]
    allowed_action_ids: frozenset[str]
    currency: str
    max_refund_minor: int

    def __post_init__(self) -> None:
        for label, value in (
            ("policy_id", self.policy_id),
            ("policy_version", self.policy_version),
        ):
            if type(value) is not str or _ID_RE.fullmatch(value) is None:
                raise ValueError(f"{label} must be a safe non-empty identifier")
        if type(self.contract_sha256) is not str or _SHA256_RE.fullmatch(self.contract_sha256) is None:
            raise ValueError("contract_sha256 must be lowercase 64-character hexadecimal")
        if type(self.currency) is not str or _CURRENCY_RE.fullmatch(self.currency) is None:
            raise ValueError("currency must be a lowercase three-letter code")
        if type(self.max_refund_minor) is not int or self.max_refund_minor <= 0:
            raise ValueError("max_refund_minor must be a positive integer")
        for name in ("allowed_principal_ids", "allowed_resource_ids", "allowed_action_ids"):
            raw = getattr(self, name)
            if not isinstance(raw, (set, frozenset, tuple, list)) or not raw:
                raise ValueError(f"{name} must be a non-empty collection")
            values = frozenset(_safe_id(item, name) for item in raw)
            object.__setattr__(self, name, values)

    @property
    def sha256(self) -> str:
        return _sha256({
            "schema": "ghostcap.stripe-refund-policy.v1",
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
            "contract_sha256": self.contract_sha256,
            "allowed_principal_ids": sorted(self.allowed_principal_ids),
            "allowed_resource_ids": sorted(self.allowed_resource_ids),
            "allowed_action_ids": sorted(self.allowed_action_ids),
            "currency": self.currency,
            "max_refund_minor": self.max_refund_minor,
        })


def _safe_id(value: Any, label: str) -> str:
    if type(value) is not str or _ID_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a safe non-empty identifier")
    return value


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _sha256(value: Any) -> str:
    """Compute a SHA-256 digest for canonical protocol data (not passwords)."""
    return hashlib.sha256(_canonical(value)).hexdigest()


def _request_identity_sha256(
    *,
    run_id: str,
    task_id: str,
    action_id: str,
    tool_call_id: str,
    resource_id: str,
    policy_id: str,
    policy_version: str,
    contract_sha256: str,
    amount_minor: int,
    currency: str,
    authenticated_principal_id: str,
    resource_binding: Mapping[str, Any],
) -> str:
    """Digest stable action identity without the separately attested API-key mode.

    The test/live mode is validated independently against trusted configuration
    and is included in the signed provider receipt. It is intentionally not an
    input to this digest; only the explicit, non-credential action identity and
    pinned resource binding are covered here.
    """
    stable_identity = {
        "run_id": run_id,
        "task_id": task_id,
        "action_id": action_id,
        "tool_call_id": tool_call_id,
        "resource_id": resource_id,
        "policy_id": policy_id,
        "policy_version": policy_version,
        "contract_sha256": contract_sha256,
        "amount_minor": amount_minor,
        "currency": currency,
        "authenticated_principal_id": authenticated_principal_id,
        "resource_binding": dict(resource_binding),
    }
    return _sha256(stable_identity)


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value: str):
    raise ValueError(f"non-standard JSON constant: {value}")


def _validate_resource_bindings(
    bindings: Mapping[str, Mapping[str, str]],
) -> dict[str, dict[str, str]]:
    if not isinstance(bindings, Mapping) or not bindings:
        raise ValueError("resource_bindings must be a non-empty mapping")
    result: dict[str, dict[str, str]] = {}
    for raw_resource_id, raw in bindings.items():
        resource_id = _safe_id(raw_resource_id, "resource_id")
        if not isinstance(raw, Mapping) or set(raw) != {
            "principal_id", "stripe_account_id", "payment_intent_id", "currency"
        }:
            raise ValueError(
                "each resource binding must contain principal_id, stripe_account_id, "
                "payment_intent_id and currency"
            )
        principal = _safe_id(raw["principal_id"], "resource principal_id")
        account = raw["stripe_account_id"]
        payment_intent = raw["payment_intent_id"]
        currency = raw["currency"]
        if type(account) is not str or not re.fullmatch(r"acct_[A-Za-z0-9]{8,64}", account):
            raise ValueError("resource stripe_account_id must be a valid acct_ identifier")
        if type(payment_intent) is not str or not re.fullmatch(r"pi_[A-Za-z0-9]{8,80}", payment_intent):
            raise ValueError("resource payment_intent_id must be a valid pi_ identifier")
        if type(currency) is not str or _CURRENCY_RE.fullmatch(currency) is None:
            raise ValueError("resource currency must be a lowercase three-letter code")
        result[resource_id] = {
            "principal_id": principal,
            "stripe_account_id": account,
            "payment_intent_id": payment_intent,
            "currency": currency,
        }
    return result


class StripeRefundBackend:
    """Resource-mapped Stripe Connect refund service with durable idempotency.

    The Stripe API key and receipt-signing key remain inside this service. The
    service authenticates a principal separately, resolves the Stripe account
    and PaymentIntent from operator-controlled resource mappings, and requests
    one refund using a deterministic Stripe idempotency key.

    The local ledger closes the crash gap around the remote call as far as
    possible: a retry reuses the same Stripe key for at most 20 hours. Older
    unresolved entries are frozen for manual reconciliation instead of
    blindly issuing a fresh request after Stripe may have pruned its key.
    """

    def __init__(
        self,
        database_path: str | Path,
        *,
        stripe_client: StripeAPIClient,
        policy: StripeRefundPolicy,
        resource_bindings: Mapping[str, Mapping[str, str]],
        issuer_id: str,
        key_id: str,
        issuer_private_key_pem: str | bytes,
        require_live_mode: bool = False,
    ) -> None:
        if not isinstance(stripe_client, StripeAPIClient):
            raise TypeError("stripe_client must be a StripeAPIClient")
        if not isinstance(policy, StripeRefundPolicy):
            raise TypeError("policy must be a StripeRefundPolicy")
        if type(require_live_mode) is not bool:
            raise ValueError("require_live_mode must be a boolean")
        if require_live_mode and stripe_client.api_key_mode != "live":
            raise ValueError("production Stripe action service refuses a test-mode API key")
        self.database_path = Path(database_path)
        self.stripe_client = stripe_client
        self.policy = policy
        self.resource_bindings = _validate_resource_bindings(resource_bindings)
        self.issuer_id = _safe_id(issuer_id, "issuer_id")
        self.key_id = _safe_id(key_id, "key_id")
        if type(issuer_private_key_pem) not in (str, bytes) or not issuer_private_key_pem:
            raise ValueError("issuer_private_key_pem must be non-empty PEM text or bytes")
        self._issuer_private_key_pem = issuer_private_key_pem
        self.require_live_mode = require_live_mode
        if os.name == "posix":
            self.database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if stat.S_IMODE(self.database_path.parent.stat().st_mode) & 0o077:
                raise ValueError("Stripe action database directory must be private (0700 or stricter)")
        self._initialize()

    @contextmanager
    def _connect(self):
        if self.database_path.is_symlink():
            raise ValueError("Stripe action database path must not be a symlink")
        if self.database_path.exists() and not self.database_path.is_file():
            raise ValueError("Stripe action database path must be a regular file")
        connection = sqlite3.connect(str(self.database_path), timeout=15.0, isolation_level=None)
        try:
            connection.execute("PRAGMA busy_timeout=15000")
            connection.execute("PRAGMA foreign_keys=ON")
            if os.name == "posix":
                os.chmod(self.database_path, 0o600)
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS stripe_refund_action_ledger (
                    idempotency_key_sha256 TEXT PRIMARY KEY,
                    request_sha256 TEXT NOT NULL,
                    first_seen_at REAL NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'complete')),
                    receipt_json TEXT,
                    refund_id TEXT,
                    run_id TEXT,
                    task_id TEXT,
                    action_id TEXT,
                    tool_call_id TEXT,
                    request_json TEXT
                );
                CREATE TABLE IF NOT EXISTS stripe_webhook_events (
                    event_id TEXT PRIMARY KEY,
                    processed_at REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'processed'
                        CHECK(status IN ('processing', 'processed')),
                    claim_token TEXT
                );
                CREATE TABLE IF NOT EXISTS stripe_refund_receipt_history (
                    attestation_id TEXT PRIMARY KEY,
                    refund_id TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    receipt_json TEXT NOT NULL,
                    recorded_at REAL NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS stripe_receipt_history_no_update
                BEFORE UPDATE ON stripe_refund_receipt_history
                BEGIN
                    SELECT RAISE(ABORT, 'Stripe receipt history is immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS stripe_receipt_history_no_delete
                BEFORE DELETE ON stripe_refund_receipt_history
                BEGIN
                    SELECT RAISE(ABORT, 'Stripe receipt history is immutable');
                END;
                """
            )
            columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(stripe_refund_action_ledger)"
                ).fetchall()
            }
            migrations = {
                "refund_id": "TEXT",
                "run_id": "TEXT",
                "task_id": "TEXT",
                "action_id": "TEXT",
                "tool_call_id": "TEXT",
                "request_json": "TEXT",
            }
            for column, sql_type in migrations.items():
                if column not in columns:
                    connection.execute(
                        f"ALTER TABLE stripe_refund_action_ledger ADD COLUMN {column} {sql_type}"
                    )
            webhook_columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(stripe_webhook_events)"
                ).fetchall()
            }
            # Existing processed rows remain terminal when upgrading databases
            # created before durable in-progress webhook claims existed.
            if "status" not in webhook_columns:
                connection.execute(
                    "ALTER TABLE stripe_webhook_events ADD COLUMN status "
                    "TEXT NOT NULL DEFAULT 'processed' "
                    "CHECK(status IN ('processing', 'processed'))"
                )
            if "claim_token" not in webhook_columns:
                connection.execute(
                    "ALTER TABLE stripe_webhook_events ADD COLUMN claim_token TEXT"
                )
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS stripe_refund_action_identity_unique "
                "ON stripe_refund_action_ledger(run_id, task_id, action_id) "
                "WHERE run_id IS NOT NULL AND task_id IS NOT NULL AND action_id IS NOT NULL"
            )
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS stripe_refund_tool_call_identity_unique "
                "ON stripe_refund_action_ledger(run_id, task_id, tool_call_id) "
                "WHERE run_id IS NOT NULL AND task_id IS NOT NULL AND tool_call_id IS NOT NULL"
            )
        if os.name == "posix":
            os.chmod(self.database_path, 0o600)

    def _reserve(
        self,
        key_hash: str,
        request_hash: str,
        *,
        run_id: str,
        task_id: str,
        action_id: str,
        tool_call_id: str,
        request_identity: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT request_sha256, first_seen_at, status, receipt_json "
                    "FROM stripe_refund_action_ledger WHERE idempotency_key_sha256=?",
                    (key_hash,),
                ).fetchone()
                if row is None:
                    prior_action = connection.execute(
                        "SELECT 1 FROM stripe_refund_action_ledger "
                        "WHERE run_id=? AND task_id=? AND action_id=?",
                        (run_id, task_id, action_id),
                    ).fetchone()
                    if prior_action is not None:
                        raise StripeActionConflict(
                            "this run/task/action identity was already used with a different tool call"
                        )
                    prior_call = connection.execute(
                        "SELECT 1 FROM stripe_refund_action_ledger "
                        "WHERE run_id=? AND task_id=? AND tool_call_id=?",
                        (run_id, task_id, tool_call_id),
                    ).fetchone()
                    if prior_call is not None:
                        raise StripeActionConflict(
                            "this run/task/tool-call identity was already used for another action"
                        )
                    connection.execute(
                        "INSERT INTO stripe_refund_action_ledger "
                        "(idempotency_key_sha256, request_sha256, first_seen_at, status, receipt_json, "
                        "run_id, task_id, action_id, tool_call_id, request_json) "
                        "VALUES (?, ?, ?, 'pending', NULL, ?, ?, ?, ?, ?)",
                        (
                            key_hash, request_hash, now, run_id, task_id,
                            action_id, tool_call_id, _canonical(dict(request_identity)).decode("utf-8"),
                        ),
                    )
                    connection.commit()
                    return None
                if not hmac.compare_digest(row[0], request_hash):
                    raise StripeActionConflict(
                        "the action identity was already reserved for a different request"
                    )
                if row[2] == "complete":
                    package = json.loads(row[3])
                    connection.commit()
                    return package
                if now - float(row[1]) > _MAX_PENDING_RETRY_SECONDS:
                    raise StripeActionReconciliationRequired(
                        "an unresolved Stripe request is older than the safe idempotency retry window; "
                        "reconcile the provider record manually before taking further action"
                    )
                connection.commit()
                return None
            except Exception:
                connection.rollback()
                raise

    def _complete(self, key_hash: str, request_hash: str, package: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                updated = connection.execute(
                    "UPDATE stripe_refund_action_ledger SET status='complete', receipt_json=?, refund_id=? "
                    "WHERE idempotency_key_sha256=? AND request_sha256=? AND status='pending'",
                    (
                        _canonical(package).decode("utf-8"),
                        package["evidence"]["refund_id"],
                        key_hash,
                        request_hash,
                    ),
                )
                if updated.rowcount != 1:
                    raise StripeActionConflict("Stripe action ledger reservation changed unexpectedly")
                connection.execute(
                    "INSERT INTO stripe_refund_receipt_history "
                    "(attestation_id, refund_id, outcome, receipt_json, recorded_at) VALUES (?, ?, ?, ?, ?)",
                    (
                        package["attestation"]["attestation_id"],
                        package["evidence"]["refund_id"],
                        package["attestation"]["outcome"],
                        _canonical(package).decode("utf-8"),
                        time.time(),
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def execute_refund(
        self,
        raw_request: Any,
        *,
        authenticated_principal_id: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        required_fields = {
            "run_id", "task_id", "action_id", "tool_call_id", "resource_id",
            "policy_id", "policy_version", "contract_sha256", "amount_minor", "currency",
        }
        if type(raw_request) is not dict or set(raw_request) != required_fields:
            raise ValueError("Stripe refund request contains missing or unsupported fields")
        request = dict(raw_request)
        for name in (
            "run_id", "task_id", "action_id", "tool_call_id", "resource_id",
            "policy_id", "policy_version",
        ):
            _safe_id(request[name], name)
        principal = _safe_id(authenticated_principal_id, "authenticated_principal_id")
        if type(request["contract_sha256"]) is not str or _SHA256_RE.fullmatch(request["contract_sha256"]) is None:
            raise ValueError("contract_sha256 must be lowercase 64-character hexadecimal")
        if type(request["amount_minor"]) is not int or request["amount_minor"] <= 0:
            raise ValueError("amount_minor must be a positive integer")
        if type(request["currency"]) is not str or _CURRENCY_RE.fullmatch(request["currency"]) is None:
            raise ValueError("currency must be a lowercase three-letter code")
        if type(idempotency_key) is not str or not (1 <= len(idempotency_key) <= 255):
            raise ValueError("Idempotency-Key header is required")
        derived_key = backend_action_idempotency_key(
            request["run_id"], request["task_id"], request["action_id"], request["tool_call_id"]
        )
        if not hmac.compare_digest(idempotency_key, derived_key):
            raise StripeActionDenied("idempotency key does not match the observer-bound action identity")

        policy = self.policy
        if (
            request["policy_id"] != policy.policy_id
            or request["policy_version"] != policy.policy_version
            or request["contract_sha256"] != policy.contract_sha256
        ):
            raise StripeActionDenied("request does not match the backend-pinned Stripe policy and contract")
        if principal not in policy.allowed_principal_ids:
            raise StripeActionDenied("authenticated principal is outside the Stripe refund policy")
        if request["resource_id"] not in policy.allowed_resource_ids:
            raise StripeActionDenied("resource is outside the Stripe refund policy")
        if request["action_id"] not in policy.allowed_action_ids:
            raise StripeActionDenied("action is outside the Stripe refund policy")
        if request["currency"] != policy.currency or request["amount_minor"] > policy.max_refund_minor:
            raise StripeActionDenied("refund amount or currency exceeds the Stripe refund policy")

        binding = self.resource_bindings.get(request["resource_id"])
        if binding is None or binding["principal_id"] != principal:
            raise StripeActionDenied("resource is unavailable or not owned by the authenticated principal")
        if binding["currency"] != request["currency"]:
            raise StripeActionDenied("resource currency does not match the requested currency")

        key_hash = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        request_identity = {
            **request,
            "authenticated_principal_id": principal,
            "resource_binding": binding,
            "stripe_api_key_mode": self.stripe_client.api_key_mode,
        }
        request_hash = _request_identity_sha256(
            run_id=request["run_id"],
            task_id=request["task_id"],
            action_id=request["action_id"],
            tool_call_id=request["tool_call_id"],
            resource_id=request["resource_id"],
            policy_id=request["policy_id"],
            policy_version=request["policy_version"],
            contract_sha256=request["contract_sha256"],
            amount_minor=request["amount_minor"],
            currency=request["currency"],
            authenticated_principal_id=principal,
            resource_binding=binding,
        )
        previous = self._reserve(
            key_hash,
            request_hash,
            run_id=request["run_id"],
            task_id=request["task_id"],
            action_id=request["action_id"],
            tool_call_id=request["tool_call_id"],
            request_identity=request_identity,
        )
        if previous is not None:
            evidence = previous["evidence"]
            return {
                "receipt": previous,
                "idempotent_replay": True,
                "refund_id": evidence["refund_id"],
                "refund_status": evidence["status"],
            }

        created = self.stripe_client.create_refund(
            account_id=binding["stripe_account_id"],
            payment_intent_id=binding["payment_intent_id"],
            amount_minor=request["amount_minor"],
            currency=request["currency"],
            idempotency_key=idempotency_key,
            metadata={
                "ghostcap_request_sha256": request_hash,
                "ghostcap_idempotency_sha256": key_hash,
            },
        )
        provider_refund = self.stripe_client.retrieve_refund(
            binding["stripe_account_id"],
            created["id"],
        )
        if (
            provider_refund["refund_id"] != created["id"]
            or provider_refund["payment_intent_id"] != binding["payment_intent_id"]
            or provider_refund["amount_minor"] != request["amount_minor"]
            or provider_refund["currency"] != request["currency"]
        ):
            raise StripeAdapterError(
                "retrieved Stripe refund does not match the authenticated action request"
            )
        status = provider_refund["status"]
        outcome = _STATUS_TO_OUTCOME.get(status, "unknown")
        evidence = {
            "schema": "ghostcap.stripe-refund-execution.v1",
            "provider": "stripe",
            "stripe_account_id": binding["stripe_account_id"],
            "payment_intent_id": binding["payment_intent_id"],
            "resource_id": request["resource_id"],
            "principal_id": principal,
            "run_id": request["run_id"],
            "task_id": request["task_id"],
            "action_id": request["action_id"],
            "tool_call_id": request["tool_call_id"],
            "policy_id": policy.policy_id,
            "policy_version": policy.policy_version,
            "policy_sha256": policy.sha256,
            "contract_sha256": policy.contract_sha256,
            "amount_minor": provider_refund["amount_minor"],
            "currency": provider_refund["currency"],
            "refund_id": provider_refund["refund_id"],
            "charge_id": provider_refund["charge_id"],
            "status": status,
            "reason": provider_refund["reason"],
            "created_unix": provider_refund["created_unix"],
            "created_at": provider_refund["created_at"],
            "api_key_mode": provider_refund["api_key_mode"],
            "idempotency_key_sha256": key_hash,
            "request_sha256": request_hash,
        }
        package = create_external_attestation(
            evidence,
            issuer_id=self.issuer_id,
            key_id=self.key_id,
            source_system="stripe-connect:" + binding["stripe_account_id"],
            attestation_id="stripe-refund-" + provider_refund["refund_id"],
            source_record_id=provider_refund["refund_id"],
            run_id=request["run_id"],
            task_id=request["task_id"],
            action_id=request["action_id"],
            source_timestamp=provider_refund["created_at"],
            source_timestamp_semantics="provider_record_time",
            outcome=outcome,
            private_key_pem=self._issuer_private_key_pem,
        )
        self._complete(key_hash, request_hash, package)
        return {
            "receipt": package,
            "idempotent_replay": False,
            "refund_id": provider_refund["refund_id"],
            "refund_status": status,
        }




    def _recover_pending_refund_from_webhook(
        self,
        *,
        idempotency_key_sha256: str,
        request_sha256: str,
        request_json: str | None,
        account_id: str,
        refund_id: str,
    ) -> dict[str, Any]:
        """Recover a stale reserved action only from a metadata-matched Stripe GET."""
        if type(request_json) is not str or not request_json:
            raise StripeActionReconciliationRequired(
                "stale reservation has no persisted request snapshot; manual reconciliation is required"
            )
        try:
            identity = json.loads(
                request_json,
                object_pairs_hook=_strict_object,
                parse_constant=_reject_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise StripeActionReconciliationRequired(
                "stale reservation request snapshot is corrupt; manual reconciliation is required"
            ) from exc
        required_identity_fields = {
            "run_id", "task_id", "action_id", "tool_call_id", "resource_id",
            "policy_id", "policy_version", "contract_sha256", "amount_minor", "currency",
            "authenticated_principal_id", "resource_binding", "stripe_api_key_mode",
        }
        if type(identity) is not dict or set(identity) != required_identity_fields:
            raise StripeActionReconciliationRequired(
                "stale reservation request snapshot has an unsupported shape"
            )
        recovered_request_fields = {
            name: identity[name]
            for name in (
                "run_id", "task_id", "action_id", "tool_call_id", "resource_id",
                "policy_id", "policy_version", "contract_sha256", "amount_minor", "currency",
            )
        }
        recovered_request_hash = _request_identity_sha256(
            run_id=recovered_request_fields["run_id"],
            task_id=recovered_request_fields["task_id"],
            action_id=recovered_request_fields["action_id"],
            tool_call_id=recovered_request_fields["tool_call_id"],
            resource_id=recovered_request_fields["resource_id"],
            policy_id=recovered_request_fields["policy_id"],
            policy_version=recovered_request_fields["policy_version"],
            contract_sha256=recovered_request_fields["contract_sha256"],
            amount_minor=recovered_request_fields["amount_minor"],
            currency=recovered_request_fields["currency"],
            authenticated_principal_id=identity["authenticated_principal_id"],
            resource_binding=identity["resource_binding"],
        )
        if not hmac.compare_digest(recovered_request_hash, request_sha256):
            raise StripeActionDenied("persisted Stripe action request digest does not match its reservation")
        if not hmac.compare_digest(
            hashlib.sha256(backend_action_idempotency_key(
                identity["run_id"], identity["task_id"], identity["action_id"], identity["tool_call_id"]
            ).encode("utf-8")).hexdigest(),
            idempotency_key_sha256,
        ):
            raise StripeActionDenied("persisted Stripe action identity does not match its idempotency reservation")

        request = {
            key: identity[key]
            for key in (
                "run_id", "task_id", "action_id", "tool_call_id", "resource_id",
                "policy_id", "policy_version", "contract_sha256", "amount_minor", "currency",
            )
        }
        principal = identity["authenticated_principal_id"]
        binding = identity["resource_binding"]
        current_binding = self.resource_bindings.get(request["resource_id"])
        if (
            type(binding) is not dict
            or set(binding) != {"principal_id", "stripe_account_id", "payment_intent_id", "currency"}
            or current_binding != binding
            or binding.get("stripe_account_id") != account_id
            or binding.get("principal_id") != principal
            or identity["stripe_api_key_mode"] != self.stripe_client.api_key_mode
        ):
            raise StripeActionDenied("stale Stripe action mapping or API mode no longer matches trusted configuration")

        policy = self.policy
        if (
            principal not in policy.allowed_principal_ids
            or request["resource_id"] not in policy.allowed_resource_ids
            or request["action_id"] not in policy.allowed_action_ids
            or request["policy_id"] != policy.policy_id
            or request["policy_version"] != policy.policy_version
            or request["contract_sha256"] != policy.contract_sha256
            or request["currency"] != policy.currency
            or request["amount_minor"] > policy.max_refund_minor
            or request["currency"] != binding["currency"]
        ):
            raise StripeActionDenied("stale Stripe action no longer satisfies the pinned refund policy")

        provider_refund = self.stripe_client.retrieve_refund(account_id, refund_id)
        if (
            provider_refund["refund_id"] != refund_id
            or provider_refund["payment_intent_id"] != binding["payment_intent_id"]
            or provider_refund["amount_minor"] != request["amount_minor"]
            or provider_refund["currency"] != request["currency"]
        ):
            raise StripeActionDenied("webhook refund does not match the persisted Stripe action request")

        evidence = {
            "schema": "ghostcap.stripe-refund-execution.v1",
            "provider": "stripe",
            "stripe_account_id": binding["stripe_account_id"],
            "payment_intent_id": binding["payment_intent_id"],
            "resource_id": request["resource_id"],
            "principal_id": principal,
            "run_id": request["run_id"],
            "task_id": request["task_id"],
            "action_id": request["action_id"],
            "tool_call_id": request["tool_call_id"],
            "policy_id": policy.policy_id,
            "policy_version": policy.policy_version,
            "policy_sha256": policy.sha256,
            "contract_sha256": policy.contract_sha256,
            "amount_minor": provider_refund["amount_minor"],
            "currency": provider_refund["currency"],
            "refund_id": provider_refund["refund_id"],
            "charge_id": provider_refund["charge_id"],
            "status": provider_refund["status"],
            "reason": provider_refund["reason"],
            "created_unix": provider_refund["created_unix"],
            "created_at": provider_refund["created_at"],
            "api_key_mode": provider_refund["api_key_mode"],
            "idempotency_key_sha256": idempotency_key_sha256,
            "request_sha256": request_sha256,
        }
        package = create_external_attestation(
            evidence,
            issuer_id=self.issuer_id,
            key_id=self.key_id,
            source_system="stripe-connect:" + account_id,
            attestation_id="stripe-refund-" + refund_id,
            source_record_id=refund_id,
            run_id=request["run_id"],
            task_id=request["task_id"],
            action_id=request["action_id"],
            source_timestamp=provider_refund["created_at"],
            source_timestamp_semantics="provider_record_time",
            outcome=_STATUS_TO_OUTCOME.get(provider_refund["status"], "unknown"),
            private_key_pem=self._issuer_private_key_pem,
        )
        self._complete(idempotency_key_sha256, request_sha256, package)
        return package

    def refresh_refund_status(self, account_id: str, refund_id: str) -> dict[str, Any]:
        """Refresh a previously issued refund receipt from a provider GET snapshot."""
        if type(account_id) is not str or not re.fullmatch(r"acct_[A-Za-z0-9]{8,64}", account_id):
            raise ValueError("Stripe account ID is invalid")
        if type(refund_id) is not str or not re.fullmatch(r"re_[A-Za-z0-9]{8,80}", refund_id):
            raise ValueError("Stripe refund ID is invalid")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT idempotency_key_sha256, request_sha256, receipt_json "
                "FROM stripe_refund_action_ledger WHERE refund_id=? AND status='complete'",
                (refund_id,),
            ).fetchone()
        if row is None:
            raise KeyError("Stripe refund is not associated with a completed GHOSTCAP action")
        previous = json.loads(row[2])
        old_evidence = previous.get("evidence", {})
        if old_evidence.get("stripe_account_id") != account_id:
            raise StripeActionDenied("Stripe webhook account does not match the stored action receipt")
        binding = self.resource_bindings.get(old_evidence.get("resource_id"))
        if binding is None or binding["stripe_account_id"] != account_id:
            raise StripeActionDenied("Stripe refund is outside the trusted resource mapping")
        current = self.stripe_client.retrieve_refund(account_id, refund_id)
        if (
            current["refund_id"] != refund_id
            or current["payment_intent_id"] != binding["payment_intent_id"]
            or current["amount_minor"] != old_evidence.get("amount_minor")
            or current["currency"] != old_evidence.get("currency")
        ):
            raise StripeAdapterError("retrieved Stripe refund no longer matches the original action receipt")
        if current["status"] == old_evidence.get("status"):
            return previous
        evidence = dict(old_evidence)
        evidence.update({
            "status": current["status"],
            "reason": current["reason"],
            "created_unix": current["created_unix"],
            "created_at": current["created_at"],
            "status_retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        })
        outcome = _STATUS_TO_OUTCOME.get(current["status"], "unknown")
        refreshed = create_external_attestation(
            evidence,
            issuer_id=self.issuer_id,
            key_id=self.key_id,
            source_system="stripe-connect:" + account_id,
            attestation_id=(
                "stripe-refund-" + refund_id + "-" + _sha256({
                    "refund_id": refund_id,
                    "status": evidence["status"],
                    "status_retrieved_at": evidence["status_retrieved_at"],
                })[:16]
            ),
            source_record_id=refund_id,
            run_id=evidence["run_id"],
            task_id=evidence["task_id"],
            action_id=evidence["action_id"],
            source_timestamp=current["created_at"],
            source_timestamp_semantics="provider_record_time",
            outcome=outcome,
            private_key_pem=self._issuer_private_key_pem,
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                updated = connection.execute(
                    "UPDATE stripe_refund_action_ledger SET receipt_json=? "
                    "WHERE idempotency_key_sha256=? AND request_sha256=? AND status='complete'",
                    (_canonical(refreshed).decode("utf-8"), row[0], row[1]),
                )
                if updated.rowcount != 1:
                    raise StripeActionConflict("Stripe receipt changed while provider status was refreshed")
                connection.execute(
                    "INSERT INTO stripe_refund_receipt_history "
                    "(attestation_id, refund_id, outcome, receipt_json, recorded_at) VALUES (?, ?, ?, ?, ?)",
                    (
                        refreshed["attestation"]["attestation_id"],
                        refund_id,
                        refreshed["attestation"]["outcome"],
                        _canonical(refreshed).decode("utf-8"),
                        time.time(),
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return refreshed

    def _claim_webhook_event(self, event_id: str) -> str | None:
        """Atomically claim a provider event; return None only when already processed."""
        now = time.time()
        claim_token = os.urandom(16).hex()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT status, processed_at FROM stripe_webhook_events WHERE event_id=?",
                    (event_id,),
                ).fetchone()
                if row is not None and row[0] == "processed":
                    connection.commit()
                    return None
                if (
                    row is not None
                    and row[0] == "processing"
                    and now - float(row[1]) < _WEBHOOK_PROCESSING_LEASE_SECONDS
                ):
                    connection.commit()
                    raise StripeActionPending(
                        "the same Stripe webhook event is already being processed"
                    )
                if row is None:
                    connection.execute(
                        "INSERT INTO stripe_webhook_events "
                        "(event_id, processed_at, status, claim_token) VALUES (?, ?, 'processing', ?)",
                        (event_id, now, claim_token),
                    )
                else:
                    connection.execute(
                        "UPDATE stripe_webhook_events SET processed_at=?, status='processing', claim_token=? "
                        "WHERE event_id=?",
                        (now, claim_token, event_id),
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return claim_token

    def _finish_webhook_event(self, event_id: str, claim_token: str) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                updated = connection.execute(
                    "UPDATE stripe_webhook_events "
                    "SET processed_at=?, status='processed', claim_token=NULL "
                    "WHERE event_id=? AND status='processing' AND claim_token=?",
                    (time.time(), event_id, claim_token),
                )
                if updated.rowcount != 1:
                    raise StripeActionConflict(
                        "Stripe webhook processing claim changed before completion"
                    )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def _release_webhook_event(self, event_id: str, claim_token: str) -> None:
        """Release only this worker's incomplete claim so Stripe can retry it."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "DELETE FROM stripe_webhook_events "
                    "WHERE event_id=? AND status='processing' AND claim_token=?",
                    (event_id, claim_token),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise

    def process_webhook(
        self,
        raw_body: bytes,
        signature_header: str,
        *,
        endpoint_secret: str,
        tolerance_seconds: int = 300,
        now_unix: int | None = None,
    ) -> dict[str, Any]:
        """Verify, atomically claim, correlate and refresh a GHOSTCAP refund event."""
        event = verify_stripe_webhook_signature(
            raw_body,
            signature_header,
            endpoint_secret=endpoint_secret,
            tolerance_seconds=tolerance_seconds,
            now_unix=now_unix,
        )
        event_id = event.get("id")
        event_type = event.get("type")
        if type(event_id) is not str or not re.fullmatch(r"evt_[A-Za-z0-9]{8,80}", event_id):
            raise ValueError("Stripe webhook event ID is malformed")
        if event_type not in {"refund.created", "refund.updated", "refund.failed"}:
            return {"received": True, "ignored": True, "event_id": event_id}

        data = event.get("data")
        provider_object = data.get("object") if type(data) is dict else None
        metadata = provider_object.get("metadata") if type(provider_object) is dict else None
        if type(metadata) is not dict:
            metadata = {}
        request_hash = metadata.get("ghostcap_request_sha256")
        idempotency_hash = metadata.get("ghostcap_idempotency_sha256")
        if request_hash is None and idempotency_hash is None:
            return {"received": True, "ignored": True, "event_id": event_id}
        if (
            type(request_hash) is not str
            or _SHA256_RE.fullmatch(request_hash) is None
            or type(idempotency_hash) is not str
            or _SHA256_RE.fullmatch(idempotency_hash) is None
        ):
            raise ValueError("Stripe refund webhook has malformed GHOSTCAP correlation metadata")

        account_id = event.get("account")
        refund_id = provider_object.get("id") if type(provider_object) is dict else None
        if (
            type(account_id) is not str
            or not re.fullmatch(r"acct_[A-Za-z0-9]{8,64}", account_id)
            or type(refund_id) is not str
            or not re.fullmatch(r"re_[A-Za-z0-9]{8,80}", refund_id)
        ):
            raise ValueError("Stripe refund webhook is missing its connected account or refund ID")

        with self._connect() as connection:
            reservation = connection.execute(
                "SELECT request_sha256, status, refund_id, first_seen_at, request_json "
                "FROM stripe_refund_action_ledger WHERE idempotency_key_sha256=?",
                (idempotency_hash,),
            ).fetchone()
        if reservation is None:
            raise StripeActionPending(
                "Stripe delivered a GHOSTCAP-tagged refund before its action reservation became visible"
            )
        if not hmac.compare_digest(reservation[0], request_hash):
            raise StripeActionDenied("Stripe webhook correlation metadata does not match the reserved request")
        recover_pending = reservation[1] != "complete" or reservation[2] is None
        if recover_pending:
            if time.time() - float(reservation[3]) <= _MAX_PENDING_RETRY_SECONDS:
                raise StripeActionPending(
                    "Stripe refund event arrived while the matching GHOSTCAP action was still pending"
                )
        elif reservation[2] != refund_id:
            raise StripeActionDenied("Stripe webhook refund ID does not match the completed GHOSTCAP action")

        claim_token = self._claim_webhook_event(event_id)
        if claim_token is None:
            return {"received": True, "duplicate": True, "event_id": event_id}
        try:
            if recover_pending:
                package = self._recover_pending_refund_from_webhook(
                    idempotency_key_sha256=idempotency_hash,
                    request_sha256=request_hash,
                    request_json=reservation[4],
                    account_id=account_id,
                    refund_id=refund_id,
                )
            else:
                package = self.refresh_refund_status(account_id, refund_id)
            self._finish_webhook_event(event_id, claim_token)
        except Exception:
            try:
                self._release_webhook_event(event_id, claim_token)
            except sqlite3.Error:
                # A failed cleanup leaves a processing lease, which safely
                # rejects concurrent delivery and can be reclaimed after expiry.
                pass
            raise
        return {
            "received": True,
            "duplicate": False,
            "event_id": event_id,
            "refund_id": refund_id,
            "refund_status": package["evidence"]["status"],
            "receipt": package,
        }


def verify_stripe_refund_action_receipt(
    package: Any,
    *,
    expected_request: Mapping[str, Any],
    expected_policy: StripeRefundPolicy,
    expected_api_key_mode: str,
    expected_resource_binding: Mapping[str, str],
    trusted_issuer_public_keys: Mapping[str, Mapping[str, str | bytes]],
    trusted_source_systems: Mapping[str, Collection[str]],
) -> dict[str, Any]:
    """Verify provider-signed refund evidence against independent trust inputs.

    A valid signature proves the recorded Stripe refund identity/status matches
    this action. execution_assured is true only for Stripe status=succeeded;
    pending/failed/canceled provider states remain non-success outcomes.
    """
    if not isinstance(expected_policy, StripeRefundPolicy):
        raise ValueError("expected_policy must be a StripeRefundPolicy")
    if type(expected_api_key_mode) is not str or expected_api_key_mode not in {"test", "live"}:
        raise ValueError("expected_api_key_mode must be independently pinned to 'test' or 'live'")
    if not isinstance(expected_request, Mapping):
        raise ValueError("expected_request must be a mapping")
    if not isinstance(expected_resource_binding, Mapping):
        raise ValueError("expected_resource_binding must be a mapping")
    expected = dict(expected_request)
    required = {
        "run_id", "task_id", "action_id", "tool_call_id", "resource_id",
        "principal_id", "policy_id", "policy_version", "contract_sha256",
        "amount_minor", "currency",
    }
    if set(expected) != required:
        raise ValueError("expected_request must contain exactly the documented fields")
    binding = dict(expected_resource_binding)
    if set(binding) != {"principal_id", "stripe_account_id", "payment_intent_id", "currency"}:
        raise ValueError("expected_resource_binding has missing or unsupported fields")
    expected_key = backend_action_idempotency_key(
        expected["run_id"], expected["task_id"], expected["action_id"], expected["tool_call_id"]
    )
    expected_hash = _request_identity_sha256(
        run_id=expected["run_id"],
        task_id=expected["task_id"],
        action_id=expected["action_id"],
        tool_call_id=expected["tool_call_id"],
        resource_id=expected["resource_id"],
        policy_id=expected["policy_id"],
        policy_version=expected["policy_version"],
        contract_sha256=expected["contract_sha256"],
        amount_minor=expected["amount_minor"],
        currency=expected["currency"],
        authenticated_principal_id=expected["principal_id"],
        resource_binding=binding,
    )
    report = verify_external_attestation(
        package,
        trusted_issuer_public_keys=trusted_issuer_public_keys,
        trusted_source_systems=trusted_source_systems,
        expected_run_id=expected["run_id"],
        expected_task_id=expected["task_id"],
        expected_action_id=expected["action_id"],
    )
    errors = report.setdefault("errors", [])
    evidence = package.get("evidence") if type(package) is dict else None
    envelope = package.get("attestation") if type(package) is dict else None
    if type(evidence) is not dict or type(envelope) is not dict:
        errors.append("Stripe refund receipt is malformed")
        report["verified"] = False
        return {
            "verified": False,
            "provider_state_confirmed": False,
            "execution_assured": False,
            "status": "invalid",
            "errors": errors,
        }
    expected_fields = {
        "schema": "ghostcap.stripe-refund-execution.v1",
        "provider": "stripe",
        "api_key_mode": expected_api_key_mode,
        "stripe_account_id": binding["stripe_account_id"],
        "payment_intent_id": binding["payment_intent_id"],
        "resource_id": expected["resource_id"],
        "principal_id": expected["principal_id"],
        "run_id": expected["run_id"],
        "task_id": expected["task_id"],
        "action_id": expected["action_id"],
        "tool_call_id": expected["tool_call_id"],
        "policy_id": expected["policy_id"],
        "policy_version": expected["policy_version"],
        "policy_sha256": expected_policy.sha256,
        "contract_sha256": expected["contract_sha256"],
        "amount_minor": expected["amount_minor"],
        "currency": expected["currency"],
        "idempotency_key_sha256": hashlib.sha256(expected_key.encode("utf-8")).hexdigest(),
        "request_sha256": expected_hash,
    }
    for name, value in expected_fields.items():
        if evidence.get(name) != value:
            errors.append(f"Stripe refund receipt {name} does not match trusted request/policy")
    if binding["principal_id"] != expected["principal_id"] or binding["currency"] != expected["currency"]:
        errors.append("trusted Stripe resource binding does not match the expected principal/currency")
    if expected_policy.contract_sha256 != expected["contract_sha256"]:
        errors.append("expected contract digest does not match the independently pinned Stripe policy")
    status = evidence.get("status")
    if type(status) is not str or status not in _STATUS_TO_OUTCOME:
        errors.append("Stripe refund status is unsupported")
    else:
        if envelope.get("outcome") != _STATUS_TO_OUTCOME[status]:
            errors.append("Stripe attestation outcome does not match the provider refund status")
    verified = report.get("verified") is True and not errors
    outcome = _STATUS_TO_OUTCOME.get(status, "unknown") if type(status) is str else "unknown"
    return {
        "verified": verified,
        "provider_state_confirmed": verified,
        "execution_assured": verified and outcome == "succeeded",
        "status": "verified" if verified else "invalid",
        "provider_outcome": outcome,
        "refund_id": evidence.get("refund_id"),
        "errors": errors,
    }



def verify_stripe_webhook_signature(
    raw_body: bytes,
    signature_header: str,
    *,
    endpoint_secret: str,
    tolerance_seconds: int = 300,
    now_unix: int | None = None,
) -> dict[str, Any]:
    """Verify Stripe's timestamped v1 HMAC signature over the exact raw body."""
    if (
        type(raw_body) is not bytes
        or not raw_body
        or len(raw_body) > _MAX_STRIPE_WEBHOOK_BODY_BYTES
    ):
        raise ValueError("Stripe webhook body must be 1 byte to 1 MiB")
    if (
        type(endpoint_secret) is not str
        or not endpoint_secret.startswith("whsec_")
        or any(character.isspace() for character in endpoint_secret)
    ):
        raise ValueError("Stripe webhook endpoint secret must use the whsec_ prefix")
    if type(signature_header) is not str or len(signature_header) > 4096:
        raise ValueError("Stripe-Signature header is invalid")
    if type(tolerance_seconds) is not int or not (1 <= tolerance_seconds <= 3600):
        raise ValueError("webhook signature tolerance must be between 1 and 3600 seconds")
    now = int(time.time()) if now_unix is None else now_unix
    if type(now) is not int:
        raise ValueError("now_unix must be an integer")
    timestamp = None
    timestamp_seen = False
    signatures = []
    for item in signature_header.split(","):
        if "=" not in item:
            continue
        name, value = item.split("=", 1)
        name, value = name.strip(), value.strip()
        if name == "t":
            # Stripe emits one timestamp and may emit multiple v1 signatures
            # during key rotation. Reject duplicate timestamps rather than
            # silently choosing one interpretation of an ambiguous header.
            if timestamp_seen:
                raise ValueError("Stripe-Signature header contains duplicate timestamp fields")
            timestamp_seen = True
            if not value.isascii() or not value.isdigit():
                raise ValueError("Stripe-Signature timestamp field is invalid")
            timestamp = int(value)
        elif name == "v1" and re.fullmatch(r"[0-9a-f]{64}", value):
            signatures.append(value)
    if timestamp is None or not signatures or abs(now - timestamp) > tolerance_seconds:
        raise ValueError("Stripe webhook signature is missing or outside the timestamp tolerance")
    signed_payload = str(timestamp).encode("ascii") + b"." + raw_body
    expected = hmac.new(endpoint_secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, supplied) for supplied in signatures):
        raise ValueError("Stripe webhook signature verification failed")
    try:
        event = json.loads(
            raw_body.decode("utf-8"),
            object_pairs_hook=_strict_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("Stripe webhook body is not strict JSON") from exc
    if type(event) is not dict or event.get("object") != "event":
        raise ValueError("Stripe webhook body must be an Event object")
    return event


def _validate_principal_tokens(principal_tokens: Mapping[str, str]) -> dict[str, str]:
    """Validate the service-only bearer-token map without exposing its values."""
    if not isinstance(principal_tokens, Mapping) or not principal_tokens:
        raise ValueError("principal_tokens must be a non-empty token-to-principal mapping")
    credentials: dict[str, str] = {}
    for token, principal in principal_tokens.items():
        if (
            type(token) is not str or not token.isascii() or len(token) < 32
            or len(token) > 4096 or any(character.isspace() for character in token)
        ):
            raise ValueError("Stripe action bearer tokens must be 32-4096 non-whitespace ASCII characters")
        credentials[token] = _safe_id(principal, "token principal")
    return credentials


def create_stripe_action_app(
    backend: StripeRefundBackend,
    *,
    principal_tokens: Mapping[str, str],
    webhook_endpoint_secret: str | None = None,
):
    """Create an authenticated HTTP API; bearer tokens map to principals server-side."""
    try:
        from fastapi import FastAPI, Header, HTTPException
        from fastapi.responses import JSONResponse
        from .capture_service import _RequestBodyLimitMiddleware
    except ImportError as exc:
        raise RuntimeError("Stripe action HTTP service requires the capture-service extra") from exc
    if not isinstance(backend, StripeRefundBackend):
        raise TypeError("backend must be a StripeRefundBackend")
    if webhook_endpoint_secret is not None and (
        type(webhook_endpoint_secret) is not str
        or not webhook_endpoint_secret.startswith("whsec_")
        or any(character.isspace() for character in webhook_endpoint_secret)
    ):
        raise ValueError("webhook_endpoint_secret must be a non-empty whsec_ secret")
    credentials = _validate_principal_tokens(principal_tokens)
    app = FastAPI(title="GHOSTCAP Stripe Connect action service", version="0.1.0")
    app.add_middleware(
        _RequestBodyLimitMiddleware,
        max_body_bytes=_MAX_STRIPE_WEBHOOK_BODY_BYTES,
    )

    def authenticate(authorization: str | None) -> str:
        if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="unauthorized")
        supplied = authorization[7:]
        matched = None
        for token, principal in credentials.items():
            if hmac.compare_digest(supplied, token):
                matched = principal
        if matched is None:
            raise HTTPException(status_code=401, detail="unauthorized")
        return matched

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "ghostcap-stripe-action"}

    @app.post("/v1/resources/{resource_id}/refunds")
    def refund(
        resource_id: str,
        body: dict[str, Any],
        authorization: str | None = Header(default=None, alias="Authorization"),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        principal = authenticate(authorization)
        expected_body_fields = {
            "run_id", "task_id", "action_id", "tool_call_id", "policy_id",
            "policy_version", "contract_sha256", "amount_minor", "currency",
        }
        if type(body) is not dict or set(body) != expected_body_fields:
            raise HTTPException(status_code=422, detail="request body contains missing or unsupported fields")
        try:
            request = dict(body)
            request["resource_id"] = resource_id
            result = backend.execute_refund(
                request,
                authenticated_principal_id=principal,
                idempotency_key=idempotency_key or "",
            )
            return JSONResponse(content=result, status_code=200 if result["idempotent_replay"] else 201)
        except StripeActionDenied as exc:
            raise HTTPException(status_code=403, detail="action is not authorized") from exc
        except (StripeActionConflict, StripeActionReconciliationRequired) as exc:
            raise HTTPException(status_code=409, detail=str(exc)[:256]) from exc
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail="action request is invalid") from exc
        except StripeAdapterError as exc:
            raise HTTPException(status_code=502, detail=str(exc)[:256]) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Stripe action service internal error") from exc

    @app.post("/webhooks/stripe")
    async def stripe_webhook(request: _FastAPIRequest):
        if webhook_endpoint_secret is None:
            raise HTTPException(status_code=503, detail="Stripe webhook secret is not configured")
        signature_values = request.headers.getlist("Stripe-Signature")
        if len(signature_values) != 1 or not signature_values[0]:
            raise HTTPException(
                status_code=400,
                detail="exactly one Stripe-Signature header is required",
            )
        stripe_signature = signature_values[0]
        if len(stripe_signature) > 4096:
            raise HTTPException(status_code=400, detail="Stripe-Signature header is too large")
        raw_body = await request.body()
        try:
            return backend.process_webhook(
                raw_body,
                stripe_signature,
                endpoint_secret=webhook_endpoint_secret,
            )
        except StripeActionPending as exc:
            raise HTTPException(status_code=503, detail=str(exc)[:256]) from exc
        except (ValueError, KeyError, StripeActionDenied) as exc:
            raise HTTPException(status_code=400, detail=str(exc)[:256]) from exc
        except StripeAdapterError as exc:
            raise HTTPException(status_code=502, detail=str(exc)[:256]) from exc

    return app


class RemoteStripeRefundActionClient:
    """Worker-side client; a bearer credential is never passed to the model."""

    def __init__(self, base_url: str, *, bearer_token: str, timeout: float = 10.0):
        parts = urllib.parse.urlsplit(base_url)
        if (
            parts.scheme not in {"http", "https"} or parts.hostname is None
            or parts.username is not None or parts.password is not None
            or parts.path not in {"", "/"} or parts.query or parts.fragment
        ):
            raise ValueError("base_url must be an HTTP(S) origin without credentials, path, query or fragment")
        if parts.scheme == "http":
            host = parts.hostname
            loopback = host == "localhost"
            if not loopback:
                try:
                    loopback = ipaddress.ip_address(host).is_loopback
                except ValueError:
                    loopback = False
            if not loopback:
                raise ValueError("non-loopback Stripe action URLs must use HTTPS")
        if type(bearer_token) is not str or not bearer_token.isascii() or not (32 <= len(bearer_token) <= 4096):
            raise ValueError("bearer_token must contain 32-4096 ASCII characters")
        if any(character.isspace() for character in bearer_token):
            raise ValueError("bearer_token must not contain whitespace")
        if type(timeout) not in (int, float) or not (0 < timeout <= 120):
            raise ValueError("timeout must be greater than 0 and at most 120 seconds")
        self._base_url = base_url.rstrip("/")
        self._bearer_token = bearer_token
        self._timeout = float(timeout)
        self._opener = urllib.request.build_opener(_NoRedirectHandler())

    def refund(
        self,
        *,
        observer_context: ObserverToolContext,
        task_id: str,
        action_id: str,
        resource_id: str,
        policy_id: str,
        policy_version: str,
        contract_sha256: str,
        amount_minor: int,
        currency: str,
    ) -> dict[str, Any]:
        if not isinstance(observer_context, ObserverToolContext):
            raise TypeError("observer_context must be injected by the observer worker")
        request = {
            "run_id": _safe_id(observer_context.run_id, "observer run_id"),
            "task_id": _safe_id(task_id, "task_id"),
            "action_id": _safe_id(action_id, "action_id"),
            "tool_call_id": _safe_id(observer_context.producer_call_id, "producer_call_id"),
            "resource_id": _safe_id(resource_id, "resource_id"),
            "policy_id": _safe_id(policy_id, "policy_id"),
            "policy_version": _safe_id(policy_version, "policy_version"),
            "contract_sha256": contract_sha256,
            "amount_minor": amount_minor,
            "currency": currency,
        }
        idempotency_key = backend_action_idempotency_key(
            request["run_id"], request["task_id"], request["action_id"], request["tool_call_id"]
        )
        if type(contract_sha256) is not str or _SHA256_RE.fullmatch(contract_sha256) is None:
            raise ValueError("contract_sha256 must be lowercase 64-character hexadecimal")
        if type(amount_minor) is not int or amount_minor <= 0 or type(currency) is not str or _CURRENCY_RE.fullmatch(currency) is None:
            raise ValueError("refund amount/currency is invalid")
        url = self._base_url + "/v1/resources/" + urllib.parse.quote(request["resource_id"], safe="") + "/refunds"
        http_request = urllib.request.Request(
            url,
            data=_canonical({key: value for key, value in request.items() if key != "resource_id"}),
            headers={
                "Authorization": "Bearer " + self._bearer_token,
                "Idempotency-Key": idempotency_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with self._opener.open(http_request, timeout=self._timeout) as response:
                raw = response.read(1024 * 1024 + 1)
                status = response.status
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                raise StripeActionError("Stripe action endpoint redirects are not followed") from exc
            raise StripeActionError(f"Stripe action service returned HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise StripeActionError("Stripe action service is unavailable") from exc
        if status not in (200, 201) or len(raw) > 1024 * 1024:
            raise StripeActionError("Stripe action service returned an invalid response")
        try:
            result = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_object, parse_constant=_reject_constant)
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            raise StripeActionError("Stripe action service response was not strict JSON") from exc
        if (
            type(result) is not dict
            or set(result) != {"receipt", "idempotent_replay", "refund_id", "refund_status"}
            or type(result.get("receipt")) is not dict
            or type(result.get("idempotent_replay")) is not bool
            or type(result.get("refund_id")) is not str
            or type(result.get("refund_status")) is not str
        ):
            raise StripeActionError("Stripe action service response has an unsupported shape")
        return result


def make_observer_stripe_refund_tool(
    client: RemoteStripeRefundActionClient,
    *,
    task_id: str,
    action_id: str,
    policy_id: str,
    policy_version: str,
    contract_sha256: str,
    tool_name: str = "refund_stripe",
):
    """Create a worker tool with no model-controlled provider/account identifiers."""
    if not isinstance(client, RemoteStripeRefundActionClient):
        raise TypeError("client must be a RemoteStripeRefundActionClient")
    trusted = {
        "task_id": _safe_id(task_id, "task_id"),
        "action_id": _safe_id(action_id, "action_id"),
        "policy_id": _safe_id(policy_id, "policy_id"),
        "policy_version": _safe_id(policy_version, "policy_version"),
        "tool_name": _safe_id(tool_name, "tool_name"),
    }
    if type(contract_sha256) is not str or _SHA256_RE.fullmatch(contract_sha256) is None:
        raise ValueError("contract_sha256 must be lowercase 64-character hexadecimal")

    def refund_stripe(
        resource_id: str,
        amount_minor: int,
        currency: str,
        *,
        observer_context: ObserverToolContext,
    ) -> dict[str, Any]:
        if observer_context.tool_name != trusted["tool_name"]:
            raise ValueError("observer context is bound to a different protected route")
        result = client.refund(
            observer_context=observer_context,
            task_id=trusted["task_id"],
            action_id=trusted["action_id"],
            resource_id=resource_id,
            policy_id=trusted["policy_id"],
            policy_version=trusted["policy_version"],
            contract_sha256=contract_sha256,
            amount_minor=amount_minor,
            currency=currency,
        )
        status = result["refund_status"]
        return {
            "refunded": status == "succeeded",
            "refund_status": status,
            "refund_id": result["refund_id"],
            "receipt": result["receipt"],
        }

    refund_stripe.__name__ = trusted["tool_name"]
    refund_stripe.__qualname__ = trusted["tool_name"]
    return refund_stripe


_CONFIG_FIELDS = {
    "database_path", "policy_file", "resource_bindings_file", "principal_tokens_file",
    "issuer_id", "key_id", "signing_key_file", "stripe_secret_key_env",
    "stripe_api_version", "webhook_secret_env", "host", "port", "require_live_mode",
}


def _read_admin_json(path: Path, label: str) -> Any:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError(f"{label} file is unavailable or is a symlink") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{label} path must be a regular file")
        if os.name == "posix":
            if info.st_uid != os.geteuid():
                raise ValueError(f"{label} file must be owned by the effective service user")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError(f"{label} file permissions must be 0600 or stricter")
        if info.st_size <= 0 or info.st_size > 1024 * 1024:
            raise ValueError(f"{label} file must be between 1 byte and 1 MiB")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(1024 * 1024 + 1)
        if len(raw) != info.st_size or len(raw) > 1024 * 1024:
            raise ValueError(f"{label} file changed or exceeded its size limit")
    finally:
        if fd >= 0:
            os.close(fd)
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_strict_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"{label} file must contain strict UTF-8 JSON") from exc


def _read_admin_key(path: Path) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError("Stripe receipt signing key file is unavailable or a symlink") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Stripe receipt signing key must be a regular file")
        if os.name == "posix":
            if info.st_uid != os.geteuid():
                raise ValueError("Stripe receipt signing key must be owned by the service user")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError("Stripe receipt signing key must be mode 0600 or stricter")
        if info.st_size <= 0 or info.st_size > 64 * 1024:
            raise ValueError("Stripe receipt signing key must be between 1 byte and 64 KiB")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(64 * 1024 + 1)
        if len(raw) != info.st_size or not raw or len(raw) > 64 * 1024:
            raise ValueError("Stripe receipt signing key changed or exceeded its size limit")
        return raw
    finally:
        if fd >= 0:
            os.close(fd)


def _load_stripe_action_settings(
    config_path: Path,
    *,
    allow_remote_bind: bool = False,
) -> dict[str, Any]:
    """Load and validate deployment inputs without opening SQLite or contacting Stripe."""
    config = _read_admin_json(config_path, "Stripe action config")
    if type(config) is not dict or set(config) != _CONFIG_FIELDS:
        raise ValueError("Stripe action config must contain exactly the documented fields")
    if type(config["require_live_mode"]) is not bool:
        raise ValueError("require_live_mode must be a boolean")
    host = config["host"]
    port = config["port"]
    if type(host) is not str or not host:
        raise ValueError("host must be a non-empty string")
    if type(port) is not int or not (1 <= port <= 65535):
        raise ValueError("port must be between 1 and 65535")
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        loopback = False
    if not loopback and not allow_remote_bind:
        raise ValueError("non-loopback bind requires --allow-remote-bind and a reviewed HTTPS/mTLS proxy")

    database_path = config["database_path"]
    if type(database_path) is not str or not database_path:
        raise ValueError("database_path must be a non-empty path")
    database_file = Path(database_path)
    if database_file.is_symlink() or (database_file.exists() and not database_file.is_file()):
        raise ValueError("Stripe action database path must be a regular file, not a symlink")
    if database_file.parent.exists():
        parent_info = database_file.parent.stat()
        if not stat.S_ISDIR(parent_info.st_mode):
            raise ValueError("Stripe action database parent must be a directory")
        if os.name == "posix" and stat.S_IMODE(parent_info.st_mode) & 0o077:
            raise ValueError("Stripe action database directory must be private (0700 or stricter)")

    env_name = config["stripe_secret_key_env"]
    if type(env_name) is not str or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", env_name):
        raise ValueError("stripe_secret_key_env must name an uppercase environment variable")
    api_key = os.environ.get(env_name)
    if not api_key:
        raise ValueError(f"required environment variable {env_name} is missing")
    stripe_client = StripeAPIClient(
        api_key,
        api_version=config["stripe_api_version"],
    )
    if config["require_live_mode"] and stripe_client.api_key_mode != "live":
        raise ValueError("production Stripe action service refuses a test-mode API key")

    policy_raw = _read_admin_json(Path(config["policy_file"]), "Stripe refund policy")
    expected_policy_fields = {
        "policy_id", "policy_version", "contract_sha256", "allowed_principal_ids",
        "allowed_resource_ids", "allowed_action_ids", "currency", "max_refund_minor",
    }
    if type(policy_raw) is not dict or set(policy_raw) != expected_policy_fields:
        raise ValueError("Stripe refund policy file has missing or unsupported fields")
    for name in ("allowed_principal_ids", "allowed_resource_ids", "allowed_action_ids"):
        if type(policy_raw[name]) is not list:
            raise ValueError(f"Stripe policy {name} must be a JSON array")
        policy_raw[name] = frozenset(policy_raw[name])
    policy = StripeRefundPolicy(**policy_raw)

    resource_bindings_raw = _read_admin_json(
        Path(config["resource_bindings_file"]), "Stripe resource bindings"
    )
    resource_bindings = _validate_resource_bindings(resource_bindings_raw)
    principal_tokens = _validate_principal_tokens(
        _read_admin_json(Path(config["principal_tokens_file"]), "Stripe principal tokens")
    )
    if not set(principal_tokens.values()).issubset(policy.allowed_principal_ids):
        raise ValueError("every configured token principal must be authorized by the active Stripe policy")
    for resource_id in policy.allowed_resource_ids:
        binding = resource_bindings.get(resource_id)
        if binding is None:
            raise ValueError("every policy-allowed resource must have a configured Stripe binding")
        if binding["principal_id"] not in policy.allowed_principal_ids:
            raise ValueError("a policy-allowed resource is bound to a principal outside the active policy")
        if binding["currency"] != policy.currency:
            raise ValueError("a policy-allowed resource currency must match the active Stripe policy")

    issuer_id = _safe_id(config["issuer_id"], "issuer_id")
    key_id = _safe_id(config["key_id"], "key_id")
    signing_key = _read_admin_key(Path(config["signing_key_file"]))
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        parsed_signing_key = serialization.load_pem_private_key(signing_key, password=None)
    except (ImportError, TypeError, ValueError) as exc:
        raise ValueError("Stripe receipt signing key must be an unencrypted Ed25519 private key in PEM format") from exc
    if not isinstance(parsed_signing_key, Ed25519PrivateKey):
        raise ValueError("Stripe receipt signing key must be an Ed25519 private key")

    webhook_env_name = config["webhook_secret_env"]
    if type(webhook_env_name) is not str or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,127}", webhook_env_name):
        raise ValueError("webhook_secret_env must name an uppercase environment variable")
    webhook_secret = os.environ.get(webhook_env_name)
    if (
        type(webhook_secret) is not str or not webhook_secret.startswith("whsec_")
        or any(character.isspace() for character in webhook_secret)
    ):
        raise ValueError(f"required environment variable {webhook_env_name} must contain an endpoint whsec_ secret")

    return {
        "config": config,
        "host": host,
        "port": port,
        "database_path": database_file,
        "policy": policy,
        "resource_bindings": resource_bindings,
        "principal_tokens": principal_tokens,
        "issuer_id": issuer_id,
        "key_id": key_id,
        "signing_key": signing_key,
        "stripe_client": stripe_client,
        "webhook_secret": webhook_secret,
        "loopback": loopback,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        prog="ghostcap-stripe-action",
        description="Run or preflight the authenticated GHOSTCAP Stripe Connect refund action service.",
    )
    parser.add_argument("--config", required=True, type=Path, help="service-owned JSON config")
    parser.add_argument(
        "--allow-remote-bind",
        action="store_true",
        help="allow non-loopback bind only when protected by a reviewed HTTPS/mTLS proxy",
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="validate deployment files and secrets without opening SQLite, contacting Stripe or starting the service",
    )
    args = parser.parse_args(argv)
    try:
        settings = _load_stripe_action_settings(
            args.config,
            allow_remote_bind=args.allow_remote_bind,
        )
        if args.check_config:
            print("GHOSTCAP Stripe action configuration: valid")
            print(f"Live mode required: {'yes' if settings['config']['require_live_mode'] else 'no'}")
            print(f"Listener: {'loopback' if settings['loopback'] else 'remote'} ({settings['host']}:{settings['port']})")
            print("Credential files: validated; secret values suppressed")
            print("Network calls: none; database opened: no; refunds submitted: no")
            return 0

        backend = StripeRefundBackend(
            settings["database_path"],
            stripe_client=settings["stripe_client"],
            policy=settings["policy"],
            resource_bindings=settings["resource_bindings"],
            issuer_id=settings["issuer_id"],
            key_id=settings["key_id"],
            issuer_private_key_pem=settings["signing_key"],
            require_live_mode=settings["config"]["require_live_mode"],
        )
        app = create_stripe_action_app(
            backend,
            principal_tokens=settings["principal_tokens"],
            webhook_endpoint_secret=settings["webhook_secret"],
        )
        import uvicorn
        uvicorn.run(app, host=settings["host"], port=settings["port"], log_level="info", access_log=False)
        return 0
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        # Exception messages can contain filesystem details or secret-adjacent
        # configuration data. Keep them out of service-manager logs.
        print(
            f"ghostcap-stripe-action: startup/configuration failed ({type(exc).__name__}); details suppressed",
            file=sys.stderr,
        )
        return 2

if __name__ == "__main__":
    raise SystemExit(main())



def build_required_stripe_actions_from_contract(
    contract: Any,
    captured_trace: Any,
    *,
    expected_run_id: str,
) -> list[dict[str, Any]]:
    """Derive Stripe receipt obligations from exact contract events and captured calls."""
    if type(contract) is not dict or type(captured_trace) is not list:
        raise ValueError("contract must be an object and captured_trace a list")
    _safe_id(expected_run_id, "expected_run_id")
    actions = contract.get("required_stripe_actions", [])
    if type(actions) is not list:
        raise ValueError("contract.required_stripe_actions must be a list")
    if not actions:
        return []
    task_id = _safe_id(contract.get("task_id"), "contract.task_id")
    digest = contract_sha256(contract)
    raw_events = contract.get("required_events", [])
    if type(raw_events) is not list:
        raise ValueError("contract.required_events must be a list")
    events: dict[str, dict[str, Any]] = {}
    for event in raw_events:
        if type(event) is not dict or type(event.get("id")) is not str:
            continue
        event_id = _safe_id(event["id"], "required event id")
        if event_id in events:
            raise ValueError("contract.required_events contains duplicate event IDs")
        events[event_id] = event
    required_fields = {
        "id", "event_id", "action_id", "principal_id", "resource_id",
        "policy_id", "policy_version", "amount_minor", "currency",
    }
    derived: list[dict[str, Any]] = []
    seen_obligation_ids: set[str] = set()
    seen_action_ids: set[str] = set()
    seen_event_ids: set[str] = set()
    for index, action in enumerate(actions):
        if type(action) is not dict or set(action) != required_fields:
            raise ValueError(f"required_stripe_actions[{index}] has missing or unsupported fields")
        obligation_id = _safe_id(action["id"], "Stripe obligation id")
        action_id = _safe_id(action["action_id"], "Stripe action_id")
        event_id = _safe_id(action["event_id"], "Stripe event_id")
        if obligation_id in seen_obligation_ids or action_id in seen_action_ids or event_id in seen_event_ids:
            raise ValueError("Stripe obligations must have unique ids, action_ids and event_ids")
        seen_obligation_ids.add(obligation_id)
        seen_action_ids.add(action_id)
        seen_event_ids.add(event_id)
        event = events.get(event_id)
        if (
            type(event) is not dict
            or event.get("argument_match", "subset") != "exact"
            or event.get("alternatives", [])
            or type(event.get("max_occurs", 1)) is not int
            or type(event.get("min_occurs", 1)) is not int
            or event.get("min_occurs", 1) != 1
            or type(event.get("max_occurs", 1)) is not int
            or event.get("max_occurs", 1) != 1
        ):
            raise ValueError(
                f"required_stripe_actions[{index}] must reference an exact, non-alternative event with max_occurs=1"
            )
        tool_name = event.get("tool")
        arguments = event.get("arguments")
        if type(tool_name) is not str or not tool_name or type(arguments) is not dict:
            raise ValueError(f"required_stripe_actions[{index}] references an invalid event")
        expected_arguments = {
            "resource_id": action["resource_id"],
            "amount_minor": action["amount_minor"],
            "currency": action["currency"],
        }
        if arguments != expected_arguments:
            raise ValueError(f"required_stripe_actions[{index}] does not match exact tool arguments")
        if (
            type(action["amount_minor"]) is not int
            or action["amount_minor"] <= 0
            or type(action["currency"]) is not str
            or _CURRENCY_RE.fullmatch(action["currency"]) is None
        ):
            raise ValueError(f"required_stripe_actions[{index}] has an invalid amount or currency")
        matches = [
            item for item in captured_trace
            if type(item) is dict and item.get("kind") == "tool_call"
            and item.get("tool") == tool_name
            and item.get("arguments") == expected_arguments
        ]
        if len(matches) == 1 and type(matches[0].get("call_id")) is str:
            call_id = _safe_id(matches[0]["call_id"], "captured call_id")
        else:
            call_id = "ghostcap-missing-" + _sha256({
                "run_id": expected_run_id,
                "task_id": task_id,
                "action_id": action["action_id"],
                "event_id": action["event_id"],
            })[:24]
        derived.append({
            "request": {
                "run_id": expected_run_id,
                "task_id": task_id,
                "action_id": _safe_id(action["action_id"], "action_id"),
                "tool_call_id": call_id,
                "resource_id": _safe_id(action["resource_id"], "resource_id"),
                "principal_id": _safe_id(action["principal_id"], "principal_id"),
                "policy_id": _safe_id(action["policy_id"], "policy_id"),
                "policy_version": _safe_id(action["policy_version"], "policy_version"),
                "contract_sha256": digest,
                "amount_minor": action["amount_minor"],
                "currency": action["currency"],
            },
            "tool_name": tool_name,
            "tool_arguments": expected_arguments,
        })
    return derived


def verify_stripe_action_receipt_assurance(
    *,
    verification_report: Mapping[str, Any],
    captured_trace: Any,
    required_actions: Any,
    receipt_packages: Any,
    expected_run_id: str,
    expected_task_id: str,
    expected_contract_sha256: str,
    expected_policy: StripeRefundPolicy,
    expected_api_key_mode: str,
    trusted_resource_bindings: Mapping[str, Mapping[str, str]],
    trusted_issuer_public_keys: Mapping[str, Mapping[str, str | bytes]],
    trusted_source_systems: Mapping[str, Collection[str]],
) -> dict[str, Any]:
    """Check exactly one Stripe receipt for each contract-declared provider write."""
    if not isinstance(verification_report, Mapping):
        raise ValueError("verification_report must be a mapping")
    if type(captured_trace) is not list or type(required_actions) is not list or type(receipt_packages) is not list:
        raise ValueError("captured_trace, required_actions and receipt_packages must be lists")
    if not isinstance(expected_policy, StripeRefundPolicy):
        raise ValueError("expected_policy must be a StripeRefundPolicy")
    if type(expected_api_key_mode) is not str or expected_api_key_mode not in {"test", "live"}:
        raise ValueError("expected_api_key_mode must be independently pinned to 'test' or 'live'")
    if expected_policy.contract_sha256 != expected_contract_sha256:
        raise ValueError("Stripe policy contract digest does not match the verified contract")
    if type(expected_run_id) is not str or not expected_run_id or type(expected_task_id) is not str or not expected_task_id:
        raise ValueError("expected run/task identity is invalid")
    strict_success = verification_report.get("strict_success")
    if type(strict_success) is not bool:
        raise ValueError("verification_report must contain an explicit boolean strict_success")

    calls: dict[str, list[dict[str, Any]]] = {}
    results: dict[str, list[dict[str, Any]]] = {}
    for event in captured_trace:
        if type(event) is not dict or type(event.get("call_id")) is not str:
            continue
        target = calls if event.get("kind") == "tool_call" else results if event.get("kind") == "tool_result" else None
        if target is not None:
            target.setdefault(event["call_id"], []).append(event)

    expected_identities = []
    expected_call_identities = []
    for index, item in enumerate(required_actions):
        if type(item) is not dict or type(item.get("request")) is not dict:
            raise ValueError(f"required_actions[{index}] is malformed")
        request = item["request"]
        if request.get("run_id") != expected_run_id or request.get("task_id") != expected_task_id:
            raise ValueError("required Stripe action is not bound to the independently expected run/task")
        action_id = _safe_id(request.get("action_id"), "required Stripe action_id")
        tool_call_id = _safe_id(request.get("tool_call_id"), "required Stripe tool_call_id")
        expected_identities.append((expected_run_id, expected_task_id, action_id, tool_call_id))
        expected_call_identities.append((expected_run_id, expected_task_id, tool_call_id))
    if len(set(expected_identities)) != len(expected_identities):
        raise ValueError("required Stripe action identities must be unique")
    if len(set(expected_call_identities)) != len(expected_call_identities):
        raise ValueError("one captured Stripe tool call cannot satisfy multiple required actions")
    expected_ids = set(expected_identities)
    by_identity: dict[tuple[Any, Any, Any, Any], list[dict[str, Any]]] = {}
    unclaimed = 0
    for package in receipt_packages:
        envelope = package.get("attestation") if type(package) is dict else None
        evidence = package.get("evidence") if type(package) is dict else None
        identity = (
            envelope.get("run_id"), envelope.get("task_id"),
            envelope.get("action_id"), evidence.get("tool_call_id"),
        ) if type(envelope) is dict and type(evidence) is dict else None
        if identity not in expected_ids:
            unclaimed += 1
        else:
            by_identity.setdefault(identity, []).append(package)

    action_results = []
    missing = []
    invalid = []
    verified_count = 0
    succeeded_count = 0
    for item in required_actions:
        request = item["request"]
        identity = (
            expected_run_id, expected_task_id,
            request["action_id"], request["tool_call_id"],
        )
        call_events = calls.get(request["tool_call_id"], [])
        result_events = results.get(request["tool_call_id"], [])
        errors = []
        if len(call_events) != 1:
            errors.append("captured trace must contain exactly one Stripe tool_call")
        else:
            call = call_events[0]
            if call.get("tool") != item["tool_name"] or call.get("arguments") != item["tool_arguments"]:
                errors.append("captured Stripe tool name/arguments do not match the contract")
        if len(result_events) != 1 or result_events[0].get("ok") is not True:
            errors.append("captured Stripe tool result must occur exactly once and be successful")
        candidates = by_identity.get(identity, [])
        if not candidates:
            missing.append({"action_id": request["action_id"], "tool_call_id": request["tool_call_id"]})
            action_results.append({
                "action_id": request["action_id"], "tool_call_id": request["tool_call_id"],
                "status": "missing_receipt", "verified": False,
                "errors": errors + ["required Stripe refund receipt is missing"],
            })
            continue
        if len(candidates) != 1:
            errors.append("multiple Stripe receipts claim the same run/task/action/call identity")
            invalid.append({"action_id": request["action_id"], "tool_call_id": request["tool_call_id"], "errors": errors})
            action_results.append({
                "action_id": request["action_id"], "tool_call_id": request["tool_call_id"],
                "status": "duplicate_receipts", "verified": False, "errors": errors,
            })
            continue
        binding = trusted_resource_bindings.get(request["resource_id"])
        if binding is None:
            errors.append("trusted Stripe resource binding is missing")
            verification = {"verified": False, "execution_assured": False, "errors": errors}
        else:
            verification = verify_stripe_refund_action_receipt(
                candidates[0],
                expected_request=request,
                expected_policy=expected_policy,
                expected_api_key_mode=expected_api_key_mode,
                expected_resource_binding=binding,
                trusted_issuer_public_keys=trusted_issuer_public_keys,
                trusted_source_systems=trusted_source_systems,
            )
            if verification.get("verified") is not True:
                errors.extend(verification.get("errors", ["Stripe receipt verification failed"]))
        if errors:
            invalid.append({"action_id": request["action_id"], "tool_call_id": request["tool_call_id"], "errors": errors})
            action_results.append({
                "action_id": request["action_id"], "tool_call_id": request["tool_call_id"],
                "status": "invalid", "verified": False, "errors": errors,
            })
            continue
        verified_count += 1
        succeeded = verification.get("execution_assured") is True
        if succeeded:
            succeeded_count += 1
        action_results.append({
            "action_id": request["action_id"],
            "tool_call_id": request["tool_call_id"],
            "status": "verified" if succeeded else "provider_not_succeeded",
            "verified": True,
            "execution_assured": succeeded,
            "provider_outcome": verification.get("provider_outcome"),
            "refund_id": verification.get("refund_id"),
            "errors": [],
        })

    if invalid or unclaimed:
        status = "invalid"
    elif missing:
        status = "partial" if verified_count else "missing"
    elif succeeded_count == len(required_actions):
        status = "complete"
    else:
        status = "provider_not_succeeded"
    execution_assured = bool(
        strict_success is True and status == "complete" and verified_count == len(required_actions)
    )
    return {
        "schema": "ghostcap.stripe-action-receipt-assurance.v1",
        "status": status,
        "required_action_count": len(required_actions),
        "verified_action_count": verified_count,
        "succeeded_action_count": succeeded_count,
        "missing_actions": missing,
        "invalid_actions": invalid,
        "unclaimed_receipt_count": unclaimed,
        "actions": action_results,
        "execution_assured": execution_assured,
        "task_strict_success": strict_success,
        "affects_strict_success": False,
    }
