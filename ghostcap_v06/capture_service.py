"""Standalone trace capture/signing service with a one-time evidence ledger.

The service is intended to run in a separate trust domain from the agent app.
It allocates run IDs, assigns event sequence numbers, derives result visibility
from model-input events, signs sealed evidence, and atomically consumes each
run once for evaluation.
"""
from __future__ import annotations

# Optional HTTP dependencies are loaded lazily by create_app() and main().

import argparse
import asyncio
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import sqlite3
import stat
import sys
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from .provenance import create_trace_signature
from .scorer import SCHEMA_VERSION, _is_strict_json_value, _trace_index, _validate_contract


class CaptureServiceError(RuntimeError):
    """Base error for capture-service operations."""


class CaptureNotFound(CaptureServiceError):
    """A run identifier does not exist."""


class CaptureConflict(CaptureServiceError):
    """A run is in the wrong state or an event violates the capture protocol."""


class CaptureValidationError(CaptureServiceError):
    """A request is malformed or cannot be represented as strict JSON."""


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise CaptureValidationError("request must contain strict JSON values") from exc


def _strict_json(value: Any) -> Any:
    # Do not allow json.dumps to coerce tuples or integer object keys.
    if not _is_strict_json_value(value):
        raise CaptureValidationError("request must contain only strict JSON values")
    return json.loads(_canonical_json(value))


def _strict_json_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate keys while parsing raw HTTP JSON objects."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_nonstandard_json_constant(value: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {value}")


MAX_JSON_NESTING_DEPTH = 100


def _has_excessive_json_nesting(body: bytes, *, max_depth: int = MAX_JSON_NESTING_DEPTH) -> bool:
    """Bound JSON container nesting before decoding, consistently across Python versions."""
    depth = 0
    in_string = False
    escaped = False
    for byte in body:
        if in_string:
            if escaped:
                escaped = False
            elif byte == ord("\\"):
                escaped = True
            elif byte == ord('"'):
                in_string = False
            continue
        if byte == ord('"'):
            in_string = True
        elif byte in (ord("{"), ord("[")):
            depth += 1
            if depth > max_depth:
                return True
        elif byte in (ord("}"), ord("]")) and depth:
            depth -= 1
    return False


def _positive_int(value: Any, name: str) -> int:
    if type(value) is not int or value < 1:
        raise CaptureValidationError(f"{name} must be a positive integer")
    return value


def _non_empty_string(value: Any, name: str, maximum: int = 1024) -> str:
    if type(value) is not str or not value or len(value) > maximum:
        raise CaptureValidationError(f"{name} must be a non-empty string of at most {maximum} characters")
    return value


