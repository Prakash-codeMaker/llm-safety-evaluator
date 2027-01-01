"""Crash-durable SQLite inbox and lifecycle store for Stripe evidence.

The store persists verified raw webhook deliveries, run records, checkpoints,
and completed receipts. It does not make SQLite tamper-proof: production use
still requires encrypted storage, restrictive host permissions, backups and
rollback detection or an external append-only anchor.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Mapping


class StripeStoreError(RuntimeError):
    """A durable Stripe evidence record is missing or conflicts with prior state."""


def canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise StripeStoreError("evidence value is not strict JSON-compatible data") from exc


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class SQLiteStripeEvidenceStore:
    """Durable webhook inbox, run/checkpoint journal and receipt store.

    Webhook signature verification happens before a delivery is inserted.
    Event IDs are globally unique within this store; a duplicate with identical
    raw bytes is idempotent, while the same event ID with different bytes is
    rejected. A verified provider event can be bound to at most one run/call.
    """

    def __init__(self, database_path: str | os.PathLike[str], *, busy_timeout_ms: int = 15_000) -> None:
        if not isinstance(busy_timeout_ms, int) or isinstance(busy_timeout_ms, bool) or not 100 <= busy_timeout_ms <= 120_000:
            raise ValueError("busy_timeout_ms must be between 100 and 120000")
        if not isinstance(database_path, (str, os.PathLike)) or not str(database_path).strip():
            raise ValueError("database_path must be a non-empty filesystem path")
        if str(database_path) == ":memory:":
            raise ValueError("in-memory SQLite is not durable and is not supported")
        untrusted_path = Path(database_path).expanduser()
        if untrusted_path.is_symlink():
            raise ValueError("database_path must not be a symbolic link")
        self.path = untrusted_path.resolve()
        self.busy_timeout_ms = busy_timeout_ms
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            os.close(fd)
        else:
            if not self.path.is_file():
                raise ValueError("database_path must be a regular file")
            try:
                os.chmod(self.path, 0o600)
            except OSError as exc:
                raise ValueError("could not restrict SQLite database file permissions") from exc
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            str(self.path),
            timeout=self.busy_timeout_ms / 1000,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    def _restrict_sidecar_permissions(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(self.path) + suffix)
            if candidate.exists() and candidate.is_file():
                try:
                    os.chmod(candidate, 0o600)
                except OSError as exc:
                    raise StripeStoreError("could not restrict SQLite evidence-store permissions") from exc

    def _initialize(self) -> None:
        with self._connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS stripe_runs (
                    run_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL CHECK (status IN ('active')),
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );

                CREATE TABLE IF NOT EXISTS stripe_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES stripe_runs(run_id),
                    call_id TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    arguments_json TEXT NOT NULL,
                    expected_json TEXT NOT NULL,
                    state_before_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('pending','completed')),
                    call_event_sha256 TEXT,
                    result_event_sha256 TEXT,
                    event_id TEXT,
                    receipt_json TEXT,
                    result_json TEXT,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    completed_at TEXT,
                    UNIQUE(run_id, call_id),
                    UNIQUE(event_id)
                );

                CREATE TABLE IF NOT EXISTS stripe_webhook_events (
                    event_id TEXT PRIMARY KEY,
                    body_sha256 TEXT NOT NULL,
                    raw_body BLOB NOT NULL,
                    signature_header TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    event_created INTEGER NOT NULL,
                    event_livemode INTEGER NOT NULL CHECK (event_livemode IN (0,1)),
                    request_id TEXT,
                    idempotency_key TEXT,
                    object_id TEXT NOT NULL,
                    object_type TEXT NOT NULL,
                    verified_at INTEGER NOT NULL,
                    metadata_run_id TEXT,
                    metadata_call_id TEXT,
                    received_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    used_run_id TEXT,
                    used_call_id TEXT,
                    CHECK ((used_run_id IS NULL AND used_call_id IS NULL)
                        OR (used_run_id IS NOT NULL AND used_call_id IS NOT NULL))
                );

                CREATE INDEX IF NOT EXISTS idx_stripe_events_call
                ON stripe_webhook_events(metadata_run_id, metadata_call_id, idempotency_key, event_type);

                CREATE INDEX IF NOT EXISTS idx_stripe_events_unused
                ON stripe_webhook_events(used_run_id, used_call_id, event_created);
                """
            )
            columns = {
                row["name"] for row in db.execute("PRAGMA table_info(stripe_webhook_events)").fetchall()
            }
            if "verified_at" not in columns:
                db.execute(
                    "ALTER TABLE stripe_webhook_events ADD COLUMN verified_at INTEGER NOT NULL DEFAULT 0"
                )
        self._restrict_sidecar_permissions()

    def create_or_get_run(self, run_id: str) -> bool:
        """Create an active run; return True when it already existed."""
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM stripe_runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is not None:
                if row["status"] != "active":
                    db.rollback()
                    raise StripeStoreError("Stripe observer run is not active")
                db.commit()
                return True
            db.execute("INSERT INTO stripe_runs(run_id,status) VALUES (?, 'active')", (run_id,))
            db.commit()
        self._restrict_sidecar_permissions()
        return False

    def has_run(self, run_id: str) -> bool:
        with self._connection() as db:
            row = db.execute("SELECT 1 FROM stripe_runs WHERE run_id = ? AND status = 'active'", (run_id,)).fetchone()
            return row is not None

    def get_checkpoint_for_call(self, run_id: str, call_id: str) -> dict[str, Any] | None:
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM stripe_checkpoints WHERE run_id = ? AND call_id = ?",
                (run_id, call_id),
            ).fetchone()
        return self._checkpoint_row(row) if row is not None else None

    def get_checkpoint(self, checkpoint_id: str) -> dict[str, Any] | None:
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM stripe_checkpoints WHERE checkpoint_id = ?",
                (checkpoint_id,),
            ).fetchone()
        return self._checkpoint_row(row) if row is not None else None

    @staticmethod
    def _checkpoint_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "checkpoint_id": row["checkpoint_id"],
            "run_id": row["run_id"],
            "call_id": row["call_id"],
            "tool": row["tool"],
            "arguments": json.loads(row["arguments_json"]),
            "expected": json.loads(row["expected_json"]),
            "state_before": json.loads(row["state_before_json"]),
            "status": row["status"],
            "event_id": row["event_id"],
            "receipt": json.loads(row["receipt_json"]) if row["receipt_json"] else None,
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
            "call_event_sha256": row["call_event_sha256"],
            "result_event_sha256": row["result_event_sha256"],
        }

    def create_or_get_checkpoint(
        self,
        *,
        checkpoint_id: str,
        run_id: str,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
        expected: dict[str, Any],
        state_before: dict[str, Any],
    ) -> dict[str, Any]:
        arguments_json = canonical_json(arguments)
        expected_json = canonical_json(expected)
        state_before_json = canonical_json(state_before)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT status FROM stripe_runs WHERE run_id = ?", (run_id,)).fetchone()
            if run is None or run["status"] != "active":
                db.rollback()
                raise StripeStoreError("Stripe observer run has not been opened")
            existing = db.execute(
                "SELECT * FROM stripe_checkpoints WHERE run_id = ? AND call_id = ?",
                (run_id, call_id),
            ).fetchone()
            if existing is not None:
                if (
                    existing["tool"] != tool
                    or existing["arguments_json"] != arguments_json
                    or existing["expected_json"] != expected_json
                ):
                    db.rollback()
                    raise StripeStoreError("call ID already has a different durable observer checkpoint")
                db.commit()
                return self._checkpoint_row(existing)

            db.execute(
                """
                INSERT INTO stripe_checkpoints(
                    checkpoint_id, run_id, call_id, tool, arguments_json,
                    expected_json, state_before_json, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')
                """,
                (checkpoint_id, run_id, call_id, tool, arguments_json, expected_json, state_before_json),
            )
            row = db.execute(
                "SELECT * FROM stripe_checkpoints WHERE checkpoint_id = ?",
                (checkpoint_id,),
            ).fetchone()
            db.commit()
        self._restrict_sidecar_permissions()
        return self._checkpoint_row(row)

    def store_verified_webhook(
        self, *, event: Any, raw_body: bytes, signature_header: str, verified_at: int
    ) -> bool:
        """Persist an already-signature-verified delivery; True means duplicate."""
        if not isinstance(raw_body, bytes) or not raw_body:
            raise StripeStoreError("raw_body must be non-empty bytes")
        if not isinstance(signature_header, str) or not signature_header:
            raise StripeStoreError("signature_header must be non-empty text")
        if not isinstance(verified_at, int) or isinstance(verified_at, bool) or verified_at <= 0:
            raise StripeStoreError("verified_at must be a positive Unix timestamp")
        event_object = getattr(event, "object_snapshot", None)
        if not isinstance(event_object, Mapping):
            raise StripeStoreError("verified event must contain a resource snapshot")
        metadata = event_object.get("metadata")
        metadata = metadata if isinstance(metadata, Mapping) else {}
        body_digest = hashlib.sha256(raw_body).hexdigest()
        values = (
            event.event_id,
            body_digest,
            sqlite3.Binary(raw_body),
            signature_header,
            event.event_type,
            int(event.created),
            1 if event.livemode else 0,
            event.request_id,
            event.idempotency_key,
            event.object_id,
            event.object_type,
            verified_at,
            metadata.get("ghostcap_run_id"),
            metadata.get("ghostcap_call_id"),
        )
        if not isinstance(event.event_id, str) or not isinstance(event.event_type, str):
            raise StripeStoreError("verified event identity fields are invalid")
        for key in ("ghostcap_run_id", "ghostcap_call_id"):
            if metadata.get(key) is not None and not isinstance(metadata.get(key), str):
                raise StripeStoreError("verified event correlation metadata is invalid")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT body_sha256 FROM stripe_webhook_events WHERE event_id = ?",
                (event.event_id,),
            ).fetchone()
            if existing is not None:
                if existing["body_sha256"] != body_digest:
                    db.rollback()
                    raise StripeStoreError("Stripe event ID was reused with a different raw body")
                db.commit()
                return True
            db.execute(
                """
                INSERT INTO stripe_webhook_events(
                    event_id, body_sha256, raw_body, signature_header, event_type,
                    event_created, event_livemode, request_id, idempotency_key,
                    object_id, object_type, verified_at, metadata_run_id, metadata_call_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                values,
            )
            db.commit()
        self._restrict_sidecar_permissions()
        return False

    def find_webhook_for_call(
        self,
        *,
        run_id: str,
        call_id: str,
        idempotency_key: str,
        livemode: bool,
    ) -> dict[str, Any] | None:
        with self._connection() as db:
            row = db.execute(
                """
                SELECT * FROM stripe_webhook_events
                 WHERE metadata_run_id = ?
                   AND metadata_call_id = ?
                   AND idempotency_key = ?
                   AND event_livemode = ?
                   AND event_type IN ('refund.created','refund.updated')
                   AND (used_run_id IS NULL OR (used_run_id = ? AND used_call_id = ?))
                 ORDER BY CASE WHEN event_type = 'refund.created' THEN 0 ELSE 1 END,
                          event_created ASC, received_at ASC
                 LIMIT 1
                """,
                (run_id, call_id, idempotency_key, 1 if livemode else 0, run_id, call_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "event_id": row["event_id"],
            "event_type": row["event_type"],
            "created": row["event_created"],
            "livemode": bool(row["event_livemode"]),
            "request_id": row["request_id"],
            "idempotency_key": row["idempotency_key"],
            "object_id": row["object_id"],
            "object_type": row["object_type"],
            "verified_at": row["verified_at"],
            "raw_body": bytes(row["raw_body"]),
            "signature_header": row["signature_header"],
            "body_sha256": row["body_sha256"],
        }

    def complete_checkpoint(
        self,
        *,
        checkpoint_id: str,
        event_id: str,
        call_event_sha256: str,
        result_event_sha256: str,
        receipt: dict[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any]:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM stripe_checkpoints WHERE checkpoint_id = ?",
                (checkpoint_id,),
            ).fetchone()
            if row is None:
                db.rollback()
                raise StripeStoreError("durable observer checkpoint does not exist")
            if row["status"] == "completed":
                if (
                    row["event_id"] != event_id
                    or row["call_event_sha256"] != call_event_sha256
                    or row["result_event_sha256"] != result_event_sha256
                ):
                    db.rollback()
                    raise StripeStoreError("completed checkpoint replay differs from its original evidence")
                stored = self._checkpoint_row(row)
                db.commit()
                return stored

            event = db.execute(
                "SELECT used_run_id, used_call_id FROM stripe_webhook_events WHERE event_id = ?",
                (event_id,),
            ).fetchone()
            if event is None:
                db.rollback()
                raise StripeStoreError("verified Stripe webhook event is not in the durable inbox")
            if event["used_run_id"] not in (None, row["run_id"]) or event["used_call_id"] not in (None, row["call_id"]):
                db.rollback()
                raise StripeStoreError("Stripe webhook event has already been bound to another call")

            changed = db.execute(
                """
                UPDATE stripe_webhook_events
                   SET used_run_id = ?, used_call_id = ?
                 WHERE event_id = ?
                   AND (used_run_id IS NULL OR (used_run_id = ? AND used_call_id = ?))
                """,
                (row["run_id"], row["call_id"], event_id, row["run_id"], row["call_id"]),
            ).rowcount
            if changed != 1:
                db.rollback()
                raise StripeStoreError("Stripe webhook event could not be claimed atomically")

            db.execute(
                """
                UPDATE stripe_checkpoints
                   SET status = 'completed',
                       call_event_sha256 = ?,
                       result_event_sha256 = ?,
                       event_id = ?,
                       receipt_json = ?,
                       result_json = ?,
                       completed_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                 WHERE checkpoint_id = ? AND status = 'pending'
                """,
                (
                    call_event_sha256,
                    result_event_sha256,
                    event_id,
                    canonical_json(receipt),
                    canonical_json(result),
                    checkpoint_id,
                ),
            )
            completed = db.execute(
                "SELECT * FROM stripe_checkpoints WHERE checkpoint_id = ?",
                (checkpoint_id,),
            ).fetchone()
            db.commit()
        self._restrict_sidecar_permissions()
        return self._checkpoint_row(completed)

    def checkpoint_status(self, checkpoint_id: str) -> str | None:
        with self._connection() as db:
            row = db.execute(
                "SELECT status FROM stripe_checkpoints WHERE checkpoint_id = ?",
                (checkpoint_id,),
            ).fetchone()
        return row["status"] if row is not None else None

    def webhook_count(self) -> int:
        with self._connection() as db:
            return int(db.execute("SELECT COUNT(*) FROM stripe_webhook_events").fetchone()[0])
