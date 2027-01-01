"""Transactional outbox and provider reconciliation for external GHOSTCAP effects.

The outbox row is written through SQLiteEffectTransaction in the same commit as
the local business mutation. A separate worker performs provider calls outside
that transaction using a stable provider idempotency key. Ambiguous outcomes
never become blind retries: they move to NEEDS_RECONCILIATION and require a
provider lookup before another submission is allowed.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from .context_attestation import canonical_json
from .sqlite_effect_store import SQLiteEffectIdentity, SQLiteEffectTransaction


OUTBOX_SCHEMA_VERSION = 1
OUTBOX_STATES = {
    "PENDING",
    "IN_FLIGHT",
    "NEEDS_RECONCILIATION",
    "RECONCILING",
    "SUCCEEDED",
    "FAILED",
}

SQLITE_EXTERNAL_EFFECT_OUTBOX_DDL = """
CREATE TABLE IF NOT EXISTS ghostcap_external_effect_outbox (
    outbox_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    call_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    provider TEXT NOT NULL,
    operation TEXT NOT NULL,
    idempotency_key_sha256 TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'PENDING', 'IN_FLIGHT', 'NEEDS_RECONCILIATION',
        'RECONCILING', 'SUCCEEDED', 'FAILED'
    )),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    lease_owner TEXT,
    lease_until REAL,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    provider_reference TEXT,
    provider_response_json TEXT,
    last_error_code TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (tenant_id, provider, idempotency_key_sha256)
);
CREATE INDEX IF NOT EXISTS ghostcap_outbox_dispatch_idx
ON ghostcap_external_effect_outbox(status, next_attempt_at, lease_until, created_at);
CREATE INDEX IF NOT EXISTS ghostcap_outbox_provider_reconcile_idx
ON ghostcap_external_effect_outbox(provider, status, next_attempt_at, created_at);
"""


class ExternalEffectOutboxError(RuntimeError):
    """Outbox persistence, state transition or provider contract error."""


class ExternalEffectOutboxConflict(ExternalEffectOutboxError):
    """The outbox idempotency key was reused for a different business request."""


class ExternalEffectOutboxStateConflict(ExternalEffectOutboxError):
    """A worker attempted an invalid or stale outbox state transition."""


class ProviderRetryableError(RuntimeError):
    """The provider confirmed the request was not accepted and may be retried."""


class ProviderPermanentError(RuntimeError):
    """The provider confirmed the request failed permanently without an effect."""


class AmbiguousProviderOutcome(RuntimeError):
    """The request may have reached the provider; reconciliation is mandatory."""


@dataclass(frozen=True)
class ProviderExecutionResult:
    provider_reference: str
    response: dict[str, Any]
    # Provider acceptance is not necessarily business completion. In
    # particular, an asynchronous refund may be pending for days.
    status: str = "SUCCEEDED"


@dataclass(frozen=True)
class ProviderLookupResult:
    """Provider-side lookup result for the stable idempotency key.

    status is SUCCEEDED, FAILED, NOT_FOUND, PENDING or UNKNOWN. UNKNOWN is not
    interpreted as permission to retry; only a confirmed NOT_FOUND can be
    returned to PENDING for another attempt with the same idempotency key.
    FAILED is a terminal provider-confirmed failure of the external operation.
    """

    status: str
    provider_reference: str | None = None
    response: dict[str, Any] | None = None


@dataclass(frozen=True)
class ExternalEffectOutboxRecord:
    outbox_id: str
    tenant_id: str
    run_id: str
    principal_id: str
    call_id: str
    tool: str
    provider: str
    operation: str
    payload: dict[str, Any]
    payload_sha256: str
    status: str
    attempt_count: int
    provider_reference: str | None
    provider_response: dict[str, Any] | None
    last_error_code: str | None


class ExternalEffectProvider(Protocol):
    """Provider integration contract; implementations must honor idempotency."""

    def execute(
        self,
        *,
        operation: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> ProviderExecutionResult:
        """Submit once using provider-native idempotency."""

    def lookup_by_idempotency_key(
        self,
        *,
        operation: str,
        idempotency_key: str,
        payload: dict[str, Any],
    ) -> ProviderLookupResult:
        """Reconcile an ambiguous submission by its exact provider key and payload."""


def install_external_effect_outbox_schema(connection: sqlite3.Connection) -> None:
    """Install the outbox tables/indexes as an operator-controlled migration."""
    if not isinstance(connection, sqlite3.Connection):
        raise TypeError("connection must be sqlite3.Connection")
    if connection.in_transaction:
        raise ValueError("outbox schema migration must run outside an active transaction")
    connection.executescript(SQLITE_EXTERNAL_EFFECT_OUTBOX_DDL)


def enqueue_external_effect(
    transaction: SQLiteEffectTransaction,
    *,
    identity: SQLiteEffectIdentity,
    call_id: str,
    tool: str,
    provider: str,
    operation: str,
    idempotency_key: str,
    payload: dict[str, Any],
) -> ExternalEffectOutboxRecord:
    """Insert an outbox row using the business effect's active SQLite transaction.

    The raw business idempotency key is not stored. The generated outbox_id is
    the provider idempotency key and remains stable for every retry/reconcile.
    """
    if not isinstance(transaction, SQLiteEffectTransaction):
        raise TypeError("transaction must be the active SQLiteEffectTransaction")
    if not isinstance(identity, SQLiteEffectIdentity):
        raise TypeError("identity must be host-authenticated SQLiteEffectIdentity")
    for name, value in (
        ("call_id", call_id),
        ("tool", tool),
        ("provider", provider),
        ("operation", operation),
        ("idempotency_key", idempotency_key),
    ):
        if type(value) is not str or not value.strip() or value != value.strip() or len(value) > 256:
            raise ValueError(f"{name} must be a non-empty normalized string of at most 256 characters")
    if type(payload) is not dict:
        raise ValueError("external provider payload must be a JSON object")
    payload_bytes = canonical_json(payload)
    if len(payload_bytes) > 64 * 1024:
        raise ValueError("external provider payload exceeds the 64 KiB outbox limit")
    payload_copy = json.loads(payload_bytes.decode("utf-8"))
    payload_sha256 = hashlib.sha256(payload_bytes).hexdigest()
    idempotency_sha256 = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
    now = time.time()
    outbox_id = uuid.uuid4().hex

    transaction.execute(
        """
        INSERT OR IGNORE INTO ghostcap_external_effect_outbox (
            outbox_id, tenant_id, run_id, principal_id, call_id, tool,
            provider, operation, idempotency_key_sha256, payload_json,
            payload_sha256, status, next_attempt_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
        """,
        (
            outbox_id,
            identity.tenant_id,
            identity.run_id,
            identity.principal_id,
            call_id,
            tool,
            provider,
            operation,
            idempotency_sha256,
            payload_bytes.decode("utf-8"),
            payload_sha256,
            now,
            now,
            now,
        ),
    )
    row = transaction.execute(
        """
        SELECT outbox_id, tenant_id, run_id, principal_id, call_id, tool,
               provider, operation, idempotency_key_sha256, payload_json,
               payload_sha256, status, attempt_count, provider_reference,
               provider_response_json, last_error_code
          FROM ghostcap_external_effect_outbox
         WHERE tenant_id = ? AND provider = ? AND idempotency_key_sha256 = ?
        """,
        (identity.tenant_id, provider, idempotency_sha256),
    ).fetchone()
    if row is None:
        raise ExternalEffectOutboxError("outbox row could not be read after insertion")
    if (
        row[3] != identity.principal_id
        or row[5] != tool
        or row[6] != provider
        or row[7] != operation
        or row[10] != payload_sha256
    ):
        raise ExternalEffectOutboxConflict("business idempotency key is bound to a different external effect")
    return _record_from_row(row)


def _record_from_row(row: Any) -> ExternalEffectOutboxRecord:
    try:
        payload = json.loads(row[9])
        response = None if row[14] is None else json.loads(row[14])
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ExternalEffectOutboxError("stored outbox JSON could not be decoded") from exc
    return ExternalEffectOutboxRecord(
        outbox_id=row[0],
        tenant_id=row[1],
        run_id=row[2],
        principal_id=row[3],
        call_id=row[4],
        tool=row[5],
        provider=row[6],
        operation=row[7],
        payload=payload,
        payload_sha256=row[10],
        status=row[11],
        attempt_count=row[12],
        provider_reference=row[13],
        provider_response=response,
        last_error_code=row[15],
    )


class SQLiteExternalEffectOutbox:
    """Separate worker-side state machine for dispatch and reconciliation."""

    def __init__(self, database_path: str, *, busy_timeout_seconds: float = 10.0):
        if type(database_path) is not str or not database_path or len(database_path) > 4096:
            raise ValueError("database_path must be a bounded path string")
        if type(busy_timeout_seconds) not in (int, float) or not 0 < busy_timeout_seconds <= 60:
            raise ValueError("busy_timeout_seconds must be >0 and <=60")
        self.database_path = database_path
        self.busy_timeout_seconds = float(busy_timeout_seconds)

    @staticmethod
    def install_schema(connection: sqlite3.Connection) -> None:
        install_external_effect_outbox_schema(connection)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path,
            timeout=self.busy_timeout_seconds,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_seconds * 1000)}")
        return connection

    @staticmethod
    def _decode(sqlite_row: sqlite3.Row) -> ExternalEffectOutboxRecord:
        return _record_from_row(tuple(sqlite_row))

    def _claim(
        self,
        *,
        worker_id: str,
        limit: int,
        lease_seconds: float,
        statuses: tuple[str, ...],
    ) -> list[ExternalEffectOutboxRecord]:
        if type(worker_id) is not str or not worker_id.strip() or len(worker_id) > 128:
            raise ValueError("worker_id must be a non-empty bounded string")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        if type(lease_seconds) not in (int, float) or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        if not statuses or any(value not in OUTBOX_STATES for value in statuses):
            raise ValueError("claim statuses contain an unsupported state")
        now = time.time()
        lease_until = now + float(lease_seconds)
        status_placeholders = ",".join("?" for _ in statuses)
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                f"""
                SELECT outbox_id
                  FROM ghostcap_external_effect_outbox
                 WHERE status IN ({status_placeholders})
                   AND next_attempt_at <= ?
                   AND (lease_until IS NULL OR lease_until <= ?)
                 ORDER BY created_at, outbox_id
                 LIMIT ?
                """,
                (*statuses, now, now, limit),
            ).fetchall()
            claimed = []
            for row in rows:
                outbox_id = row[0]
                updated = connection.execute(
                    f"""
                    UPDATE ghostcap_external_effect_outbox
                       SET status = ?,
                           lease_owner = ?,
                           lease_until = ?,
                           attempt_count = attempt_count + ?,
                           updated_at = ?
                     WHERE outbox_id = ?
                       AND status IN ({status_placeholders})
                       AND (lease_until IS NULL OR lease_until <= ?)
                    """,
                    (
                        "IN_FLIGHT" if "PENDING" in statuses or "IN_FLIGHT" in statuses else "RECONCILING",
                        worker_id,
                        lease_until,
                        1 if "PENDING" in statuses or "IN_FLIGHT" in statuses else 0,
                        now,
                        outbox_id,
                        *statuses,
                        now,
                    ),
                )
                if updated.rowcount == 1:
                    current = connection.execute(
                        """
                        SELECT outbox_id, tenant_id, run_id, principal_id, call_id, tool,
                               provider, operation, idempotency_key_sha256, payload_json,
                               payload_sha256, status, attempt_count, provider_reference,
                               provider_response_json, last_error_code
                          FROM ghostcap_external_effect_outbox
                         WHERE outbox_id = ?
                        """,
                        (outbox_id,),
                    ).fetchone()
                    claimed.append(self._decode(current))
            connection.commit()
            return claimed
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    def claim_pending_batch(
        self,
        *,
        worker_id: str,
        limit: int = 10,
        lease_seconds: float = 60,
    ) -> list[ExternalEffectOutboxRecord]:
        """Claim PENDING work and expired IN_FLIGHT leases.

        Re-dispatch after a worker crash is safe only because the same stable
        provider idempotency key is reused on every execution attempt.
        """
        return self._claim(
            worker_id=worker_id,
            limit=limit,
            lease_seconds=lease_seconds,
            statuses=("PENDING", "IN_FLIGHT"),
        )

    def claim_reconciliation_batch(
        self,
        *,
        worker_id: str,
        limit: int = 10,
        lease_seconds: float = 60,
    ) -> list[ExternalEffectOutboxRecord]:
        return self._claim(
            worker_id=worker_id,
            limit=limit,
            lease_seconds=lease_seconds,
            statuses=("NEEDS_RECONCILIATION", "RECONCILING"),
        )

    def _transition(
        self,
        *,
        outbox_id: str,
        worker_id: str,
        expected_status: str,
        new_status: str,
        provider_reference: str | None = None,
        provider_response: dict[str, Any] | None = None,
        error_code: str | None = None,
        next_attempt_at: float = 0,
    ) -> None:
        if new_status not in OUTBOX_STATES:
            raise ValueError("unsupported outbox state")
        if type(outbox_id) is not str or not outbox_id:
            raise ValueError("outbox_id is invalid")
        if type(worker_id) is not str or not worker_id:
            raise ValueError("worker_id is invalid")
        if provider_reference is not None and (
            type(provider_reference) is not str or not provider_reference or len(provider_reference) > 512
        ):
            raise ValueError("provider_reference is invalid")
        response_json = None
        if provider_response is not None:
            if type(provider_response) is not dict:
                raise ValueError("provider_response must be an object")
            encoded = canonical_json(provider_response)
            if len(encoded) > 64 * 1024:
                raise ValueError("provider_response exceeds 64 KiB")
            response_json = encoded.decode("utf-8")
        if error_code is not None and (
            type(error_code) is not str or not error_code or len(error_code) > 128
        ):
            raise ValueError("error_code must be a bounded non-empty code")
        now = time.time()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            updated = connection.execute(
                """
                UPDATE ghostcap_external_effect_outbox
                   SET status = ?,
                       lease_owner = NULL,
                       lease_until = NULL,
                       next_attempt_at = ?,
                       provider_reference = COALESCE(?, provider_reference),
                       provider_response_json = COALESCE(?, provider_response_json),
                       last_error_code = ?,
                       updated_at = ?
                 WHERE outbox_id = ?
                   AND status = ?
                   AND lease_owner = ?
                """,
                (
                    new_status,
                    next_attempt_at,
                    provider_reference,
                    response_json,
                    error_code,
                    now,
                    outbox_id,
                    expected_status,
                    worker_id,
                ),
            )
            if updated.rowcount != 1:
                raise ExternalEffectOutboxStateConflict(
                    "outbox row is no longer leased by this worker or is in a different state"
                )
            connection.commit()
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    def mark_succeeded(
        self, *, record: ExternalEffectOutboxRecord, worker_id: str,
        provider_reference: str, provider_response: dict[str, Any],
        expected_status: str = "IN_FLIGHT",
    ) -> None:
        self._transition(
            outbox_id=record.outbox_id,
            worker_id=worker_id,
            expected_status=expected_status,
            new_status="SUCCEEDED",
            provider_reference=provider_reference,
            provider_response=provider_response,
        )

    def mark_needs_reconciliation(
        self, *, record: ExternalEffectOutboxRecord, worker_id: str,
        error_code: str, delay_seconds: float = 5,
        expected_status: str = "IN_FLIGHT",
    ) -> None:
        if type(delay_seconds) not in (int, float) or not 0 <= delay_seconds <= 86400:
            raise ValueError("delay_seconds must be between 0 and 86400")
        self._transition(
            outbox_id=record.outbox_id,
            worker_id=worker_id,
            expected_status=expected_status,
            new_status="NEEDS_RECONCILIATION",
            error_code=error_code,
            next_attempt_at=time.time() + float(delay_seconds),
        )

    def mark_retryable(
        self, *, record: ExternalEffectOutboxRecord, worker_id: str,
        error_code: str, delay_seconds: float = 5,
    ) -> None:
        if type(delay_seconds) not in (int, float) or not 0 <= delay_seconds <= 86400:
            raise ValueError("delay_seconds must be between 0 and 86400")
        self._transition(
            outbox_id=record.outbox_id,
            worker_id=worker_id,
            expected_status="IN_FLIGHT",
            new_status="PENDING",
            error_code=error_code,
            next_attempt_at=time.time() + float(delay_seconds),
        )

    def mark_failed(
        self, *, record: ExternalEffectOutboxRecord, worker_id: str,
        error_code: str, expected_status: str = "IN_FLIGHT",
    ) -> None:
        if expected_status not in {"IN_FLIGHT", "RECONCILING"}:
            raise ValueError("failed transition must originate from IN_FLIGHT or RECONCILING")
        self._transition(
            outbox_id=record.outbox_id,
            worker_id=worker_id,
            expected_status=expected_status,
            new_status="FAILED",
            error_code=error_code,
        )

    def list_records(self, *, status: str | None = None, limit: int = 100) -> list[ExternalEffectOutboxRecord]:
        if status is not None and status not in OUTBOX_STATES:
            raise ValueError("unsupported outbox status")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        connection = self._connect()
        try:
            if status is None:
                rows = connection.execute(
                    """
                    SELECT outbox_id, tenant_id, run_id, principal_id, call_id, tool,
                           provider, operation, idempotency_key_sha256, payload_json,
                           payload_sha256, status, attempt_count, provider_reference,
                           provider_response_json, last_error_code
                      FROM ghostcap_external_effect_outbox
                     ORDER BY created_at DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT outbox_id, tenant_id, run_id, principal_id, call_id, tool,
                           provider, operation, idempotency_key_sha256, payload_json,
                           payload_sha256, status, attempt_count, provider_reference,
                           provider_response_json, last_error_code
                      FROM ghostcap_external_effect_outbox
                     WHERE status = ?
                     ORDER BY created_at DESC LIMIT ?
                    """,
                    (status, limit),
                ).fetchall()
            return [self._decode(row) for row in rows]
        finally:
            connection.close()


class ExternalEffectWorker:
    """One-shot dispatcher/reconciler; scheduling belongs to the operator."""

    def __init__(
        self,
        *,
        outbox: SQLiteExternalEffectOutbox,
        worker_id: str,
        providers: Mapping[str, ExternalEffectProvider],
        retry_delay_seconds: float = 5,
        reconciliation_delay_seconds: float = 10,
    ) -> None:
        if not isinstance(outbox, SQLiteExternalEffectOutbox):
            raise TypeError("outbox must be SQLiteExternalEffectOutbox")
        if type(worker_id) is not str or not worker_id.strip() or len(worker_id) > 128:
            raise ValueError("worker_id is invalid")
        if not isinstance(providers, Mapping) or any(
            type(name) is not str or not callable(getattr(provider, "execute", None))
            or not callable(getattr(provider, "lookup_by_idempotency_key", None))
            for name, provider in providers.items()
        ):
            raise TypeError("providers must map names to execute/reconcile provider adapters")
        if type(retry_delay_seconds) not in (int, float) or not 0 <= retry_delay_seconds <= 86400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400")
        if type(reconciliation_delay_seconds) not in (int, float) or not 0 <= reconciliation_delay_seconds <= 86400:
            raise ValueError("reconciliation_delay_seconds must be between 0 and 86400")
        self.outbox = outbox
        self.worker_id = worker_id
        self.providers = dict(providers)
        self.retry_delay_seconds = float(retry_delay_seconds)
        self.reconciliation_delay_seconds = float(reconciliation_delay_seconds)

    def dispatch_batch(self, *, limit: int = 10, lease_seconds: float = 60) -> dict[str, int]:
        records = self.outbox.claim_pending_batch(
            worker_id=self.worker_id,
            limit=limit,
            lease_seconds=lease_seconds,
        )
        counts = {"claimed": len(records), "succeeded": 0, "retryable": 0, "ambiguous": 0, "failed": 0}
        for record in records:
            provider = self.providers.get(record.provider)
            if provider is None:
                self.outbox.mark_retryable(
                    record=record,
                    worker_id=self.worker_id,
                    error_code="provider_adapter_unavailable",
                    delay_seconds=self.retry_delay_seconds,
                )
                counts["retryable"] += 1
                continue
            try:
                outcome = provider.execute(
                    operation=record.operation,
                    payload=record.payload,
                    idempotency_key=record.outbox_id,
                )
                if (
                    not isinstance(outcome, ProviderExecutionResult)
                    or outcome.status not in {"SUCCEEDED", "PENDING", "FAILED"}
                    or type(outcome.provider_reference) is not str
                    or not outcome.provider_reference
                    or type(outcome.response) is not dict
                ):
                    raise AmbiguousProviderOutcome("provider returned an unsupported response shape")
                if outcome.status == "SUCCEEDED":
                    self.outbox.mark_succeeded(
                        record=record,
                        worker_id=self.worker_id,
                        provider_reference=outcome.provider_reference,
                        provider_response=outcome.response,
                    )
                    counts["succeeded"] += 1
                elif outcome.status == "PENDING":
                    self.outbox.mark_needs_reconciliation(
                        record=record,
                        worker_id=self.worker_id,
                        error_code="provider_operation_pending",
                        delay_seconds=self.reconciliation_delay_seconds,
                    )
                    counts["ambiguous"] += 1
                else:
                    self.outbox.mark_failed(
                        record=record,
                        worker_id=self.worker_id,
                        error_code="provider_confirmed_failure",
                    )
                    counts["failed"] += 1
            except ExternalEffectOutboxStateConflict:
                # A separately verified webhook or another worker may have
                # finalized/reclaimed this row while provider I/O was in flight.
                # Never overwrite that newer terminal/lease state.
                continue
            except ProviderRetryableError:
                try:
                    self.outbox.mark_retryable(
                        record=record,
                        worker_id=self.worker_id,
                        error_code="provider_confirmed_not_accepted",
                        delay_seconds=self.retry_delay_seconds,
                    )
                except ExternalEffectOutboxStateConflict:
                    continue
                counts["retryable"] += 1
            except ProviderPermanentError:
                try:
                    self.outbox.mark_failed(
                        record=record,
                        worker_id=self.worker_id,
                        error_code="provider_permanent_failure",
                    )
                except ExternalEffectOutboxStateConflict:
                    continue
                counts["failed"] += 1
            except Exception:
                try:
                    self.outbox.mark_needs_reconciliation(
                        record=record,
                        worker_id=self.worker_id,
                        error_code="provider_outcome_ambiguous",
                        delay_seconds=self.reconciliation_delay_seconds,
                    )
                except ExternalEffectOutboxStateConflict:
                    continue
                counts["ambiguous"] += 1
        return counts

    def reconcile_batch(self, *, limit: int = 10, lease_seconds: float = 60) -> dict[str, int]:
        records = self.outbox.claim_reconciliation_batch(
            worker_id=self.worker_id,
            limit=limit,
            lease_seconds=lease_seconds,
        )
        counts = {"claimed": len(records), "succeeded": 0, "failed": 0, "requeued": 0, "still_ambiguous": 0}
        for record in records:
            provider = self.providers.get(record.provider)
            if provider is None:
                self.outbox.mark_needs_reconciliation(
                    record=record,
                    worker_id=self.worker_id,
                    error_code="provider_adapter_unavailable",
                    delay_seconds=self.reconciliation_delay_seconds,
                    expected_status="RECONCILING",
                )
                counts["still_ambiguous"] += 1
                continue
            try:
                lookup = provider.lookup_by_idempotency_key(
                    operation=record.operation,
                    idempotency_key=record.outbox_id,
                    payload=record.payload,
                )
                if not isinstance(lookup, ProviderLookupResult):
                    raise ValueError("provider returned an unsupported reconciliation response")
                if lookup.status == "SUCCEEDED":
                    if (
                        type(lookup.provider_reference) is not str
                        or not lookup.provider_reference
                        or type(lookup.response) is not dict
                    ):
                        raise ValueError("provider success lookup omitted the reference or response")
                    self.outbox.mark_succeeded(
                        record=record,
                        worker_id=self.worker_id,
                        provider_reference=lookup.provider_reference,
                        provider_response=lookup.response,
                        expected_status="RECONCILING",
                    )
                    counts["succeeded"] += 1
                elif lookup.status == "NOT_FOUND":
                    self.outbox._transition(
                        outbox_id=record.outbox_id,
                        worker_id=self.worker_id,
                        expected_status="RECONCILING",
                        new_status="PENDING",
                        error_code="provider_confirmed_idempotency_key_not_found",
                        next_attempt_at=time.time(),
                    )
                    counts["requeued"] += 1
                elif lookup.status == "FAILED":
                    if (
                        type(lookup.provider_reference) is not str
                        or not lookup.provider_reference
                        or type(lookup.response) is not dict
                    ):
                        raise ValueError("provider failed lookup omitted the reference or response")
                    self.outbox.mark_failed(
                        record=record,
                        worker_id=self.worker_id,
                        error_code="provider_confirmed_failure",
                        expected_status="RECONCILING",
                    )
                    counts["failed"] += 1
                elif lookup.status in {"PENDING", "UNKNOWN"}:
                    self.outbox.mark_needs_reconciliation(
                        record=record,
                        worker_id=self.worker_id,
                        error_code="provider_still_processing" if lookup.status == "PENDING" else "provider_lookup_unknown",
                        delay_seconds=self.reconciliation_delay_seconds,
                        expected_status="RECONCILING",
                    )
                    counts["still_ambiguous"] += 1
                else:
                    raise ValueError("provider lookup status is unsupported")
            except ExternalEffectOutboxStateConflict:
                # A verified webhook or another worker advanced the row while
                # this lookup was in flight; preserve the newer state.
                continue
            except Exception:
                try:
                    self.outbox.mark_needs_reconciliation(
                        record=record,
                        worker_id=self.worker_id,
                        error_code="provider_reconciliation_unavailable",
                        delay_seconds=self.reconciliation_delay_seconds,
                        expected_status="RECONCILING",
                    )
                except ExternalEffectOutboxStateConflict:
                    continue
                counts["still_ambiguous"] += 1
        return counts
