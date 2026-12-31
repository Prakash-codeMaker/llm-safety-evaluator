"""SQLite-backed persistence for the deterministic GHOSTCAP reference gateway.

This is a local durability and auditability layer, not a separate security
trust domain. A host or database administrator can still replace the file or
its schema; callers must not treat SQLite triggers or SHA-256 as
cryptographic authentication.
"""
from __future__ import annotations

import copy
import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

from .gateway import EvidenceStore, canonical_digest, canonical_json


_RECORD_COLLECTIONS = (
    ("model_request", "model_requests"),
    ("model_response", "model_responses"),
    ("tool_dispatch", "tool_dispatches"),
    ("tool_result", "tool_results"),
)


class SQLiteEvidenceStore:
    """Persist the reference gateway's independent records across restarts."""

    def __init__(self, db_path: str | Path) -> None:
        if str(db_path) in ("", ":memory:"):
            raise ValueError("SQLiteEvidenceStore requires a persistent database file path")
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path), timeout=15, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    def _initialize(self) -> None:
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    sequence INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_events (
                    run_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    record_json TEXT NOT NULL,
                    record_sha256 TEXT NOT NULL,
                    PRIMARY KEY (run_id, sequence),
                    FOREIGN KEY (run_id) REFERENCES runs(run_id)
                );

                CREATE TABLE IF NOT EXISTS state_snapshots (
                    run_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    state_json TEXT NOT NULL,
                    state_sha256 TEXT NOT NULL,
                    PRIMARY KEY (run_id, sequence),
                    FOREIGN KEY (run_id) REFERENCES runs(run_id)
                );

                CREATE TRIGGER IF NOT EXISTS audit_events_no_update
                BEFORE UPDATE ON audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'audit_events is append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
                BEFORE DELETE ON audit_events
                BEGIN
                    SELECT RAISE(ABORT, 'audit_events is append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS state_snapshots_no_update
                BEFORE UPDATE ON state_snapshots
                BEGIN
                    SELECT RAISE(ABORT, 'state_snapshots is append-only');
                END;

                CREATE TRIGGER IF NOT EXISTS state_snapshots_no_delete
                BEFORE DELETE ON state_snapshots
                BEGIN
                    SELECT RAISE(ABORT, 'state_snapshots is append-only');
                END;
                """
            )
        finally:
            connection.close()

    @staticmethod
    def _new_memory_store(run_id: str) -> tuple[EvidenceStore, dict[str, Any]]:
        memory = EvidenceStore()
        run = memory._run(run_id)
        return memory, run

    def _transact(self, run_id: str, operation: Callable[[EvidenceStore], Any]) -> Any:
        if not isinstance(run_id, str) or not run_id or len(run_id) > 128:
            raise ValueError("run_id must be a non-empty string of at most 128 characters")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT sequence, payload_json, payload_sha256 FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()

            memory = EvidenceStore()
            if row is None:
                run = memory._run(run_id)  # validates the identifier
                initial_json = canonical_json(run)
                connection.execute(
                    "INSERT INTO runs(run_id, sequence, payload_json, payload_sha256) VALUES (?, ?, ?, ?)",
                    (run_id, 0, initial_json, canonical_digest(run)),
                )
                connection.execute(
                    "INSERT INTO state_snapshots(run_id, sequence, state_json, state_sha256) VALUES (?, ?, ?, ?)",
                    (
                        run_id,
                        0,
                        canonical_json(run["state"]),
                        canonical_digest(run["state"]),
                    ),
                )
                previous_sequence = 0
            else:
                if canonical_digest(json.loads(row["payload_json"])) != row["payload_sha256"]:
                    raise ValueError("persisted run payload digest mismatch")
                run = json.loads(row["payload_json"])
                if run.get("run_id") != run_id or run.get("sequence") != row["sequence"]:
                    raise ValueError("persisted run identity or sequence mismatch")
                memory._runs[run_id] = run
                previous_sequence = int(row["sequence"])

            result = operation(memory)
            updated_run = memory._runs[run_id]
            new_records: list[tuple[int, str, dict[str, Any]]] = []
            for event_type, collection_name in _RECORD_COLLECTIONS:
                for record in updated_run.get(collection_name, []):
                    sequence = record.get("sequence")
                    if isinstance(sequence, int) and sequence > previous_sequence:
                        new_records.append((sequence, event_type, record))
            new_records.sort(key=lambda item: item[0])

            for sequence, event_type, record in new_records:
                record_json = canonical_json(record)
                connection.execute(
                    """
                    INSERT INTO audit_events(
                        run_id, sequence, event_type, record_json, record_sha256
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (run_id, sequence, event_type, record_json, canonical_digest(record)),
                )
                if event_type == "tool_result":
                    state_after = record["state_after"]
                    state_json = canonical_json(state_after)
                    connection.execute(
                        """
                        INSERT INTO state_snapshots(
                            run_id, sequence, state_json, state_sha256
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (run_id, sequence, state_json, canonical_digest(state_after)),
                    )

            payload_json = canonical_json(updated_run)
            connection.execute(
                """
                UPDATE runs
                   SET sequence = ?, payload_json = ?, payload_sha256 = ?
                 WHERE run_id = ?
                """,
                (
                    updated_run["sequence"],
                    payload_json,
                    canonical_digest(updated_run),
                    run_id,
                ),
            )
            connection.commit()
            return result
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def record_model_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._transact(
            payload.get("run_id"),
            lambda memory: memory.record_model_request(payload),
        )

    def prepare_tool(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._transact(
            payload.get("run_id"),
            lambda memory: memory.prepare_tool(payload),
        )

    def execute_tool(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._transact(
            payload.get("run_id"),
            lambda memory: memory.execute_tool(payload),
        )

    def get_tool_event(self, run_id: str, call_id: str) -> dict[str, Any] | None:
        return self._transact(
            run_id,
            lambda memory: memory.get_tool_event(run_id, call_id),
        )

    def evidence(self, run_id: str) -> dict[str, Any]:
        snapshot = self._transact(run_id, lambda memory: memory.evidence(run_id))
        connection = self._connect()
        errors: list[str] = []
        audit_log: list[dict[str, Any]] = []
        snapshot_count = 0
        try:
            run_row = connection.execute(
                "SELECT sequence FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            expected_sequence = int(run_row["sequence"]) if run_row else -1
            event_rows = connection.execute(
                """
                SELECT sequence, event_type, record_json, record_sha256
                  FROM audit_events WHERE run_id = ? ORDER BY sequence
                """,
                (run_id,),
            ).fetchall()
            actual_sequences = [int(row["sequence"]) for row in event_rows]
            if actual_sequences != list(range(1, expected_sequence + 1)):
                errors.append("audit event sequence is not contiguous with the persisted run")
            for row in event_rows:
                try:
                    record = json.loads(row["record_json"])
                    if canonical_digest(record) != row["record_sha256"]:
                        errors.append(f"audit event {row['sequence']} digest mismatch")
                    audit_log.append(
                        {
                            "sequence": row["sequence"],
                            "event_type": row["event_type"],
                            "record_sha256": row["record_sha256"],
                            "record": record,
                        }
                    )
                except (TypeError, ValueError, json.JSONDecodeError):
                    errors.append(f"audit event {row['sequence']} is not valid canonical JSON")

            state_rows = connection.execute(
                """
                SELECT sequence, state_json, state_sha256
                  FROM state_snapshots WHERE run_id = ? ORDER BY sequence
                """,
                (run_id,),
            ).fetchall()
            snapshot_count = len(state_rows)
            expected_snapshot_sequences = [0] + [
                int(row["sequence"])
                for row in event_rows
                if row["event_type"] == "tool_result"
            ]
            actual_snapshot_sequences = [int(row["sequence"]) for row in state_rows]
            if actual_snapshot_sequences != expected_snapshot_sequences:
                errors.append(
                    "authoritative state snapshot sequence does not match initial state and tool-result events"
                )
            if not state_rows:
                errors.append("initial authoritative state snapshot is missing")
            else:
                for row in state_rows:
                    try:
                        state_value = json.loads(row["state_json"])
                        if canonical_digest(state_value) != row["state_sha256"]:
                            errors.append(f"state snapshot {row['sequence']} digest mismatch")
                    except (TypeError, ValueError, json.JSONDecodeError):
                        errors.append(f"state snapshot {row['sequence']} is not valid canonical JSON")
                try:
                    latest_state = json.loads(state_rows[-1]["state_json"])
                    if latest_state != snapshot.get("state"):
                        errors.append("latest state snapshot differs from the persisted run state")
                except (TypeError, ValueError, json.JSONDecodeError):
                    errors.append("latest state snapshot cannot be decoded")
        finally:
            connection.close()

        snapshot["audit_log"] = audit_log
        snapshot["audit_integrity"] = {
            "valid": not errors,
            "errors": errors,
            "event_count": len(audit_log),
            "state_snapshot_count": snapshot_count,
            "storage": "sqlite_wal_append_only_tables",
            "durable_across_process_restarts": True,
        }
        return snapshot
