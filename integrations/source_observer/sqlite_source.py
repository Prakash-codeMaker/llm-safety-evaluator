"""SQLite source-of-record fixture with transactional, trigger-written audit events.

This is an executable integration reference, not a generic SQLite CDC product.
The audit rows are written by SQLite triggers in the same transaction as each
business-table mutation. A separate observer process opens the database read-only
and signs receipts only after the source transaction is committed and closed.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ghostcap_v06.source_effect_attestation_v10 import (
    canonical_sha256,
    source_dispatch_sha256,
)

SOURCE_SCHEMA_VERSION = "1.1.0"
SOURCE_SYSTEM_PREFIX = "ghostcap-sqlite-source:"
GENESIS_HASH = "0" * 64


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _normalize_sql(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip()).lower()


def sqlite_scope_manifest() -> dict[str, Any]:
    """Return the exact source surfaces observed by this fixture."""
    return {
        "schema_version": SOURCE_SCHEMA_VERSION,
        "source_system": "sqlite-trigger-audit-reference",
        "tables": {
            "orders": {
                "primary_key": "id",
                "fields": ["id", "status", "amount_minor", "currency"],
                "operations": ["INSERT", "UPDATE", "DELETE"],
                "observation": "same-transaction SQLite AFTER triggers",
            }
        },
        "audit_table": "ghostcap_source_effect_events",
        "transaction_table": "ghostcap_source_transactions",
        "correlation": ["run_id", "run_nonce", "call_id", "source_transaction_id"],
        "trigger_names": sorted(_trigger_sql().keys()),
        "coverage_limit": "orders table in this SQLite database only",
    }


def sqlite_scope_manifest_sha256() -> str:
    return canonical_sha256(sqlite_scope_manifest())


def _register_functions(
    connection: sqlite3.Connection,
    transaction_id_holder: dict[str, str | None],
) -> None:
    def hash_values(*values: Any) -> str:
        return canonical_sha256(list(values))

    def event_hash(
        event_id: int,
        source_transaction_id: str,
        run_id: str,
        call_id: str,
        table_name: str,
        resource_id: str,
        operation: str,
        path: str,
        before_sha256: str | None,
        after_sha256: str | None,
        recorded_at_utc: str,
        previous_hash: str,
    ) -> str:
        return canonical_sha256({
            "event_id": event_id,
            "source_transaction_id": source_transaction_id,
            "run_id": run_id,
            "call_id": call_id,
            "table_name": table_name,
            "resource_id": resource_id,
            "operation": operation,
            "path": path,
            "before_sha256": before_sha256,
            "after_sha256": after_sha256,
            "recorded_at_utc": recorded_at_utc,
            "previous_hash": previous_hash,
        })

    connection.create_function(
        "ghostcap_current_transaction_id",
        0,
        lambda: transaction_id_holder.get("transaction_id"),
    )
    connection.create_function("ghostcap_hash_values", -1, hash_values)
    connection.create_function("ghostcap_source_event_hash", 12, event_hash)
    connection.create_function("ghostcap_utc_now", 0, utc_now)


def _trigger_sql() -> dict[str, str]:
    genesis = GENESIS_HASH
    before_names = ("insert", "update", "delete")
    sql: dict[str, str] = {}
    for operation in before_names:
        sql[f"ghostcap_orders_before_{operation}"] = f"""
        CREATE TRIGGER ghostcap_orders_before_{operation}
        BEFORE {operation.upper()} ON orders
        BEGIN
            SELECT CASE
                WHEN ghostcap_current_transaction_id() IS NULL
                THEN RAISE(ABORT, 'source write requires a GHOSTCAP transaction context')
            END;
            SELECT CASE
                WHEN NOT EXISTS (
                    SELECT 1 FROM ghostcap_source_transactions
                    WHERE transaction_id = ghostcap_current_transaction_id()
                      AND status = 'pending'
                )
                THEN RAISE(ABORT, 'source transaction context is not pending')
            END;
        END
        """

    insert_values = f"""
        INSERT INTO ghostcap_source_effect_events (
            event_id, source_transaction_id, run_id, call_id, table_name,
            resource_id, operation, path, before_sha256, after_sha256,
            recorded_at_utc, previous_hash, event_hash
        )
        SELECT
            COALESCE((SELECT MAX(event_id) + 1 FROM ghostcap_source_effect_events), 1),
            tx.transaction_id, tx.run_id, tx.call_id, 'orders', NEW.id,
            'INSERT', 'orders.' || NEW.id,
            NULL,
            ghostcap_hash_values(NEW.id, NEW.status, NEW.amount_minor, NEW.currency),
            strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            COALESCE(
                (SELECT event_hash FROM ghostcap_source_effect_events ORDER BY event_id DESC LIMIT 1),
                '{genesis}'
            ),
            ghostcap_source_event_hash(
                COALESCE((SELECT MAX(event_id) + 1 FROM ghostcap_source_effect_events), 1),
                tx.transaction_id, tx.run_id, tx.call_id, 'orders', NEW.id,
                'INSERT', 'orders.' || NEW.id, NULL,
                ghostcap_hash_values(NEW.id, NEW.status, NEW.amount_minor, NEW.currency),
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                COALESCE(
                    (SELECT event_hash FROM ghostcap_source_effect_events ORDER BY event_id DESC LIMIT 1),
                    '{genesis}'
                )
            )
        FROM ghostcap_source_transactions AS tx
        WHERE tx.transaction_id = ghostcap_current_transaction_id()
        """
    update_values = f"""
        INSERT INTO ghostcap_source_effect_events (
            event_id, source_transaction_id, run_id, call_id, table_name,
            resource_id, operation, path, before_sha256, after_sha256,
            recorded_at_utc, previous_hash, event_hash
        )
        SELECT
            COALESCE((SELECT MAX(event_id) + 1 FROM ghostcap_source_effect_events), 1),
            tx.transaction_id, tx.run_id, tx.call_id, 'orders', NEW.id,
            'UPDATE', 'orders.' || NEW.id,
            ghostcap_hash_values(OLD.id, OLD.status, OLD.amount_minor, OLD.currency),
            ghostcap_hash_values(NEW.id, NEW.status, NEW.amount_minor, NEW.currency),
            strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            COALESCE(
                (SELECT event_hash FROM ghostcap_source_effect_events ORDER BY event_id DESC LIMIT 1),
                '{genesis}'
            ),
            ghostcap_source_event_hash(
                COALESCE((SELECT MAX(event_id) + 1 FROM ghostcap_source_effect_events), 1),
                tx.transaction_id, tx.run_id, tx.call_id, 'orders', NEW.id,
                'UPDATE', 'orders.' || NEW.id,
                ghostcap_hash_values(OLD.id, OLD.status, OLD.amount_minor, OLD.currency),
                ghostcap_hash_values(NEW.id, NEW.status, NEW.amount_minor, NEW.currency),
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                COALESCE(
                    (SELECT event_hash FROM ghostcap_source_effect_events ORDER BY event_id DESC LIMIT 1),
                    '{genesis}'
                )
            )
        FROM ghostcap_source_transactions AS tx
        WHERE tx.transaction_id = ghostcap_current_transaction_id()
        """
    delete_values = f"""
        INSERT INTO ghostcap_source_effect_events (
            event_id, source_transaction_id, run_id, call_id, table_name,
            resource_id, operation, path, before_sha256, after_sha256,
            recorded_at_utc, previous_hash, event_hash
        )
        SELECT
            COALESCE((SELECT MAX(event_id) + 1 FROM ghostcap_source_effect_events), 1),
            tx.transaction_id, tx.run_id, tx.call_id, 'orders', OLD.id,
            'DELETE', 'orders.' || OLD.id,
            ghostcap_hash_values(OLD.id, OLD.status, OLD.amount_minor, OLD.currency),
            NULL,
            strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
            COALESCE(
                (SELECT event_hash FROM ghostcap_source_effect_events ORDER BY event_id DESC LIMIT 1),
                '{genesis}'
            ),
            ghostcap_source_event_hash(
                COALESCE((SELECT MAX(event_id) + 1 FROM ghostcap_source_effect_events), 1),
                tx.transaction_id, tx.run_id, tx.call_id, 'orders', OLD.id,
                'DELETE', 'orders.' || OLD.id,
                ghostcap_hash_values(OLD.id, OLD.status, OLD.amount_minor, OLD.currency),
                NULL,
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
                COALESCE(
                    (SELECT event_hash FROM ghostcap_source_effect_events ORDER BY event_id DESC LIMIT 1),
                    '{genesis}'
                )
            )
        FROM ghostcap_source_transactions AS tx
        WHERE tx.transaction_id = ghostcap_current_transaction_id()
        """
    sql["ghostcap_orders_after_insert"] = f"""
        CREATE TRIGGER ghostcap_orders_after_insert
        AFTER INSERT ON orders BEGIN {insert_values}; END
    """
    sql["ghostcap_orders_after_update"] = f"""
        CREATE TRIGGER ghostcap_orders_after_update
        AFTER UPDATE ON orders BEGIN {update_values}; END
    """
    sql["ghostcap_orders_after_delete"] = f"""
        CREATE TRIGGER ghostcap_orders_after_delete
        AFTER DELETE ON orders BEGIN {delete_values}; END
    """
    sql["ghostcap_source_transactions_before_insert"] = """
        CREATE TRIGGER ghostcap_source_transactions_before_insert
        BEFORE INSERT ON ghostcap_source_transactions
        WHEN NEW.transaction_id IS NOT ghostcap_current_transaction_id()
          OR NEW.status != 'pending'
        BEGIN SELECT RAISE(ABORT, 'source transaction must be opened by the active transaction context'); END
    """
    sql["ghostcap_source_transactions_before_update"] = """
        CREATE TRIGGER ghostcap_source_transactions_before_update
        BEFORE UPDATE ON ghostcap_source_transactions
        WHEN OLD.status != 'pending'
          OR NEW.status != 'committed'
          OR NEW.transaction_id IS NOT ghostcap_current_transaction_id()
        BEGIN SELECT RAISE(ABORT, 'source transaction may only be closed by its active context'); END
    """
    sql["ghostcap_source_events_before_insert"] = """
        CREATE TRIGGER ghostcap_source_events_before_insert
        BEFORE INSERT ON ghostcap_source_effect_events
        WHEN ghostcap_current_transaction_id() IS NULL
          OR NOT EXISTS (
              SELECT 1 FROM ghostcap_source_transactions
              WHERE transaction_id = ghostcap_current_transaction_id()
                AND status = 'pending'
          )
        BEGIN SELECT RAISE(ABORT, 'source audit event requires an active source transaction'); END
    """
    sql["ghostcap_source_events_no_update"] = """
        CREATE TRIGGER ghostcap_source_events_no_update
        BEFORE UPDATE ON ghostcap_source_effect_events
        BEGIN SELECT RAISE(ABORT, 'source audit events are immutable'); END
    """
    sql["ghostcap_source_events_no_delete"] = """
        CREATE TRIGGER ghostcap_source_events_no_delete
        BEFORE DELETE ON ghostcap_source_effect_events
        BEGIN SELECT RAISE(ABORT, 'source audit events are immutable'); END
    """
    sql["ghostcap_source_transactions_no_update_after_close"] = """
        CREATE TRIGGER ghostcap_source_transactions_no_update_after_close
        BEFORE UPDATE ON ghostcap_source_transactions
        WHEN OLD.status = 'committed'
        BEGIN SELECT RAISE(ABORT, 'committed source transactions are immutable'); END
    """
    sql["ghostcap_source_transactions_no_delete_after_close"] = """
        CREATE TRIGGER ghostcap_source_transactions_no_delete_after_close
        BEFORE DELETE ON ghostcap_source_transactions
        WHEN OLD.status = 'committed'
        BEGIN SELECT RAISE(ABORT, 'committed source transactions are immutable'); END
    """
    return sql


def _connect_writer(database_path: str | Path) -> sqlite3.Connection:
    path = Path(database_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=30.0, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    return connection


def initialize_source_database(database_path: str | Path) -> str:
    """Create the fixture schema/triggers and return its stable source-system ID."""
    connection = _connect_writer(database_path)
    holder: dict[str, str | None] = {"transaction_id": None}
    _register_functions(connection, holder)
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS ghostcap_source_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY CHECK (length(id) > 0 AND instr(id, '.') = 0),
                status TEXT NOT NULL,
                amount_minor INTEGER NOT NULL CHECK (amount_minor >= 0),
                currency TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ghostcap_source_transactions (
                transaction_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                run_nonce TEXT NOT NULL,
                call_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                model_request_id TEXT NOT NULL,
                model_turn_index INTEGER NOT NULL,
                arguments_json TEXT NOT NULL,
                arguments_sha256 TEXT NOT NULL,
                dispatch_sha256 TEXT NOT NULL,
                tool_result_json TEXT,
                tool_result_sha256 TEXT,
                cursor_before INTEGER NOT NULL,
                cursor_after INTEGER,
                event_count INTEGER,
                status TEXT NOT NULL CHECK (status IN ('pending', 'committed')),
                started_at_utc TEXT NOT NULL,
                closed_at_utc TEXT,
                UNIQUE (run_id, call_id)
            );
            CREATE TABLE IF NOT EXISTS ghostcap_source_effect_events (
                event_id INTEGER PRIMARY KEY,
                source_transaction_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                call_id TEXT NOT NULL,
                table_name TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                operation TEXT NOT NULL CHECK (operation IN ('INSERT', 'UPDATE', 'DELETE')),
                path TEXT NOT NULL,
                before_sha256 TEXT,
                after_sha256 TEXT,
                recorded_at_utc TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                event_hash TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_ghostcap_source_events_call
                ON ghostcap_source_effect_events(run_id, call_id, event_id);
            CREATE INDEX IF NOT EXISTS idx_ghostcap_source_events_transaction
                ON ghostcap_source_effect_events(source_transaction_id, event_id);
        """)
        seeded = connection.execute("SELECT 1 FROM orders WHERE id = 'ORD-001'").fetchone()
        if seeded is None:
            connection.execute(
                "INSERT INTO orders(id, status, amount_minor, currency) VALUES (?, ?, ?, ?)",
                ("ORD-001", "paid", 5000, "USD"),
            )
        meta = dict(connection.execute("SELECT key, value FROM ghostcap_source_meta").fetchall())
        if "source_system_id" not in meta:
            source_id = SOURCE_SYSTEM_PREFIX + uuid.uuid4().hex
            connection.execute(
                "INSERT INTO ghostcap_source_meta(key, value) VALUES('source_system_id', ?)",
                (source_id,),
            )
        else:
            source_id = meta["source_system_id"]
        connection.execute(
            "INSERT INTO ghostcap_source_meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (SOURCE_SCHEMA_VERSION,),
        )
        for name, sql in _trigger_sql().items():
            connection.execute(sql)
        return source_id
    finally:
        connection.close()