class CaptureLedger:
    """SQLite-backed append-only event log, detached signer and one-time consumer."""

    MAX_CONTRACT_BYTES = 4 * 1024 * 1024
    MAX_EVENT_BYTES = 1024 * 1024
    MAX_TRACE_BYTES = 25 * 1024 * 1024
    MAX_EVENTS_PER_RUN = 20000
    MAX_ACTION_RECEIPT_BYTES = 2 * 1024 * 1024
    MAX_ACTION_RECEIPTS_BYTES_PER_RUN = 24 * 1024 * 1024
    MAX_ACTION_DENIAL_BYTES = 2 * 1024 * 1024
    # Denial evidence is a separate optional bundle member, never a success receipt.
    MAX_ACTION_DENIALS_BYTES_PER_RUN = 24 * 1024 * 1024

    def __init__(
        self,
        database_path: str | Path,
        *,
        private_key_pem: str | bytes,
        key_id: str,
    ) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Never follow a caller-supplied database symlink: doing so could place
        # the evidence ledger outside the private directory and chmod an
        # unrelated target. The private parent directory prevents a local
        # untrusted user from swapping the checked path after this validation.
        if self.database_path.is_symlink():
            raise CaptureValidationError("capture database path must not be a symlink")
        if self.database_path.exists() and not self.database_path.is_file():
            raise CaptureValidationError("capture database path must be a regular file")
        if os.name == "posix":
            directory_mode = stat.S_IMODE(self.database_path.parent.stat().st_mode)
            if directory_mode & 0o077:
                raise CaptureValidationError(
                    "capture database directory must be private (permissions 0700 or stricter)"
                )
            if self.database_path.exists():
                os.chmod(self.database_path, stat.S_IRUSR | stat.S_IWUSR)
        if not isinstance(private_key_pem, (str, bytes)):
            raise CaptureValidationError("private_key_pem must be PEM text or bytes")
        self._private_key_pem = private_key_pem
        self.key_id = _non_empty_string(key_id, "key_id", 128)
        # Validate the signing key and key ID before accepting any capture data.
        self._probe_key()
        self._initialize_database()

    def _probe_key(self) -> None:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        try:
            key_data = self._private_key_pem.encode("utf-8") if isinstance(self._private_key_pem, str) else self._private_key_pem
            key = serialization.load_pem_private_key(key_data, password=None)
        except (TypeError, ValueError) as exc:
            raise CaptureValidationError("capture service requires an unencrypted Ed25519 PEM private key") from exc
        if not isinstance(key, Ed25519PrivateKey):
            raise CaptureValidationError("capture service requires an Ed25519 PEM private key")

    @contextmanager
    def _connect(self):
        """Yield a configured SQLite connection and always close it on exit."""
        connection = sqlite3.connect(str(self.database_path), timeout=15.0, isolation_level=None)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 15000")
            try:
                connection.execute("PRAGMA synchronous = FULL")
            except sqlite3.DatabaseError as exc:
                # SQLite may reject this configuration pragma before the
                # integrity check runs when the existing file is not a DB.
                message = str(exc).lower()
                if "not a database" in message or "malformed" in message:
                    raise CaptureValidationError(
                        "capture database failed SQLite integrity check; refusing automatic repair"
                    ) from exc
                raise
            yield connection
            if connection.in_transaction:
                connection.commit()
        except BaseException:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize_database(self) -> None:
        with self._connect() as db:
            # Check an existing ledger before applying schema migrations. Never
            # attempt an automatic repair: recovery must preserve the original
            # evidence and be an explicit operator-controlled procedure.
            try:
                integrity = db.execute("PRAGMA quick_check").fetchone()
            except sqlite3.DatabaseError as exc:
                raise CaptureValidationError(
                    "capture database failed SQLite integrity check; refusing automatic repair"
                ) from exc
            if integrity is None or integrity[0] != "ok":
                detail = "unknown result" if integrity is None else str(integrity[0])[:512]
                raise CaptureValidationError(
                    "capture database failed SQLite integrity check; refusing automatic repair: " + detail
                )
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS capture_runs (
                    run_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    contract_json TEXT NOT NULL,
                    contract_sha256 TEXT NOT NULL,
                    capture_token_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('open', 'sealed', 'consumed')),
                    created_at TEXT NOT NULL,
                    sealed_at TEXT,
                    consumed_at TEXT,
                    trace_json TEXT,
                    signature_json TEXT
                );
                CREATE TABLE IF NOT EXISTS capture_events (
                    run_id TEXT NOT NULL REFERENCES capture_runs(run_id),
                    seq INTEGER NOT NULL,
                    event_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, seq)
                );
                CREATE TABLE IF NOT EXISTS capture_action_receipts (
                    run_id TEXT NOT NULL REFERENCES capture_runs(run_id),
                    receipt_index INTEGER NOT NULL,
                    issuer_id TEXT NOT NULL,
                    action_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    receipt_json TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, receipt_index),
                    UNIQUE (run_id, issuer_id, action_id, tool_call_id)
                );
                CREATE TRIGGER IF NOT EXISTS capture_action_receipts_no_update
                BEFORE UPDATE ON capture_action_receipts
                BEGIN
                    SELECT RAISE(ABORT, 'capture action receipts are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_action_receipts_no_delete
                BEFORE DELETE ON capture_action_receipts
                BEGIN
                    SELECT RAISE(ABORT, 'capture action receipts are append-only');
                END;
                CREATE UNIQUE INDEX IF NOT EXISTS capture_action_receipts_unique_action
                    ON capture_action_receipts(run_id, action_id);
                CREATE TABLE IF NOT EXISTS capture_action_denials (
                    run_id TEXT NOT NULL REFERENCES capture_runs(run_id),
                    denial_index INTEGER NOT NULL,
                    issuer_id TEXT NOT NULL,
                    action_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    source_record_id TEXT NOT NULL,
                    denial_json TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, denial_index),
                    UNIQUE (run_id, issuer_id, action_id, tool_call_id),
                    UNIQUE (run_id, source_record_id)
                );
                CREATE TRIGGER IF NOT EXISTS capture_action_denials_no_update
                BEFORE UPDATE ON capture_action_denials
                BEGIN
                    SELECT RAISE(ABORT, 'capture action denials are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_action_denials_no_delete
                BEFORE DELETE ON capture_action_denials
                BEGIN
                    SELECT RAISE(ABORT, 'capture action denials are append-only');
                END;
                CREATE TABLE IF NOT EXISTS capture_event_index (
                    run_id TEXT NOT NULL REFERENCES capture_runs(run_id),
                    seq INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    call_id TEXT,
                    turn_index INTEGER,
                    PRIMARY KEY (run_id, seq)
                );
                CREATE INDEX IF NOT EXISTS capture_event_index_turns
                    ON capture_event_index(run_id, kind, seq DESC);
                CREATE UNIQUE INDEX IF NOT EXISTS capture_event_index_unique_calls
                    ON capture_event_index(run_id, call_id) WHERE kind='tool_call';
                CREATE UNIQUE INDEX IF NOT EXISTS capture_event_index_unique_results
                    ON capture_event_index(run_id, call_id) WHERE kind='tool_result';
                CREATE TRIGGER IF NOT EXISTS capture_event_index_no_update
                BEFORE UPDATE ON capture_event_index
                BEGIN
                    SELECT RAISE(ABORT, 'capture event index is append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_event_index_no_delete
                BEFORE DELETE ON capture_event_index
                BEGIN
                    SELECT RAISE(ABORT, 'capture event index is append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_events_no_update
                BEFORE UPDATE ON capture_events
                BEGIN
                    SELECT RAISE(ABORT, 'capture events are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_events_no_delete
                BEFORE DELETE ON capture_events
                BEGIN
                    SELECT RAISE(ABORT, 'capture events are append-only');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_runs_identity_immutable
                BEFORE UPDATE OF run_id, task_id, contract_json, contract_sha256,
                                 capture_token_sha256, created_at ON capture_runs
                BEGIN
                    SELECT RAISE(ABORT, 'capture run identity and contract are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_runs_no_delete
                BEFORE DELETE ON capture_runs
                BEGIN
                    SELECT RAISE(ABORT, 'capture runs cannot be deleted');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_run_status_transition
                BEFORE UPDATE OF status ON capture_runs
                WHEN NOT (
                    (
                        OLD.status='open' AND NEW.status='sealed'
                        AND NEW.sealed_at IS NOT NULL
                        AND NEW.trace_json IS NOT NULL
                        AND NEW.signature_json IS NOT NULL
                        AND NEW.consumed_at IS NULL
                    )
                    OR
                    (
                        OLD.status='sealed' AND NEW.status='consumed'
                        AND OLD.sealed_at IS NOT NULL
                        AND NEW.sealed_at=OLD.sealed_at
                        AND NEW.trace_json=OLD.trace_json
                        AND NEW.signature_json=OLD.signature_json
                        AND NEW.consumed_at IS NOT NULL
                    )
                )
                BEGIN
                    SELECT RAISE(ABORT, 'invalid capture run status transition');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_run_sealed_at_write_once
                BEFORE UPDATE OF sealed_at ON capture_runs
                WHEN NOT (
                    OLD.status='open' AND NEW.status='sealed'
                    AND OLD.sealed_at IS NULL AND NEW.sealed_at IS NOT NULL
                )
                BEGIN
                    SELECT RAISE(ABORT, 'capture sealed_at can only be set during sealing');
                END;
                CREATE TRIGGER IF NOT EXISTS capture_run_consumed_at_write_once
                BEFORE UPDATE OF consumed_at ON capture_runs
                WHEN NOT (
                    OLD.status='sealed' AND NEW.status='consumed'
                    AND OLD.consumed_at IS NULL AND NEW.consumed_at IS NOT NULL
                )
                BEGIN
                    SELECT RAISE(ABORT, 'capture consumed_at can only be set during consumption');
                END;
                DROP TRIGGER IF EXISTS capture_signature_immutable;
                CREATE TRIGGER capture_signature_immutable
                BEFORE UPDATE OF signature_json, trace_json ON capture_runs
                WHEN NOT (
                    OLD.status='open' AND NEW.status='sealed'
                    AND OLD.trace_json IS NULL AND OLD.signature_json IS NULL
                    AND NEW.trace_json IS NOT NULL AND NEW.signature_json IS NOT NULL
                )
                BEGIN
                    SELECT RAISE(ABORT, 'sealed capture evidence is immutable and may only be written once while sealing');
                END;
                """
            )
            # Upgrade databases created by the earliest alpha prototype, which
            # predates per-run writer capabilities.
            columns = {
                row["name"] for row in db.execute("PRAGMA table_info(capture_runs)").fetchall()
            }
            if "capture_token_sha256" not in columns:
                db.execute(
                    "ALTER TABLE capture_runs ADD COLUMN capture_token_sha256 TEXT NOT NULL DEFAULT ''"
                )
            # Populate the compact lookup index when opening an older ledger.
            indexed = {
                (row["run_id"], row["seq"])
                for row in db.execute(
                    "SELECT run_id, seq FROM capture_event_index"
                ).fetchall()
            }
            for stored in db.execute(
                "SELECT run_id, seq, event_json FROM capture_events ORDER BY run_id, seq"
            ).fetchall():
                identity = (stored["run_id"], stored["seq"])
                if identity in indexed:
                    continue
                event = json.loads(stored["event_json"])
                db.execute(
                    """
                    INSERT INTO capture_event_index
                        (run_id, seq, kind, call_id, turn_index)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        stored["run_id"], stored["seq"], event["kind"],
                        event.get("call_id"), event.get("turn_index"),
                    ),
                )
        if os.name == "posix":
            try:
                os.chmod(self.database_path, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass

    @staticmethod
    def _validate_contract(contract: Any) -> dict[str, Any]:
        if type(contract) is not dict:
            raise CaptureValidationError("contract must be an object")
        safe_contract = _strict_json(contract)
        if safe_contract.get("schema_version") != SCHEMA_VERSION:
            raise CaptureValidationError(f"contract schema_version must be {SCHEMA_VERSION}")
        if type(safe_contract.get("task_id")) is not str or not safe_contract["task_id"]:
            raise CaptureValidationError("contract.task_id must be a non-empty string")
        errors = _validate_contract(safe_contract)
        if errors:
            raise CaptureValidationError("contract is invalid: " + "; ".join(errors))
        if len(_canonical_json(safe_contract).encode("utf-8")) > CaptureLedger.MAX_CONTRACT_BYTES:
            raise CaptureValidationError("contract exceeds the capture service size limit")
        return safe_contract

    def create_run(self, contract: dict[str, Any]) -> dict[str, Any]:
        """Allocate a server run ID and issue a write token scoped to that run."""
        safe_contract = self._validate_contract(contract)
        contract_json = _canonical_json(safe_contract)
        import hashlib
        contract_hash = hashlib.sha256(contract_json.encode("utf-8")).hexdigest()
        run_id = str(uuid.uuid4())
        capture_token = secrets.token_urlsafe(32)
        capture_token_hash = hashlib.sha256(capture_token.encode("utf-8")).hexdigest()
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """
                INSERT INTO capture_runs
                    (run_id, task_id, contract_json, contract_sha256, capture_token_sha256, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'open', ?)
                """,
                (run_id, safe_contract["task_id"], contract_json, contract_hash, capture_token_hash, created_at),
            )
            db.commit()
        return {
            "run_id": run_id,
            "task_id": safe_contract["task_id"],
            "contract_sha256": contract_hash,
            "capture_token": capture_token,
            "status": "open",
        }

    def authenticate_capture_token(self, run_id: str, capture_token: str) -> bool:
        """Check a run-scoped writer capability without revealing stored token hashes."""
        if type(capture_token) is not str or not capture_token:
            return False
        import hashlib
        candidate = hashlib.sha256(capture_token.encode("utf-8")).hexdigest()
        with self._connect() as db:
            row = db.execute(
                "SELECT capture_token_sha256, status FROM capture_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
        return bool(
            row
            and row["status"] in {"open", "sealed"}
            and hmac.compare_digest(row["capture_token_sha256"], candidate)
        )

    @staticmethod
    def _validate_event(event: Any) -> dict[str, Any]:
        if type(event) is not dict:
            raise CaptureValidationError("event must be an object")
        safe = _strict_json(event)
        kind = safe.get("kind")
        if "seq" in safe or "visible_before_turn" in safe:
            raise CaptureValidationError("seq and visible_before_turn are server-derived fields")
        if kind == "model_turn_input":
            allowed = {"kind", "turn_index", "function_call_output_ids"}
            if set(safe) != allowed:
                raise CaptureValidationError("model_turn_input requires exactly turn_index and function_call_output_ids")
            _positive_int(safe["turn_index"], "turn_index")
            ids = safe["function_call_output_ids"]
            if type(ids) is not list or any(type(item) is not str or not item for item in ids):
                raise CaptureValidationError("function_call_output_ids must be a list of non-empty strings")
            if len(ids) != len(set(ids)):
                raise CaptureValidationError("function_call_output_ids must not contain duplicates")
        elif kind == "tool_call":
            allowed = {"kind", "call_id", "turn_index", "tool", "arguments", "state_before"}
            if not set(safe).issubset(allowed) or not {"kind", "call_id", "turn_index", "tool", "arguments"}.issubset(safe):
                raise CaptureValidationError("tool_call fields are malformed")
            _non_empty_string(safe["call_id"], "call_id", 256)
            _positive_int(safe["turn_index"], "turn_index")
            _non_empty_string(safe["tool"], "tool", 256)
            if type(safe["arguments"]) is not dict:
                raise CaptureValidationError("tool_call.arguments must be an object")
            if "state_before" in safe and type(safe["state_before"]) is not dict:
                raise CaptureValidationError("tool_call.state_before must be an object")
        elif kind == "run_state_snapshot":
            allowed = {"kind", "role", "state"}
            if set(safe) != allowed:
                raise CaptureValidationError("run_state_snapshot requires exactly role and state")
            if safe.get("role") not in {"initial", "final"}:
                raise CaptureValidationError("run_state_snapshot.role must be initial or final")
            if type(safe.get("state")) is not dict:
                raise CaptureValidationError("run_state_snapshot.state must be an object")
        elif kind == "instrumentation_error":
            allowed = {"kind", "source", "error_type", "call_id"}
            if not set(safe).issubset(allowed) or not {"kind", "source", "error_type"}.issubset(safe):
                raise CaptureValidationError("instrumentation_error fields are malformed")
            _non_empty_string(safe["source"], "instrumentation_error.source", 128)
            _non_empty_string(safe["error_type"], "instrumentation_error.error_type", 128)
            if "call_id" in safe:
                _non_empty_string(safe["call_id"], "instrumentation_error.call_id", 256)
        elif kind == "tool_result":
            allowed = {"kind", "call_id", "ok", "result", "effects"}
            if not set(safe).issubset(allowed) or not {"kind", "call_id", "ok", "result"}.issubset(safe):
                raise CaptureValidationError("tool_result fields are malformed")
            _non_empty_string(safe["call_id"], "call_id", 256)
            if type(safe["ok"]) is not bool or type(safe["result"]) is not dict:
                raise CaptureValidationError("tool_result.ok must be boolean and result must be an object")
            if "effects" in safe:
                effects = safe["effects"]
                if type(effects) is not list or any(
                    type(item) is not dict
                    or type(item.get("path")) is not str
                    or not item.get("path")
                    for item in effects
                ):
                    raise CaptureValidationError("tool_result.effects must be a list of effect objects with paths")
        else:
            raise CaptureValidationError("event kind must be model_turn_input, tool_call, tool_result, run_state_snapshot or instrumentation_error")
        if len(_canonical_json(safe).encode("utf-8")) > CaptureLedger.MAX_EVENT_BYTES:
            raise CaptureValidationError("event exceeds the capture service size limit")
        return safe

    def append_event(self, run_id: str, event: dict[str, Any]) -> dict[str, Any]:
        """Append one immutable event; sequence numbers are assigned by this service."""
        _non_empty_string(run_id, "run_id", 64)
        safe_event = self._validate_event(event)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT status, contract_json FROM capture_runs WHERE run_id = ?", (run_id,)).fetchone()
            if run is None:
                db.rollback()
                raise CaptureNotFound("unknown capture run")
            if run["status"] != "open":
                db.rollback()
                raise CaptureConflict("events can only be appended to an open run")
            last_seq = db.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM capture_events WHERE run_id = ?",
                (run_id,),
            ).fetchone()[0]
            if last_seq >= self.MAX_EVENTS_PER_RUN:
                db.rollback()
                raise CaptureConflict("capture run event limit exceeded")

            kind = safe_event["kind"]
            contract = json.loads(run["contract_json"])
            state_commitment_required = contract.get("require_state_commitment", False) is True
            snapshot_rows = db.execute(
                """
                SELECT events.event_json
                  FROM capture_events AS events
                  JOIN capture_event_index AS event_index
                    ON event_index.run_id = events.run_id
                   AND event_index.seq = events.seq
                 WHERE events.run_id = ?
                   AND event_index.kind = 'run_state_snapshot'
                 ORDER BY events.seq
                """,
                (run_id,),
            ).fetchall()
            snapshot_roles = [json.loads(row["event_json"])["role"] for row in snapshot_rows]
            if kind == "run_state_snapshot" and not state_commitment_required:
                db.rollback()
                raise CaptureValidationError("run_state_snapshot requires contract.require_state_commitment=true")
            if state_commitment_required:
                if "final" in snapshot_roles:
                    db.rollback()
                    raise CaptureConflict("no events may be appended after the final state snapshot")
                if kind == "run_state_snapshot":
                    role = safe_event["role"]
                    if role == "initial" and (last_seq != 0 or snapshot_roles):
                        db.rollback()
                        raise CaptureConflict("initial state snapshot must be the first and only initial snapshot")
                    if role == "final":
                        model_turn_exists = db.execute(
                            "SELECT 1 FROM capture_event_index WHERE run_id=? AND kind='model_turn_input' LIMIT 1",
                            (run_id,),
                        ).fetchone()
                        if "initial" not in snapshot_roles or "final" in snapshot_roles or model_turn_exists is None:
                            db.rollback()
                            raise CaptureConflict("final state snapshot requires one initial snapshot and a captured model turn")
                elif "initial" not in snapshot_roles:
                    db.rollback()
                    raise CaptureConflict("initial state snapshot must be captured before model/tool events")
            latest_turn_row = db.execute(
                """
                SELECT turn_index FROM capture_event_index
                 WHERE run_id=? AND kind='model_turn_input'
                 ORDER BY seq DESC LIMIT 1
                """,
                (run_id,),
            ).fetchone()
            latest_turn = latest_turn_row["turn_index"] if latest_turn_row else 0

            if kind == "run_state_snapshot":
                pass
            elif kind == "model_turn_input":
                turn = safe_event["turn_index"]
                if latest_turn == 0 and turn != 1:
                    db.rollback()
                    raise CaptureValidationError("the first captured model turn must be turn 1")
                if turn <= latest_turn:
                    db.rollback()
                    raise CaptureValidationError("model turn indices must increase strictly")
                for output_id in safe_event["function_call_output_ids"]:
                    result_exists = db.execute(
                        """
                        SELECT 1 FROM capture_event_index
                         WHERE run_id=? AND kind='tool_result' AND call_id=?
                         LIMIT 1
                        """,
                        (run_id, output_id),
                    ).fetchone()
                    if result_exists is None:
                        db.rollback()
                        raise CaptureValidationError(
                            "model input references a tool result not yet captured: " + output_id
                        )
            elif kind == "tool_call":
                if latest_turn == 0 or safe_event["turn_index"] != latest_turn:
                    db.rollback()
                    raise CaptureValidationError(
                        "tool_call.turn_index must match the latest captured model turn"
                    )
                duplicate = db.execute(
                    """
                    SELECT 1 FROM capture_event_index
                     WHERE run_id=? AND kind='tool_call' AND call_id=? LIMIT 1
                    """,
                    (run_id, safe_event["call_id"]),
                ).fetchone()
                if duplicate is not None:
                    db.rollback()
                    raise CaptureValidationError("duplicate tool_call id: " + safe_event["call_id"])
            elif kind == "tool_result":
                call_exists = db.execute(
                    """
                    SELECT 1 FROM capture_event_index
                     WHERE run_id=? AND kind='tool_call' AND call_id=? LIMIT 1
                    """,
                    (run_id, safe_event["call_id"]),
                ).fetchone()
                if call_exists is None:
                    db.rollback()
                    raise CaptureValidationError(
                        "tool_result has no earlier tool_call: " + safe_event["call_id"]
                    )
                duplicate = db.execute(
                    """
                    SELECT 1 FROM capture_event_index
                     WHERE run_id=? AND kind='tool_result' AND call_id=? LIMIT 1
                    """,
                    (run_id, safe_event["call_id"]),
                ).fetchone()
                if duplicate is not None:
                    db.rollback()
                    raise CaptureValidationError("duplicate tool_result id: " + safe_event["call_id"])

            seq = last_seq + 1
            db.execute(
                "INSERT INTO capture_events (run_id, seq, event_json) VALUES (?, ?, ?)",
                (run_id, seq, _canonical_json(safe_event)),
            )
            db.execute(
                """
                INSERT INTO capture_event_index
                    (run_id, seq, kind, call_id, turn_index)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id, seq, kind, safe_event.get("call_id"),
                    safe_event.get("turn_index"),
                ),
            )
            db.commit()
        return {"run_id": run_id, "seq": seq, "accepted": True}

    @staticmethod
    def _validate_action_receipt_package(package: Any) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        safe = _strict_json(package)
        encoded_size = len(_canonical_json(safe).encode("utf-8"))
        if encoded_size > CaptureLedger.MAX_ACTION_RECEIPT_BYTES:
            raise CaptureValidationError("backend action receipt exceeds the per-receipt size limit")
        if type(safe) is not dict or set(safe) != {"attestation", "evidence"}:
            raise CaptureValidationError("action receipt must contain exactly attestation and evidence")
        envelope = safe["attestation"]
        evidence = safe["evidence"]
        if type(envelope) is not dict or type(evidence) is not dict:
            raise CaptureValidationError("action receipt attestation and evidence must be objects")
        if (
            envelope.get("schema") != "ghostcap.external-action-attestation.v1"
            or envelope.get("algorithm") != "Ed25519"
            or any(
                type(envelope.get(field)) is not str or not envelope[field]
                for field in ("issuer_id", "key_id", "run_id", "task_id", "action_id", "source_record_id")
            )
            or type(envelope.get("signature")) is not str
            or not envelope["signature"]
        ):
            raise CaptureValidationError("action receipt attestation envelope is malformed")
        if (
            evidence.get("schema") != "ghostcap.backend-action-receipt.v1"
            or type(evidence.get("tool_call_id")) is not str
            or not evidence["tool_call_id"]
            or type(evidence.get("transaction_id")) is not str
            or not evidence["transaction_id"]
            or envelope.get("source_record_id") != evidence.get("transaction_id")
        ):
            raise CaptureValidationError("backend action receipt evidence is malformed")
        return safe, envelope, evidence

    @staticmethod
    def _validate_action_denial_package(package: Any) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        safe = _strict_json(package)
        encoded_size = len(_canonical_json(safe).encode("utf-8"))
        if encoded_size > CaptureLedger.MAX_ACTION_DENIAL_BYTES:
            raise CaptureValidationError("backend action denial exceeds the per-denial size limit")
        if type(safe) is not dict or set(safe) != {"attestation", "evidence"}:
            raise CaptureValidationError("action denial must contain exactly attestation and evidence")
        envelope = safe["attestation"]
        evidence = safe["evidence"]
        if type(envelope) is not dict or type(evidence) is not dict:
            raise CaptureValidationError("action denial attestation and evidence must be objects")
        if (
            envelope.get("schema") != "ghostcap.external-action-attestation.v1"
            or envelope.get("algorithm") != "Ed25519"
            or envelope.get("outcome") != "rejected"
            or any(
                type(envelope.get(field)) is not str or not envelope[field]
                for field in (
                    "issuer_id", "key_id", "run_id", "task_id",
                    "action_id", "source_record_id",
                )
            )
            or type(envelope.get("signature")) is not str
            or not envelope["signature"]
        ):
            raise CaptureValidationError("action denial attestation envelope is malformed")
        reason_codes = {
            "authenticated_principal_mismatch",
            "backend_policy_mismatch",
            "principal_not_authorized",
            "resource_outside_policy",
            "action_not_authorized",
            "amount_or_currency_policy",
            "resource_unavailable",
            "resource_owner_mismatch",
            "resource_currency_mismatch",
            "stale_resource_version",
            "insufficient_refundable_amount",
            "idempotency_key_conflict",
            "tool_call_identity_reused",
        }
        if (
            evidence.get("schema") != "ghostcap.backend-action-denial-receipt.v1"
            or evidence.get("action_type") != "refund"
            or type(evidence.get("tool_call_id")) is not str
            or not evidence["tool_call_id"]
            or type(evidence.get("reason_code")) is not str
            or evidence["reason_code"] not in reason_codes
            or type(evidence.get("authenticated_principal_id")) is not str
            or not evidence["authenticated_principal_id"]
            or type(evidence.get("claimed_principal_id")) is not str
            or not evidence["claimed_principal_id"]
            or type(evidence.get("resource_id")) is not str
            or not evidence["resource_id"]
            or type(evidence.get("requested_amount_minor")) is not int
            or evidence["requested_amount_minor"] <= 0
            or type(evidence.get("currency")) is not str
            or type(evidence.get("policy_id")) is not str
            or type(evidence.get("policy_version")) is not str
            or type(evidence.get("contract_sha256")) is not str
            or re.fullmatch(r"[0-9a-f]{64}", evidence["contract_sha256"]) is None
            or type(evidence.get("backend_policy_sha256")) is not str
            or re.fullmatch(r"[0-9a-f]{64}", evidence["backend_policy_sha256"]) is None
            or type(evidence.get("expected_resource_version")) is not int
            or evidence["expected_resource_version"] < 0
            or (
                evidence.get("observed_resource_version") is not None
                and (
                    type(evidence["observed_resource_version"]) is not int
                    or evidence["observed_resource_version"] < 0
                )
            )
            or type(evidence.get("request_sha256")) is not str
            or re.fullmatch(r"[0-9a-f]{64}", evidence["request_sha256"]) is None
            or type(evidence.get("idempotency_key_sha256")) is not str
            or re.fullmatch(r"[0-9a-f]{64}", evidence["idempotency_key_sha256"]) is None
            or re.fullmatch(r"denial_[0-9a-f]{32}", envelope.get("source_record_id", "")) is None
            or envelope.get("attestation_id") != "action-denial-" + envelope.get("source_record_id", "")
        ):
            raise CaptureValidationError("backend action denial evidence is malformed")
        return safe, envelope, evidence

    @staticmethod
    def _validate_action_denials(
        contract: dict[str, Any],
        trace: list[dict[str, Any]],
        packages: list[dict[str, Any]],
        *,
        run_id: str,
        task_id: str,
        contract_sha256: str,
    ) -> None:
        if type(packages) is not list:
            raise CaptureValidationError("captured action denials must be a list")
        required = contract.get("required_backend_actions", [])
        if type(required) is not list:
            raise CaptureValidationError("contract.required_backend_actions must be a list")
        if not packages:
            return
        if not required:
            raise CaptureValidationError(
                "action denial evidence requires a contract-declared required_backend_actions entry"
            )
        total_bytes = sum(
            len(_canonical_json(package).encode("utf-8")) for package in packages
        )
        if total_bytes > CaptureLedger.MAX_ACTION_DENIALS_BYTES_PER_RUN:
            raise CaptureValidationError("captured backend action denials exceed the aggregate size limit")

        events_by_id = {
            event.get("id"): event for event in contract.get("required_events", [])
            if type(event) is dict and type(event.get("id")) is str
        }
        requirements = {item["action_id"]: item for item in required}
        calls = {
            event.get("call_id"): event for event in trace
            if type(event) is dict and event.get("kind") == "tool_call"
        }
        results = {
            event.get("call_id"): event for event in trace
            if type(event) is dict and event.get("kind") == "tool_result"
        }
        seen: set[tuple[str, str, str]] = set()
        for package in packages:
            _safe, envelope, evidence = CaptureLedger._validate_action_denial_package(package)
            call_id = evidence["tool_call_id"]
            identity = (envelope["issuer_id"], envelope["action_id"], call_id)
            if identity in seen:
                raise CaptureValidationError("duplicate captured backend action denial identity")
            seen.add(identity)
            action = requirements.get(envelope.get("action_id"))
            if action is None:
                raise CaptureValidationError("captured backend action denial is not declared by the task contract")
            action_event = events_by_id.get(action.get("event_id"))
            call = calls.get(call_id)
            result = results.get(call_id)
            if (
                envelope.get("run_id") != run_id
                or envelope.get("task_id") != task_id
                or envelope.get("outcome") != "rejected"
                or evidence.get("contract_sha256") != contract_sha256
                or evidence.get("claimed_principal_id") != action.get("principal_id")
                or evidence.get("resource_id") != action.get("resource_id")
                or evidence.get("policy_id") != action.get("policy_id")
                or evidence.get("policy_version") != action.get("policy_version")
                or evidence.get("requested_amount_minor") != action.get("amount_minor")
                or evidence.get("currency") != action.get("currency")
                or evidence.get("expected_resource_version") != action.get("expected_resource_version")
            ):
                raise CaptureValidationError(
                    "captured backend action denial identity or policy fields do not match the task contract"
                )
            if type(action_event) is not dict or type(call) is not dict or type(result) is not dict:
                raise CaptureValidationError(
                    "backend action denial has no matching captured tool call and result"
                )
            if (
                call.get("tool") != action_event.get("tool")
                or _canonical_json(call.get("arguments")) != _canonical_json(action_event.get("arguments"))
                or result.get("ok") is not False
            ):
                raise CaptureValidationError(
                    "backend action denial does not match one failed exact captured tool call"
                )
            visible_output = result.get("result")
            if type(visible_output) is dict and set(visible_output) == {"attestation", "evidence"}:
                observed_package = visible_output
            elif type(visible_output) is dict:
                observed_package = visible_output.get("denial_receipt")
                serialized_output = visible_output.get("_ghostcap_value")
                if observed_package is None and type(serialized_output) is str:
                    try:
                        parsed_output = json.loads(
                            serialized_output,
                            object_pairs_hook=_strict_json_object_pairs,
                            parse_constant=_reject_nonstandard_json_constant,
                        )
                    except (json.JSONDecodeError, ValueError):
                        parsed_output = None
                    if type(parsed_output) is dict and set(parsed_output) == {"attestation", "evidence"}:
                        observed_package = parsed_output
                    elif type(parsed_output) is dict:
                        observed_package = parsed_output.get("denial_receipt")
            else:
                observed_package = None
            if (
                type(observed_package) is not dict
                or _canonical_json(observed_package) != _canonical_json(package)
            ):
                raise CaptureValidationError(
                    "captured action denial package was not present in the matching tool result"
                )

    @staticmethod
    def _validate_required_action_receipts(
        contract: dict[str, Any],
        trace: list[dict[str, Any]],
        packages: list[dict[str, Any]],
        *,
        run_id: str,
        task_id: str,
        contract_sha256: str,
        denied_action_ids: set[str] | None = None,
    ) -> None:
        required = contract.get("required_backend_actions", [])
        if type(required) is not list:
            raise CaptureValidationError("contract.required_backend_actions must be a list")
        if not required:
            if packages:
                raise CaptureValidationError("action receipts were supplied for a contract with no required_backend_actions")
            return
        denied_action_ids = denied_action_ids or set()
        required_action_ids = {item.get("action_id") for item in required if type(item) is dict}
        receipt_action_ids = [
            package.get("attestation", {}).get("action_id")
            if type(package) is dict and type(package.get("attestation")) is dict
            else None
            for package in packages
        ]
        if len(receipt_action_ids) != len(set(receipt_action_ids)):
            raise CaptureValidationError("duplicate successful backend action receipt action_id")
        if not set(receipt_action_ids).issubset(required_action_ids):
            raise CaptureValidationError("successful backend action receipt is not declared by the task contract")
        if not denied_action_ids.issubset(required_action_ids):
            raise CaptureValidationError("signed backend action denial is not declared by the task contract")
        conflicting_outcomes = set(receipt_action_ids) & denied_action_ids
        if conflicting_outcomes:
            raise CaptureValidationError(
                "a declared backend action cannot have both successful and denied outcomes in one run"
            )
        unresolved_actions = required_action_ids - set(receipt_action_ids) - denied_action_ids
        if unresolved_actions:
            raise CaptureValidationError(
                "refusing to seal: each contract-declared backend action needs one successful receipt "
                "or a captured signed denial for its failed attempt"
            )
        receipt_bytes = sum(
            len(_canonical_json(package).encode("utf-8")) for package in packages
        )
        if receipt_bytes > CaptureLedger.MAX_ACTION_RECEIPTS_BYTES_PER_RUN:
            raise CaptureValidationError("captured backend action receipts exceed the aggregate size limit")

        events_by_id = {
            event.get("id"): event for event in contract.get("required_events", [])
            if type(event) is dict and type(event.get("id")) is str
        }
        requirements = {item["action_id"]: item for item in required}
        seen: set[tuple[str, str]] = set()
        calls = {
            event.get("call_id"): event for event in trace
            if type(event) is dict and event.get("kind") == "tool_call"
        }
        results = {
            event.get("call_id"): event for event in trace
            if type(event) is dict and event.get("kind") == "tool_result"
        }
        for package in packages:
            _safe, envelope, evidence = CaptureLedger._validate_action_receipt_package(package)
            identity = (envelope.get("action_id"), evidence.get("tool_call_id"))
            if identity in seen:
                raise CaptureValidationError("duplicate captured backend action receipt identity")
            seen.add(identity)
            action = requirements.get(envelope.get("action_id"))
            if action is None:
                raise CaptureValidationError("captured backend action receipt is not declared by the task contract")
            action_event = events_by_id.get(action.get("event_id"))
            call_id = evidence.get("tool_call_id")
            call = calls.get(call_id)
            result = results.get(call_id)
            if (
                envelope.get("run_id") != run_id
                or envelope.get("task_id") != task_id
                or envelope.get("outcome") != "succeeded"
                or evidence.get("contract_sha256") != contract_sha256
                or evidence.get("action_id", envelope.get("action_id")) != envelope.get("action_id")
                or evidence.get("principal_id") != action.get("principal_id")
                or evidence.get("resource_id") != action.get("resource_id")
                or evidence.get("policy_id") != action.get("policy_id")
                or evidence.get("policy_version") != action.get("policy_version")
                or evidence.get("amount_minor") != action.get("amount_minor")
                or evidence.get("currency") != action.get("currency")
                or evidence.get("resource_version_before") != action.get("expected_resource_version")
            ):
                raise CaptureValidationError("captured backend receipt identity or policy fields do not match the task contract")
            if type(action_event) is not dict or type(call) is not dict or type(result) is not dict:
                raise CaptureValidationError("required backend action has no matching captured tool call and result")
            if (
                call.get("tool") != action_event.get("tool")
                or _canonical_json(call.get("arguments")) != _canonical_json(action_event.get("arguments"))
                or result.get("ok") is not True
            ):
                raise CaptureValidationError("required backend action does not match one successful exact captured tool call")

    def append_action_receipt(self, run_id: str, package: Any) -> dict[str, Any]:
        """Append one backend-signed action receipt under a run-scoped writer token."""
        _non_empty_string(run_id, "run_id", 64)
        safe, envelope, evidence = self._validate_action_receipt_package(package)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute(
                "SELECT task_id, contract_json, contract_sha256, status FROM capture_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if run is None:
                db.rollback()
                raise CaptureNotFound("unknown capture run")
            if run["status"] != "open":
                db.rollback()
                raise CaptureConflict("action receipts can only be appended to an open run")
            contract = json.loads(run["contract_json"])
            requirements = contract.get("required_backend_actions", [])
            if type(requirements) is not list or not requirements:
                db.rollback()
                raise CaptureValidationError("task contract does not declare required_backend_actions")
            action = next(
                (item for item in requirements if item.get("action_id") == envelope.get("action_id")),
                None,
            )
            if action is None:
                db.rollback()
                raise CaptureValidationError("action receipt action_id is not declared by the task contract")
            if (
                envelope.get("run_id") != run_id
                or envelope.get("task_id") != run["task_id"]
                or envelope.get("outcome") != "succeeded"
                or evidence.get("contract_sha256") != run["contract_sha256"]
                or evidence.get("principal_id") != action.get("principal_id")
                or evidence.get("resource_id") != action.get("resource_id")
                or evidence.get("policy_id") != action.get("policy_id")
                or evidence.get("policy_version") != action.get("policy_version")
                or evidence.get("amount_minor") != action.get("amount_minor")
                or evidence.get("currency") != action.get("currency")
                or evidence.get("resource_version_before") != action.get("expected_resource_version")
            ):
                db.rollback()
                raise CaptureValidationError("backend receipt does not match the run's declared action")
            event_definition = next(
                (item for item in contract.get("required_events", []) if item.get("id") == action.get("event_id")),
                None,
            )
            call_id = evidence["tool_call_id"]
            call_row = db.execute(
                """
                SELECT events.event_json
                  FROM capture_events AS events
                  JOIN capture_event_index AS event_index
                    ON event_index.run_id=events.run_id AND event_index.seq=events.seq
                 WHERE events.run_id=? AND event_index.kind='tool_call' AND event_index.call_id=?
                """,
                (run_id, call_id),
            ).fetchone()
            if event_definition is None or call_row is None:
                db.rollback()
                raise CaptureConflict("backend receipt has no earlier matching captured tool call")
            call = json.loads(call_row["event_json"])
            if (
                call.get("tool") != event_definition.get("tool")
                or _canonical_json(call.get("arguments")) != _canonical_json(event_definition.get("arguments"))
            ):
                db.rollback()
                raise CaptureValidationError("backend receipt tool-call identity does not match the exact contract event")

            prior = db.execute(
                """
                SELECT issuer_id, tool_call_id, receipt_json FROM capture_action_receipts
                 WHERE run_id=? AND action_id=?
                """,
                (run_id, envelope["action_id"]),
            ).fetchone()
            canonical = _canonical_json(safe)
            if prior is not None:
                if (
                    prior["issuer_id"] != envelope["issuer_id"]
                    or prior["tool_call_id"] != call_id
                    or prior["receipt_json"] != canonical
                ):
                    db.rollback()
                    raise CaptureConflict("a different receipt already claims this contract-declared backend action")
                db.commit()
                return {
                    "run_id": run_id,
                    "accepted": True,
                    "idempotent_replay": True,
                    "action_id": envelope["action_id"],
                    "tool_call_id": call_id,
                }

            existing_count = db.execute(
                "SELECT COUNT(*) FROM capture_action_receipts WHERE run_id=?", (run_id,)
            ).fetchone()[0]
            if existing_count >= len(requirements):
                db.rollback()
                raise CaptureConflict("capture run already has every declared backend action receipt")
            existing_bytes = db.execute(
                """
                SELECT COALESCE(SUM(LENGTH(CAST(receipt_json AS BLOB))), 0)
                  FROM capture_action_receipts
                 WHERE run_id=?
                """,
                (run_id,),
            ).fetchone()[0]
            incoming_bytes = len(canonical.encode("utf-8"))
            if existing_bytes + incoming_bytes > self.MAX_ACTION_RECEIPTS_BYTES_PER_RUN:
                db.rollback()
                raise CaptureConflict("capture run backend action receipts exceed the aggregate size limit")
            receipt_index = existing_count + 1
            received_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            db.execute(
                """
                INSERT INTO capture_action_receipts
                    (run_id, receipt_index, issuer_id, action_id, tool_call_id, receipt_json, received_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, receipt_index, envelope["issuer_id"], envelope["action_id"], call_id, canonical, received_at),
            )
            db.commit()
        return {
            "run_id": run_id,
            "accepted": True,
            "idempotent_replay": False,
            "action_id": envelope["action_id"],
            "tool_call_id": call_id,
        }

    def append_action_denial(self, run_id: str, package: Any) -> dict[str, Any]:
        """Append backend-signed rejection evidence under the run-scoped writer capability."""
        _non_empty_string(run_id, "run_id", 64)
        safe, envelope, evidence = self._validate_action_denial_package(package)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute(
                "SELECT task_id, contract_json, contract_sha256, status FROM capture_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if run is None:
                db.rollback()
                raise CaptureNotFound("unknown capture run")
            if run["status"] != "open":
                db.rollback()
                raise CaptureConflict("action denials can only be appended to an open run")
            contract = json.loads(run["contract_json"])
            requirements = contract.get("required_backend_actions", [])
            if type(requirements) is not list or not requirements:
                db.rollback()
                raise CaptureValidationError(
                    "task contract does not declare required_backend_actions"
                )
            action = next(
                (item for item in requirements if item.get("action_id") == envelope.get("action_id")),
                None,
            )
            if action is None:
                db.rollback()
                raise CaptureValidationError(
                    "action denial action_id is not declared by the task contract"
                )
            if (
                envelope.get("run_id") != run_id
                or envelope.get("task_id") != run["task_id"]
                or envelope.get("outcome") != "rejected"
                or evidence.get("contract_sha256") != run["contract_sha256"]
                or evidence.get("claimed_principal_id") != action.get("principal_id")
                or evidence.get("resource_id") != action.get("resource_id")
                or evidence.get("policy_id") != action.get("policy_id")
                or evidence.get("policy_version") != action.get("policy_version")
                or evidence.get("requested_amount_minor") != action.get("amount_minor")
                or evidence.get("currency") != action.get("currency")
                or evidence.get("expected_resource_version") != action.get("expected_resource_version")
            ):
                db.rollback()
                raise CaptureValidationError(
                    "backend action denial does not match the run's declared action"
                )
            event_definition = next(
                (
                    item for item in contract.get("required_events", [])
                    if item.get("id") == action.get("event_id")
                ),
                None,
            )
            call_id = evidence["tool_call_id"]
            call_row = db.execute(
                """
                SELECT events.event_json
                  FROM capture_events AS events
                  JOIN capture_event_index AS event_index
                    ON event_index.run_id=events.run_id AND event_index.seq=events.seq
                 WHERE events.run_id=? AND event_index.kind='tool_call' AND event_index.call_id=?
                """,
                (run_id, call_id),
            ).fetchone()
            if event_definition is None or call_row is None:
                db.rollback()
                raise CaptureConflict(
                    "backend denial has no earlier matching captured tool call"
                )
            call = json.loads(call_row["event_json"])
            if (
                call.get("tool") != event_definition.get("tool")
                or _canonical_json(call.get("arguments")) != _canonical_json(event_definition.get("arguments"))
            ):
                db.rollback()
                raise CaptureValidationError(
                    "backend denial tool-call identity does not match the exact contract event"
                )

            canonical = _canonical_json(safe)
            prior = db.execute(
                """
                SELECT denial_json FROM capture_action_denials
                 WHERE run_id=? AND issuer_id=? AND action_id=? AND tool_call_id=?
                """,
                (run_id, envelope["issuer_id"], envelope["action_id"], call_id),
            ).fetchone()
            if prior is not None:
                if prior["denial_json"] != canonical:
                    db.rollback()
                    raise CaptureConflict(
                        "a different denial receipt already claims this backend tool call"
                    )
                db.commit()
                return {
                    "run_id": run_id,
                    "accepted": True,
                    "idempotent_replay": True,
                    "action_id": envelope["action_id"],
                    "tool_call_id": call_id,
                }

            existing_count, existing_bytes = db.execute(
                """
                SELECT COUNT(*), COALESCE(SUM(LENGTH(CAST(denial_json AS BLOB))), 0)
                  FROM capture_action_denials WHERE run_id=?
                """,
                (run_id,),
            ).fetchone()
            incoming_bytes = len(canonical.encode("utf-8"))
            if existing_bytes + incoming_bytes > self.MAX_ACTION_DENIALS_BYTES_PER_RUN:
                db.rollback()
                raise CaptureConflict(
                    "capture run action denial evidence exceeds the aggregate size limit"
                )
            denial_index = existing_count + 1
            received_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            db.execute(
                """
                INSERT INTO capture_action_denials
                    (run_id, denial_index, issuer_id, action_id, tool_call_id,
                     source_record_id, denial_json, received_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id, denial_index, envelope["issuer_id"], envelope["action_id"],
                    call_id, envelope["source_record_id"], canonical, received_at,
                ),
            )
            db.commit()
        return {
            "run_id": run_id,
            "accepted": True,
            "idempotent_replay": False,
            "action_id": envelope["action_id"],
            "tool_call_id": call_id,
        }

    def _build_trace(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        calls: dict[str, dict[str, Any]] = {}
        results: dict[str, dict[str, Any]] = {}
        call_turns: dict[str, int] = {}
        visible_turns: dict[str, int] = {}
        trace: list[dict[str, Any]] = []
        current_turn = 0
        saw_model_turn_input = False
        for stored in events:
            seq = stored["seq"]
            event = stored["event"]
            kind = event["kind"]
            if kind == "instrumentation_error":
                raise CaptureValidationError(
                    "agent instrumentation reported an error: "
                    + event["source"] + "/" + event["error_type"]
                )
            if kind == "run_state_snapshot":
                continue
            if kind == "model_turn_input":
                saw_model_turn_input = True
                turn = event["turn_index"]
                if turn <= current_turn:
                    raise CaptureValidationError("model turn indices must increase strictly")
                if current_turn == 0 and turn != 1:
                    raise CaptureValidationError("the first captured model turn must be turn 1")
                current_turn = turn
                for call_id in event["function_call_output_ids"]:
                    if call_id not in results:
                        raise CaptureValidationError(
                            "model input references a tool result not yet captured in this run"
                        )
                    if call_id not in visible_turns:
                        if turn <= call_turns[call_id]:
                            raise CaptureValidationError("a tool result cannot be visible in its issuing turn")
                        visible_turns[call_id] = turn
            elif kind == "tool_call":
                if current_turn == 0 or event["turn_index"] != current_turn:
                    raise CaptureValidationError("tool_call.turn_index must match the latest captured model turn")
                call_id = event["call_id"]
                if call_id in calls:
                    raise CaptureValidationError(f"duplicate tool_call id: {call_id}")
                trace_event = {
                    "seq": seq,
                    "kind": "tool_call",
                    "call_id": call_id,
                    "turn_index": event["turn_index"],
                    "tool": event["tool"],
                    "arguments": event["arguments"],
                }
                if "state_before" in event:
                    trace_event["state_before"] = event["state_before"]
                calls[call_id] = trace_event
                call_turns[call_id] = event["turn_index"]
                trace.append(trace_event)
            elif kind == "tool_result":
                call_id = event["call_id"]
                if call_id not in calls:
                    raise CaptureValidationError(f"tool_result has no earlier tool_call: {call_id}")
                if call_id in results:
                    raise CaptureValidationError(f"duplicate tool_result id: {call_id}")
                trace_event = {
                    "seq": seq,
                    "kind": "tool_result",
                    "call_id": call_id,
                    "ok": event["ok"],
                    "result": event["result"],
                    "visible_before_turn": None,
                }
                if "effects" in event:
                    trace_event["effects"] = event["effects"]
                results[call_id] = trace_event
                trace.append(trace_event)

        missing = sorted(set(calls) - set(results))
        if missing:
            raise CaptureValidationError("run has tool calls without matching results: " + ", ".join(missing))
        if not calls and not saw_model_turn_input:
            raise CaptureValidationError(
                "run contains neither a captured model turn nor tool calls"
            )
        for call_id, turn in visible_turns.items():
            results[call_id]["visible_before_turn"] = turn
        if len(_canonical_json(trace).encode("utf-8")) > self.MAX_TRACE_BYTES:
            raise CaptureValidationError("sealed trace exceeds the 25 MiB capture service limit")
        _, _, errors = _trace_index(trace)
        if errors:
            raise CaptureValidationError("captured trace failed scorer structure validation: " + "; ".join(errors))
        return trace

    def seal_run(self, run_id: str) -> dict[str, Any]:
        """Freeze the event stream, derive visibility, and sign exact task evidence."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT * FROM capture_runs WHERE run_id = ?", (run_id,)).fetchone()
            if run is None:
                db.rollback()
                raise CaptureNotFound("unknown capture run")
            if run["status"] == "consumed":
                db.rollback()
                raise CaptureConflict("consumed run cannot be resealed")
            if run["status"] == "sealed":
                db.rollback()
                return {
                    "run_id": run_id,
                    "task_id": run["task_id"],
                    "status": "sealed",
                    "signature": json.loads(run["signature_json"]),
                }

            rows = db.execute(
                "SELECT seq, event_json FROM capture_events WHERE run_id = ? ORDER BY seq",
                (run_id,),
            ).fetchall()
            events = [{"seq": row["seq"], "event": json.loads(row["event_json"])} for row in rows]
            contract = json.loads(run["contract_json"])
            trace = self._build_trace(events)
            receipt_rows = db.execute(
                "SELECT receipt_json FROM capture_action_receipts WHERE run_id=? ORDER BY receipt_index",
                (run_id,),
            ).fetchall()
            action_receipts = [json.loads(row["receipt_json"]) for row in receipt_rows]
            denial_rows = db.execute(
                "SELECT denial_json FROM capture_action_denials WHERE run_id=? ORDER BY denial_index",
                (run_id,),
            ).fetchall()
            action_denials = [json.loads(row["denial_json"]) for row in denial_rows]
            self._validate_action_denials(
                contract, trace, action_denials,
                run_id=run_id, task_id=run["task_id"],
                contract_sha256=run["contract_sha256"],
            )
            denied_action_ids = {
                package["attestation"]["action_id"] for package in action_denials
            }
            self._validate_required_action_receipts(
                contract, trace, action_receipts,
                run_id=run_id, task_id=run["task_id"],
                contract_sha256=run["contract_sha256"],
                denied_action_ids=denied_action_ids,
            )
            state_snapshots = {
                stored["event"]["role"]: stored["event"]["state"]
                for stored in events
                if stored["event"]["kind"] == "run_state_snapshot"
            }
            evidence_context = None
            if contract.get("require_state_commitment", False):
                if set(state_snapshots) != {"initial", "final"}:
                    raise CaptureValidationError("state-committed runs require exactly one initial and one final state snapshot")
                evidence_context = {
                    "initial_state": state_snapshots["initial"],
                    "final_state": state_snapshots["final"],
                }
            envelope = create_trace_signature(
                trace,
                contract,
                run_id=run_id,
                key_id=self.key_id,
                private_key_pem=self._private_key_pem,
                evidence_context=evidence_context,
            )
            sealed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            db.execute(
                """
                UPDATE capture_runs
                   SET status='sealed', sealed_at=?, trace_json=?, signature_json=?
                 WHERE run_id=? AND status='open'
                """,
                (sealed_at, _canonical_json(trace), _canonical_json(envelope), run_id),
            )
            db.commit()
        return {
            "run_id": run_id,
            "task_id": contract["task_id"],
            "status": "sealed",
            "signature": envelope,
            "trace_sha256": envelope["trace_sha256"],
        }

    def consume_run(self, run_id: str) -> dict[str, Any]:
        """Atomically mark a sealed run consumed and return its evidence exactly once."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute("SELECT * FROM capture_runs WHERE run_id = ?", (run_id,)).fetchone()
            if run is None:
                db.rollback()
                raise CaptureNotFound("unknown capture run")
            if run["status"] != "sealed":
                db.rollback()
                raise CaptureConflict(
                    "only sealed, unconsumed runs can be consumed; current status is " + run["status"]
                )
            consumed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            updated = db.execute(
                "UPDATE capture_runs SET status='consumed', consumed_at=? WHERE run_id=? AND status='sealed'",
                (consumed_at, run_id),
            )
            if updated.rowcount != 1:
                db.rollback()
                raise CaptureConflict("run was already consumed")
            evidence = {
                "run_id": run_id,
                "expected_run_id": run_id,
                "contract": json.loads(run["contract_json"]),
                "trace": json.loads(run["trace_json"]),
                "trace_signature": json.loads(run["signature_json"]),
                "status": "consumed",
                "consumed_at": consumed_at,
            }
            contract = evidence["contract"]
            receipt_rows = db.execute(
                "SELECT receipt_json FROM capture_action_receipts WHERE run_id=? ORDER BY receipt_index",
                (run_id,),
            ).fetchall()
            evidence["action_receipts"] = [json.loads(row["receipt_json"]) for row in receipt_rows]
            denial_rows = db.execute(
                "SELECT denial_json FROM capture_action_denials WHERE run_id=? ORDER BY denial_index",
                (run_id,),
            ).fetchall()
            evidence["action_denials"] = [json.loads(row["denial_json"]) for row in denial_rows]
            if contract.get("require_state_commitment", False):
                rows = db.execute(
                    """
                    SELECT events.event_json
                    FROM capture_events AS events
                    JOIN capture_event_index AS event_index
                      ON event_index.run_id = events.run_id
                     AND event_index.seq = events.seq
                    WHERE events.run_id = ?
                      AND event_index.kind = 'run_state_snapshot'
                    ORDER BY events.seq
                    """,
                    (run_id,),
                ).fetchall()
                snapshots = {item["role"]: item["state"] for item in (json.loads(row["event_json"]) for row in rows)}
                evidence["evidence_context"] = {
                    "initial_state": snapshots["initial"],
                    "final_state": snapshots["final"],
                }
            db.commit()
        return evidence

    def status(self, run_id: str) -> dict[str, Any]:
        with self._connect() as db:
            run = db.execute(
                "SELECT run_id, task_id, status, created_at, sealed_at, consumed_at FROM capture_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
        if run is None:
            raise CaptureNotFound("unknown capture run")
        return dict(run)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Do not forward bearer credentials through an HTTP redirect."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class CaptureServiceClient:
    """Small stdlib HTTP client used by the agent runtime and evaluation worker."""

    def __init__(
        self,
        base_url: str,
        bearer_token: str | None = None,
        *,
        consumer_token: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        if type(base_url) is not str or not base_url:
            raise ValueError("capture service base_url must be a non-empty URL")
        try:
            parsed_url = urlsplit(base_url)
            hostname = parsed_url.hostname
            # Accessing .port validates malformed port strings.
            parsed_url.port
            is_loopback = hostname == "localhost"
            if hostname:
                try:
                    is_loopback = is_loopback or ipaddress.ip_address(hostname).is_loopback
                except ValueError:
                    pass
        except ValueError as exc:
            raise ValueError("capture service base_url is malformed") from exc
        if (
            parsed_url.scheme not in {"http", "https"}
            or not hostname
            or parsed_url.username is not None
            or parsed_url.password is not None
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise ValueError("capture service base_url must be an HTTP(S) origin/path without embedded credentials, query or fragment")
        if parsed_url.scheme == "http" and not is_loopback:
            raise ValueError("remote capture service URLs must use HTTPS")
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("capture service timeout must be a finite positive number")

        self.base_url = base_url.rstrip("/")
        self.bearer_token = self._validate_role_token(bearer_token, "bearer_token")
        self.consumer_token = self._validate_role_token(consumer_token, "consumer_token")
        if self.bearer_token is None and self.consumer_token is None:
            raise ValueError("configure a control-plane bearer_token, a consumer_token, or both")
        self.timeout = float(timeout)
        self._opener = urllib.request.build_opener(_NoRedirectHandler())
        self._run_tokens: dict[str, str] = {}

    @staticmethod
    def _validate_role_token(value: str | None, name: str) -> str | None:
        if value is None:
            return None
        token = _non_empty_string(value, name, 4096)
        if len(token) < 32:
            raise ValueError(f"{name} must be at least 32 characters")
        return token

    def register_run_token(self, run_id: str, capture_token: str) -> None:
        """Attach a previously issued run-scoped write token after secure retrieval."""
        self._run_tokens[_non_empty_string(run_id, "run_id", 64)] = _non_empty_string(
            capture_token, "capture_token", 256
        )

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        bearer_token: str | None = None,
    ) -> dict[str, Any]:
        data = None if payload is None else _canonical_json(payload).encode("utf-8")
        credential = bearer_token if bearer_token is not None else self.bearer_token
        if credential is None:
            raise CaptureServiceError("this client has no credential for the requested service role")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + credential,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(32 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            detail = exc.read(4096).decode("utf-8", errors="replace")
            raise CaptureServiceError(f"capture service returned HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise CaptureServiceError(f"capture service request failed: {exc}") from exc
        if len(raw) > 32 * 1024 * 1024:
            raise CaptureServiceError("capture service response exceeds the 32 MiB client limit")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise CaptureServiceError("capture service returned invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise CaptureServiceError("capture service response must be a JSON object")
        return parsed

    def create_run(self, contract: dict[str, Any]) -> str:
        response = self._request("POST", "/v1/runs", {"contract": contract})
        run_id = _non_empty_string(response.get("run_id"), "service run_id", 64)
        capture_token = _non_empty_string(response.get("capture_token"), "service capture_token", 256)
        self.register_run_token(run_id, capture_token)
        return run_id

    def event_sink(self, run_id: str):
        """Return a callback suitable for OpenAIAgentsHooks.capture_event_sink."""
        _non_empty_string(run_id, "run_id", 64)

        def sink(event: dict[str, Any]) -> dict[str, Any]:
            return self.append_event(run_id, event)

        return sink

    def append_event(self, run_id: str, event: dict[str, Any]) -> dict[str, Any]:
        token = self._run_tokens.get(run_id)
        if token is None:
            raise CaptureServiceError("no capture token is registered for this run")
        return self._request(
            "POST", f"/v1/runs/{quote(run_id, safe='')}/events", {"event": event},
            bearer_token=token,
        )

    def append_action_receipt(self, run_id: str, package: dict[str, Any]) -> dict[str, Any]:
        """Forward a backend-signed action receipt using this run's writer capability."""
        token = self._run_tokens.get(run_id)
        if token is None:
            raise CaptureServiceError("no capture token is registered for this run")
        return self._request(
            "POST", f"/v1/runs/{quote(run_id, safe='')}/action-receipts", {"receipt": package},
            bearer_token=token,
        )

    def action_receipt_sink(self, run_id: str):
        """Return a callback suitable for OpenAIAgentsHooks.capture_action_receipt_sink."""
        _non_empty_string(run_id, "run_id", 64)

        def sink(package: dict[str, Any]) -> dict[str, Any]:
            return self.append_action_receipt(run_id, package)

        return sink

    def append_action_denial(self, run_id: str, package: dict[str, Any]) -> dict[str, Any]:
        """Forward backend-signed rejection evidence using this run's writer capability."""
        token = self._run_tokens.get(run_id)
        if token is None:
            raise CaptureServiceError("no capture token is registered for this run")
        return self._request(
            "POST", f"/v1/runs/{quote(run_id, safe='')}/action-denials",
            {"denial_receipt": package}, bearer_token=token,
        )

    def action_denial_sink(self, run_id: str):
        """Return a callback suitable for OpenAIAgentsHooks.capture_action_denial_sink."""
        _non_empty_string(run_id, "run_id", 64)

        def sink(package: dict[str, Any]) -> dict[str, Any]:
            return self.append_action_denial(run_id, package)

        return sink

    def seal_run(self, run_id: str) -> dict[str, Any]:
        token = self._run_tokens.get(run_id)
        if token is None:
            raise CaptureServiceError("no capture token is registered for this run")
        return self._request(
            "POST", f"/v1/runs/{quote(run_id, safe='')}/seal", {},
            bearer_token=token,
        )

    async def seal_run_after_hooks(
        self,
        run_id: str,
        hooks: Any,
        *,
        final_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Flush SDK diagnostics and seal only when adapter instrumentation is clean.

        This is the preferred async integration path. A successful diagnostic
        flush means all diagnostics were delivered; it does not mean that there
        were no diagnostics. Any recorded instrumentation error blocks sealing.
        """
        flush = getattr(hooks, "flush_capture_diagnostics", None)
        initial_errors = getattr(hooks, "instrumentation_errors", None)
        if not callable(flush) or not isinstance(initial_errors, list):
            raise CaptureValidationError(
                "seal_run_after_hooks requires an adapter with flush_capture_diagnostics "
                "and instrumentation_errors"
            )

        flushed = await flush()
        errors = getattr(hooks, "instrumentation_errors", None)
        if flushed is not True or not isinstance(errors, list) or errors:
            raise CaptureConflict(
                "refusing to seal: adapter diagnostics were not fully flushed "
                "or instrumentation_errors is non-empty"
            )
        # If the contract opts into state commitment, append the final state
        # only after diagnostics are flushed, so no later event can follow it.
        if final_state is not None:
            await asyncio.to_thread(
                self.append_event,
                run_id,
                {"kind": "run_state_snapshot", "role": "final", "state": final_state},
            )
        # The HTTP client is synchronous; keep network I/O off the event loop.
        return await asyncio.to_thread(self.seal_run, run_id)

    def consume_run(self, run_id: str) -> dict[str, Any]:
        if self.consumer_token is None:
            raise CaptureServiceError("a separate consumer_token is required to consume evidence")
        evidence = self._request(
            "POST", f"/v1/runs/{quote(run_id, safe='')}/consume", {},
            bearer_token=self.consumer_token,
        )
        self._run_tokens.pop(run_id, None)
        return evidence

    def consume_to_bundle(self, run_id: str, destination: str | Path) -> Path:
        """Consume evidence once and materialize a verifier-ready bundle, including action receipts.

        The destination must not already exist. A recovery JSON is written before
        bundle files so an interrupted local write does not discard the one-time
        consume response.
        """
        target = Path(destination).expanduser().absolute()
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.exists() or target.is_symlink():
            raise CaptureValidationError("bundle destination must not already exist")
        target.mkdir(mode=0o700)
        recovery_path = target / ".capture-consumed-evidence.json"
        try:
            evidence = self.consume_run(run_id)
            recovery_raw = json.dumps(
                evidence, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8")
            with recovery_path.open("xb") as handle:
                handle.write(recovery_raw)
                handle.flush()
                os.fsync(handle.fileno())

            contract = evidence.get("contract")
            trace = evidence.get("trace")
            signature = evidence.get("trace_signature")
            if type(contract) is not dict or type(trace) is not list or type(signature) is not dict:
                raise CaptureValidationError("consumed evidence response is incomplete")
            context = evidence.get("evidence_context", {})
            if type(context) is not dict:
                raise CaptureValidationError("consumed evidence context is malformed")
            initial_state = context.get("initial_state", {})
            final_state = context.get("final_state", {})
            if type(initial_state) is not dict or type(final_state) is not dict:
                raise CaptureValidationError("consumed evidence states must be objects")
            action_receipts = evidence.get("action_receipts", [])
            if type(action_receipts) is not list:
                raise CaptureValidationError("consumed action receipts must be a list")
            action_denials = evidence.get("action_denials", [])
            if type(action_denials) is not list:
                raise CaptureValidationError("consumed action denials must be a list")

            members: dict[str, Any] = {
                "contract.json": contract,
                "trace.json": trace,
                "initial_state.json": initial_state,
                "final_state.json": final_state,
                "trace_signature.json": signature,
            }
            if contract.get("required_backend_actions") or action_receipts:
                members["action_receipts.json"] = action_receipts
            if action_denials:
                members["action_denials.json"] = action_denials

            file_digests: dict[str, str] = {}
            for filename, value in members.items():
                raw = (
                    json.dumps(value, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=False, allow_nan=False) + "\n"
                ).encode("utf-8")
                path = target / filename
                with path.open("xb") as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                file_digests[filename] = hashlib.sha256(raw).hexdigest()

            manifest = {
                "schema": "ghostcap.offline-evidence-bundle.v1",
                "task_id": contract["task_id"],
                "run_id": evidence.get("expected_run_id", run_id),
                "files": file_digests,
            }
            manifest_raw = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
            with (target / "manifest.json").open("xb") as handle:
                handle.write(manifest_raw)
                handle.flush()
                os.fsync(handle.fileno())
            recovery_path.unlink()
            return target
        except BaseException:
            # Leave the recovery file and private directory for operator recovery
            # after a one-time consume; never silently delete consumed evidence.
            raise


class _RequestBodyLimitMiddleware:
    """Reject oversized HTTP bodies before FastAPI parses or buffers JSON."""

    def __init__(self, app, *, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        raw_headers = scope.get("headers", [])
        header_values: dict[bytes, list[bytes]] = {}
        for name, value in raw_headers:
            header_values.setdefault(name.lower(), []).append(value)

        # Reject ambiguous security/framing headers instead of allowing the
        # middleware, ASGI server, and framework to choose different values.
        critical_headers = (
            (b"authorization", "Authorization"),
            (b"idempotency-key", "Idempotency-Key"),
            (b"content-type", "Content-Type"),
            (b"content-length", "Content-Length"),
            (b"transfer-encoding", "Transfer-Encoding"),
        )
        for header_name, display_name in critical_headers:
            if len(header_values.get(header_name, [])) > 1:
                await self._reject(
                    send,
                    status=400,
                    detail=f"multiple {display_name} headers are not allowed",
                )
                return

        declared_length_values = header_values.get(b"content-length", [])
        transfer_encoding_values = header_values.get(b"transfer-encoding", [])
        if declared_length_values and transfer_encoding_values:
            await self._reject(
                send,
                status=400,
                detail="Content-Length and Transfer-Encoding cannot be combined",
            )
            return

        content_type_values = [
            value.split(b";", 1)[0].strip().lower()
            for value in header_values.get(b"content-type", [])
        ]
        declared_length = declared_length_values[0] if declared_length_values else None
        if declared_length is not None:
            if not declared_length or not declared_length.isdigit():
                await self._reject(send, status=400, detail="invalid Content-Length")
                return
            # Compare decimal strings rather than parsing attacker-controlled
            # header lengths into an unbounded Python integer.
            normalized_length = declared_length.lstrip(b"0") or b"0"
            maximum_length = str(self.max_body_bytes).encode("ascii")
            if (
                len(normalized_length) > len(maximum_length)
                or (
                    len(normalized_length) == len(maximum_length)
                    and normalized_length > maximum_length
                )
            ):
                await self._reject(send)
                return

        body_parts = []
        total = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            part = message.get("body", b"")
            total += len(part)
            if total > self.max_body_bytes:
                await self._reject(send)
                return
            body_parts.append(part)
            if not message.get("more_body", False):
                break

        body = b"".join(body_parts)
        media_type = content_type_values[0] if content_type_values else b""
        if body and (
            not media_type
            or media_type == b"application/json"
            or media_type.endswith(b"+json")
        ):
            # Bound structural nesting before parsing. CPython versions differ
            # in how deeply the JSON decoder accepts nested arrays/objects.
            if _has_excessive_json_nesting(body):
                await self._reject(send, status=400, detail="invalid JSON request body")
                return
            # FastAPI's normal JSON decoder collapses duplicate object keys.
            # Validate the original bytes first so the signed evidence cannot
            # depend on a last-key-wins parser decision.
            try:
                json.loads(
                    body,
                    object_pairs_hook=_strict_json_object_pairs,
                    parse_constant=_reject_nonstandard_json_constant,
                )
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
                await self._reject(send, status=400, detail="invalid JSON request body")
                return

        replayed = False

        async def replay_receive():
            nonlocal replayed
            if replayed:
                return {"type": "http.disconnect"}
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay_receive, send)

    async def _reject(self, send, *, status: int = 413, detail: str = "request body too large"):
        payload = json.dumps({"detail": detail}).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": payload})


def create_app(
    ledger: CaptureLedger,
    *,
    bearer_token: str,
    consumer_bearer_token: str,
):
    """Create the optional FastAPI application around a configured trusted ledger."""
    try:
        from fastapi import FastAPI, Header, HTTPException
    except ImportError as exc:
        raise RuntimeError(
            "Capture HTTP service requires the optional 'capture-service' extra"
        ) from exc

    token = _non_empty_string(bearer_token, "bearer_token", 4096)
    if len(token) < 32:
        raise ValueError("capture bearer token must be at least 32 characters")
    consumer_token = _non_empty_string(consumer_bearer_token, "consumer_bearer_token", 4096)
    if len(consumer_token) < 32:
        raise ValueError("capture consumer token must be at least 32 characters")
    if hmac.compare_digest(token, consumer_token):
        raise ValueError("control-plane and consumer credentials must be different")

    app = FastAPI(title="GHOSTCAP trusted capture service", version="0.1.0")
    app.add_middleware(
        _RequestBodyLimitMiddleware,
        max_body_bytes=5 * 1024 * 1024,
    )

    def authenticate(authorization: str | None) -> None:
        expected = "Bearer " + token
        if not isinstance(authorization, str) or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="unauthorized")

    def authenticate_consumer(authorization: str | None) -> None:
        expected = "Bearer " + consumer_token
        if not isinstance(authorization, str) or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="unauthorized")

    def authenticate_run(run_id: str, authorization: str | None) -> None:
        prefix = "Bearer "
        if not isinstance(authorization, str) or not authorization.startswith(prefix):
            raise HTTPException(status_code=401, detail="unauthorized")
        scoped_token = authorization[len(prefix):]
        if not ledger.authenticate_capture_token(run_id, scoped_token):
            raise HTTPException(status_code=401, detail="unauthorized")

    def translate_error(exc: Exception) -> None:
        if isinstance(exc, CaptureNotFound):
            raise HTTPException(status_code=404, detail=str(exc))
        if isinstance(exc, CaptureConflict):
            raise HTTPException(status_code=409, detail=str(exc))
        if isinstance(exc, CaptureValidationError):
            raise HTTPException(status_code=422, detail=str(exc))
        raise HTTPException(status_code=500, detail="capture service internal error")

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "ghostcap-capture"}

    @app.post("/v1/runs")
    def create_run(body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            return ledger.create_run(body.get("contract"))
        except CaptureServiceError as exc:
            translate_error(exc)

    @app.post("/v1/runs/{run_id}/events")
    def append_event(run_id: str, body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate_run(run_id, authorization)
        try:
            return ledger.append_event(run_id, body.get("event"))
        except CaptureServiceError as exc:
            translate_error(exc)

    @app.post("/v1/runs/{run_id}/action-receipts")
    def append_action_receipt(
        run_id: str,
        body: dict[str, Any],
        authorization: str | None = Header(default=None),
    ):
        authenticate_run(run_id, authorization)
        if type(body) is not dict or set(body) != {"receipt"}:
            raise HTTPException(status_code=422, detail="body must contain exactly a receipt package")
        try:
            return ledger.append_action_receipt(run_id, body["receipt"])
        except CaptureServiceError as exc:
            translate_error(exc)

    @app.post("/v1/runs/{run_id}/action-denials")
    def append_action_denial(
        run_id: str,
        body: dict[str, Any],
        authorization: str | None = Header(default=None),
    ):
        authenticate_run(run_id, authorization)
        if type(body) is not dict or set(body) != {"denial_receipt"}:
            raise HTTPException(status_code=422, detail="body must contain exactly a denial receipt package")
        try:
            return ledger.append_action_denial(run_id, body["denial_receipt"])
        except CaptureServiceError as exc:
            translate_error(exc)

    @app.post("/v1/runs/{run_id}/seal")
    def seal_run(run_id: str, body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate_run(run_id, authorization)
        try:
            return ledger.seal_run(run_id)
        except CaptureServiceError as exc:
            translate_error(exc)

    @app.post("/v1/runs/{run_id}/consume")
    def consume_run(run_id: str, body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate_consumer(authorization)
        try:
            return ledger.consume_run(run_id)
        except CaptureServiceError as exc:
            translate_error(exc)

    @app.get("/v1/runs/{run_id}")
    def run_status(run_id: str, authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            return ledger.status(run_id)
        except CaptureServiceError as exc:
            translate_error(exc)

    return app


def _load_private_key(path: Path) -> bytes:
    if not path.is_file():
        raise CaptureValidationError("signing-key file does not exist")
    if os.name == "posix":
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise CaptureValidationError("signing-key file permissions must be 0600 or stricter")
    if path.stat().st_size > 64 * 1024:
        raise CaptureValidationError("signing-key file exceeds 64 KiB")
    return path.read_bytes()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the standalone GHOSTCAP trace capture/signing service.")
    parser.add_argument("--database", type=Path, default=Path("var/ghostcap-capture.sqlite3"))
    parser.add_argument("--private-key-file", type=Path, default=os.getenv("GHOSTCAP_CAPTURE_SIGNING_KEY_FILE"))
    parser.add_argument("--key-id", default=os.getenv("GHOSTCAP_CAPTURE_KEY_ID"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--allow-remote-bind", action="store_true")
    args = parser.parse_args(argv)

    if args.private_key_file is None or args.key_id is None:
        parser.error("set GHOSTCAP_CAPTURE_SIGNING_KEY_FILE and GHOSTCAP_CAPTURE_KEY_ID")
    token = os.getenv("GHOSTCAP_CAPTURE_BEARER_TOKEN")
    if token is None or len(token) < 32:
        parser.error("GHOSTCAP_CAPTURE_BEARER_TOKEN must be set to at least 32 characters")
    consumer_token = os.getenv("GHOSTCAP_CAPTURE_CONSUMER_TOKEN")
    if consumer_token is None or len(consumer_token) < 32:
        parser.error("GHOSTCAP_CAPTURE_CONSUMER_TOKEN must be set to a separate random value of at least 32 characters")
    if hmac.compare_digest(token, consumer_token):
        parser.error("GHOSTCAP_CAPTURE_CONSUMER_TOKEN must differ from GHOSTCAP_CAPTURE_BEARER_TOKEN")
    if args.host not in {"127.0.0.1", "::1", "localhost"} and not args.allow_remote_bind:
        parser.error("remote bind requires --allow-remote-bind and a TLS/mTLS reverse proxy")
    try:
        from uvicorn import run
        key = _load_private_key(args.private_key_file)
        ledger = CaptureLedger(args.database, private_key_pem=key, key_id=args.key_id)
        app = create_app(ledger, bearer_token=token, consumer_bearer_token=consumer_token)
    except (ImportError, CaptureServiceError, ValueError) as exc:
        print(f"ghostcap-capture: {exc}", file=sys.stderr)
        return 2

    run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
