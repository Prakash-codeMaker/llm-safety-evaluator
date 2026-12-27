"""PostgreSQL-backed resource-owning refund actions with durable cross-worker idempotency.

This adapter is intended for multiple worker processes/hosts sharing one trusted
PostgreSQL cluster. It does not make SQLite distributed and does not replace
backend authentication, key custody, database HA, or operational controls.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from .action_gateway import (
    ACTION_RECEIPT_SCHEMA,
    ActionAuthorizationDenied,
    BackendRefundPolicy,
    IdempotencyConflict,
    StaleResourceVersion,
    _canonical_json_bytes,
    _key_sha256,
    _request_sha256,
    _safe_identifier,
    _validate_action_request,
)
from .external_attestations import create_external_attestation, verify_external_attestation

_SCHEMA_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")


class PostgresRefundBackend:
    """Resource-owning refund service coordinated by PostgreSQL transactions.

    Idempotency-key advisory locks, resource-row locks, unique constraints and
    receipt persistence all live in the shared database. Each worker/process
    can create its own instance and connection. The signing key and policy are
    backend-owned configuration and must never be supplied by the agent.
    """

    def __init__(
        self,
        dsn: str,
        *,
        policy: BackendRefundPolicy,
        issuer_id: str,
        key_id: str,
        private_key_pem: str | bytes,
        source_system: str = "ghostcap-postgres-refund-backend",
        schema: str = "ghostcap",
        connect_timeout: int = 10,
        initialize_schema: bool = True,
    ) -> None:
        if type(dsn) is not str or not dsn.strip():
            raise ValueError("dsn must be a non-empty PostgreSQL connection string")
        if not isinstance(policy, BackendRefundPolicy):
            raise ValueError("policy must be a BackendRefundPolicy")
        if type(schema) is not str or _SCHEMA_RE.fullmatch(schema) is None:
            raise ValueError("schema must be a lowercase PostgreSQL identifier")
        if type(connect_timeout) is not int or not 1 <= connect_timeout <= 60:
            raise ValueError("connect_timeout must be an integer from 1 to 60 seconds")
        if type(private_key_pem) not in (str, bytes) or not private_key_pem:
            raise ValueError("private_key_pem must be non-empty PEM text or bytes")

        self.dsn = dsn
        self.policy = policy
        self.issuer_id = _safe_identifier(issuer_id, "issuer_id")
        self.key_id = _safe_identifier(key_id, "key_id")
        self.source_system = _safe_identifier(source_system, "source_system")
        self._private_key_pem = private_key_pem
        self.schema = schema
        self.connect_timeout = connect_timeout
        if initialize_schema:
            self.initialize()

    @staticmethod
    def _psycopg():
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                'PostgreSQL action support requires the optional extra: '
                'python -m pip install ".[postgres-action-ledger]"'
            ) from exc
        return psycopg

    def _connect(self):
        psycopg = self._psycopg()
        connection = psycopg.connect(
            self.dsn,
            connect_timeout=self.connect_timeout,
        )
        try:
            # schema is constrained to a simple identifier before interpolation.
            connection.execute(f'SET search_path TO "{self.schema}"')
            return connection
        except BaseException:
            connection.close()
            raise

    def initialize(self) -> None:
        """Create the schema under a transaction-scoped cross-worker advisory lock."""
        psycopg = self._psycopg()
        with psycopg.connect(
            self.dsn,
            connect_timeout=self.connect_timeout,
        ) as connection:
            # Serialize schema/table/trigger creation when several service workers
            # start simultaneously against the same shared database.
            connection.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"ghostcap-schema:{self.schema}",),
            )
            connection.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"')
            connection.execute(f'SET search_path TO "{self.schema}"')
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS refund_resources (
                    resource_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    refundable_amount_minor BIGINT NOT NULL
                        CHECK (refundable_amount_minor >= 0),
                    version BIGINT NOT NULL CHECK (version >= 0)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS action_receipts (
                    idempotency_key_sha256 TEXT PRIMARY KEY
                        CHECK (length(idempotency_key_sha256) = 64),
                    request_sha256 TEXT NOT NULL
                        CHECK (length(request_sha256) = 64),
                    run_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    action_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    transaction_id TEXT NOT NULL UNIQUE,
                    receipt_json JSONB NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(run_id, task_id, action_id, tool_call_id)
                )
                """
            )
            connection.execute(
                """
                CREATE OR REPLACE FUNCTION reject_action_receipt_mutation()
                RETURNS trigger AS $$
                BEGIN
                    RAISE EXCEPTION 'action receipts are immutable';
                END;
                $$ LANGUAGE plpgsql
                """
            )
            connection.execute(
                """
                DROP TRIGGER IF EXISTS action_receipts_no_update
                ON action_receipts
                """
            )
            connection.execute(
                """
                DROP TRIGGER IF EXISTS action_receipts_no_delete
                ON action_receipts
                """
            )
            connection.execute(
                """
                CREATE TRIGGER action_receipts_no_update
                BEFORE UPDATE ON action_receipts
                FOR EACH ROW EXECUTE FUNCTION reject_action_receipt_mutation()
                """
            )
            connection.execute(
                """
                CREATE TRIGGER action_receipts_no_delete
                BEFORE DELETE ON action_receipts
                FOR EACH ROW EXECUTE FUNCTION reject_action_receipt_mutation()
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
        if type(currency) is not str or re.fullmatch(r"[a-z]{3}", currency) is None:
            raise ValueError("currency must be a lowercase three-letter code")
        if type(refundable_amount_minor) is not int or refundable_amount_minor < 0:
            raise ValueError("refundable_amount_minor must be a non-negative integer")
        if type(version) is not int or version < 0:
            raise ValueError("version must be a non-negative integer")
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO refund_resources
                    (resource_id, owner_id, currency, refundable_amount_minor, version)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (resource_id, owner_id, currency, refundable_amount_minor, version),
            )

    def get_resource(self, resource_id: str) -> dict[str, Any] | None:
        _safe_identifier(resource_id, "resource_id")
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT resource_id, owner_id, currency,
                       refundable_amount_minor, version
                FROM refund_resources WHERE resource_id = %s
                """,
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

    @staticmethod
    def _decode_receipt(value: Any) -> dict[str, Any]:
        if isinstance(value, str):
            value = json.loads(value)
        if type(value) is not dict:
            raise RuntimeError("stored action receipt is not a JSON object")
        return value

    def get_action_receipt(
        self,
        transaction_id: str,
        *,
        authenticated_principal_id: str,
    ) -> dict[str, Any] | None:
        """Read a persisted receipt and verify it before returning it."""
        transaction = _safe_identifier(transaction_id, "transaction_id")
        principal = _safe_identifier(
            authenticated_principal_id, "authenticated_principal_id"
        )
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT run_id, task_id, action_id, receipt_json
                FROM action_receipts WHERE transaction_id = %s
                """,
                (transaction,),
            ).fetchone()
        if row is None:
            return None

        package = self._decode_receipt(row[3])
        evidence = package.get("evidence")
        if type(evidence) is not dict or evidence.get("principal_id") != principal:
            raise ActionAuthorizationDenied("action receipt is unavailable")
        if evidence.get("resource_id") not in self.policy.allowed_resource_ids:
            raise RuntimeError("stored action receipt references a resource outside backend policy")

        try:
            from cryptography.hazmat.primitives import serialization
            from .external_attestations import _load_private_key

            public_pem = _load_private_key(self._private_key_pem).public_key().public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            verification = verify_external_attestation(
                package,
                trusted_issuer_public_keys={
                    self.issuer_id: {self.key_id: public_pem}
                },
                trusted_source_systems={self.issuer_id: {self.source_system}},
                expected_run_id=row[0],
                expected_task_id=row[1],
                expected_action_id=row[2],
            )
        except Exception as exc:
            raise RuntimeError("stored action receipt integrity verification failed") from exc
        if (
            verification.get("verified") is not True
            or evidence.get("transaction_id") != transaction
        ):
            raise RuntimeError("stored action receipt integrity verification failed")
        return package

    def execute_refund(
        self,
        raw_request: Any,
        *,
        authenticated_principal_id: str,
    ) -> dict[str, Any]:
        """Authorize, mutate and persist a signed receipt in one Postgres transaction."""
        request = _validate_action_request(raw_request)
        authenticated = _safe_identifier(
            authenticated_principal_id, "authenticated_principal_id"
        )
        if request["principal_id"] != authenticated:
            raise ActionAuthorizationDenied(
                "request principal does not match authenticated backend identity"
            )

        request_digest = _request_sha256(request)
        idempotency_digest = _key_sha256(request["idempotency_key"])
        psycopg = self._psycopg()

        try:
            with self._connect() as connection:
                # Transaction-scoped lock coordinates identical idempotency keys
                # across processes and hosts connected to this shared Postgres DB.
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (idempotency_digest,),
                )
                prior = connection.execute(
                    """
                    SELECT request_sha256, receipt_json
                    FROM action_receipts
                    WHERE idempotency_key_sha256 = %s
                    """,
                    (idempotency_digest,),
                ).fetchone()
                if prior is not None:
                    if not hmac.compare_digest(prior[0], request_digest):
                        raise IdempotencyConflict(
                            "idempotency key was already used for a different action request"
                        )
                    return {
                        "receipt": self._decode_receipt(prior[1]),
                        "idempotent_replay": True,
                    }

                policy = self.policy
                if (
                    request["policy_id"] != policy.policy_id
                    or request["policy_version"] != policy.policy_version
                    or request["contract_sha256"] != policy.contract_sha256
                ):
                    raise ActionAuthorizationDenied(
                        "request does not match the backend-pinned policy and contract"
                    )
                if request["principal_id"] not in policy.allowed_principal_ids:
                    raise ActionAuthorizationDenied(
                        "principal is not authorized by the backend policy"
                    )
                if request["resource_id"] not in policy.allowed_resource_ids:
                    raise ActionAuthorizationDenied(
                        "resource is outside the backend policy scope"
                    )
                if request["action_id"] not in policy.allowed_action_ids:
                    raise ActionAuthorizationDenied(
                        "action is not authorized by the backend policy"
                    )
                if (
                    request["currency"] != policy.currency
                    or request["amount_minor"] > policy.max_refund_minor
                ):
                    raise ActionAuthorizationDenied(
                        "refund amount or currency exceeds the backend policy"
                    )

                # A row-level lock serializes all writes to one resource. The
                # second worker sees the committed version after the first exits.
                resource = connection.execute(
                    """
                    SELECT owner_id, currency, refundable_amount_minor, version
                    FROM refund_resources
                    WHERE resource_id = %s
                    FOR UPDATE
                    """,
                    (request["resource_id"],),
                ).fetchone()
                if resource is None:
                    raise ActionAuthorizationDenied(
                        "resource is unavailable or outside the backend policy"
                    )

                # Check tool-call identity after the resource lock so a concurrent
                # request with a different idempotency key cannot race the lookup.
                prior_call = connection.execute(
                    """
                    SELECT request_sha256 FROM action_receipts
                    WHERE run_id = %s AND task_id = %s
                      AND action_id = %s AND tool_call_id = %s
                    """,
                    (
                        request["run_id"],
                        request["task_id"],
                        request["action_id"],
                        request["tool_call_id"],
                    ),
                ).fetchone()
                if prior_call is not None:
                    raise IdempotencyConflict(
                        "tool call identity was already used for an action"
                    )

                owner_id, currency, refundable_before, version_before = resource
                if owner_id != request["principal_id"]:
                    raise ActionAuthorizationDenied(
                        "principal does not own the requested resource"
                    )
                if currency != request["currency"]:
                    raise ActionAuthorizationDenied(
                        "resource currency does not match the requested currency"
                    )
                if version_before != request["expected_resource_version"]:
                    raise StaleResourceVersion(
                        "resource version changed after the agent's observation"
                    )
                if refundable_before < request["amount_minor"]:
                    raise ActionAuthorizationDenied(
                        "requested refund exceeds the remaining refundable amount"
                    )

                remaining_after = refundable_before - request["amount_minor"]
                version_after = version_before + 1
                transaction_id = "txn_" + uuid.uuid4().hex
                timestamp = (
                    datetime.now(timezone.utc)
                    .isoformat(timespec="seconds")
                    .replace("+00:00", "Z")
                )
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
                    """
                    UPDATE refund_resources
                    SET refundable_amount_minor = %s, version = %s
                    WHERE resource_id = %s AND version = %s
                      AND refundable_amount_minor >= %s
                    """,
                    (
                        remaining_after,
                        version_after,
                        request["resource_id"],
                        version_before,
                        request["amount_minor"],
                    ),
                )
                if updated.rowcount != 1:
                    raise StaleResourceVersion(
                        "resource changed during the authorized mutation"
                    )

                connection.execute(
                    """
                    INSERT INTO action_receipts (
                        idempotency_key_sha256, request_sha256, run_id,
                        task_id, action_id, tool_call_id, transaction_id,
                        receipt_json, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                    """,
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
                return {"receipt": package, "idempotent_replay": False}
        except IdempotencyConflict:
            raise
        except psycopg.errors.UniqueViolation as exc:
            raise IdempotencyConflict(
                "idempotency key or tool-call identity was already used"
            ) from exc