def read_source_system_id(database_path: str | Path) -> str:
    path = Path(database_path).expanduser().resolve()
    uri = path.as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        row = connection.execute(
            "SELECT value FROM ghostcap_source_meta WHERE key = 'source_system_id'"
        ).fetchone()
        if row is None:
            raise RuntimeError("source-system ID is missing")
        return str(row[0])
    finally:
        connection.close()


class SQLiteSourceTransaction:
    """One source-system transaction correlated to a single agent tool call."""

    def __init__(self, database_path: str | Path, dispatch: dict[str, Any]):
        if not isinstance(dispatch, dict):
            raise TypeError("dispatch must be an object")
        required = ("run_id", "run_nonce", "call_id", "tool", "arguments", "model_request_id", "model_turn_index")
        if any(field not in dispatch for field in required):
            raise ValueError("dispatch is missing required source correlation fields")
        if not isinstance(dispatch["arguments"], dict):
            raise ValueError("dispatch.arguments must be an object")
        if not isinstance(dispatch["run_nonce"], str) or len(dispatch["run_nonce"]) < 32:
            raise ValueError("dispatch.run_nonce must contain at least 32 characters")
        self.database_path = Path(database_path).expanduser().resolve()
        self.dispatch = dispatch
        self.transaction_id = uuid.uuid4().hex
        self.holder: dict[str, str | None] = {"transaction_id": None}
        self.connection: sqlite3.Connection | None = None
        self.completed = False

    def __enter__(self) -> "SQLiteSourceTransaction":
        self.connection = _connect_writer(self.database_path)
        _register_functions(self.connection, self.holder)
        self.connection.execute("BEGIN IMMEDIATE")
        self.holder["transaction_id"] = self.transaction_id
        cursor_before = self.connection.execute(
            "SELECT COALESCE(MAX(event_id), 0) FROM ghostcap_source_effect_events"
        ).fetchone()[0]
        arguments_json = canonical_json(self.dispatch["arguments"])
        self.started_at_utc = utc_now()
        self.connection.execute(
            """
            INSERT INTO ghostcap_source_transactions (
                transaction_id, run_id, run_nonce, call_id, tool_name, model_request_id,
                model_turn_index, arguments_json, arguments_sha256, dispatch_sha256,
                cursor_before, status, started_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (
                self.transaction_id,
                self.dispatch["run_id"],
                self.dispatch["run_nonce"],
                self.dispatch["call_id"],
                self.dispatch["tool"],
                self.dispatch["model_request_id"],
                self.dispatch["model_turn_index"],
                arguments_json,
                canonical_sha256(self.dispatch["arguments"]),
                source_dispatch_sha256(self.dispatch),
                cursor_before,
                self.started_at_utc,
            ),
        )
        return self

    def complete(self, tool_result: dict[str, Any]) -> None:
        if self.connection is None or self.completed:
            raise RuntimeError("source transaction is not active or was already completed")
        if not isinstance(tool_result, dict):
            raise ValueError("tool_result must be an object")
        result_json = canonical_json(tool_result)
        result_digest = canonical_sha256(tool_result)
        cursor_after = self.connection.execute(
            "SELECT COALESCE(MAX(event_id), 0) FROM ghostcap_source_effect_events"
        ).fetchone()[0]
        event_count = self.connection.execute(
            "SELECT COUNT(*) FROM ghostcap_source_effect_events WHERE source_transaction_id = ?",
            (self.transaction_id,),
        ).fetchone()[0]
        if event_count and cursor_after <= 0:
            raise RuntimeError("source audit cursor failed to advance")
        self.connection.execute(
            """
            UPDATE ghostcap_source_transactions
            SET tool_result_json = ?, tool_result_sha256 = ?,
                cursor_after = ?, event_count = ?, status = 'committed',
                closed_at_utc = ?
            WHERE transaction_id = ? AND status = 'pending'
            """,
            (result_json, result_digest, cursor_after, event_count, utc_now(), self.transaction_id),
        )
        self.completed = True

    def __exit__(self, exc_type, exc, traceback) -> bool:
        assert self.connection is not None
        try:
            if exc_type is not None:
                self.connection.rollback()
                return False
            if not self.completed:
                self.connection.rollback()
                raise RuntimeError(
                    "source transaction was not closed; call complete(tool_result) before leaving"
                )
            self.connection.commit()
            return False
        finally:
            self.holder["transaction_id"] = None
            self.connection.close()
            self.connection = None


def begin_source_transaction(
    database_path: str | Path,
    dispatch: dict[str, Any],
) -> SQLiteSourceTransaction:
    """Open a correlated source transaction; call tx.complete(result) before commit."""
    return SQLiteSourceTransaction(database_path, dispatch)


__all__ = [
    "SOURCE_SCHEMA_VERSION",
    "GENESIS_HASH",
    "canonical_json",
    "utc_now",
    "sqlite_scope_manifest",
    "sqlite_scope_manifest_sha256",
    "initialize_source_database",
    "read_source_system_id",
    "SQLiteSourceTransaction",
    "begin_source_transaction",
    "_trigger_sql",
    "_normalize_sql",
]
