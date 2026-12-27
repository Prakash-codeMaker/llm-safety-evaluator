"""Local Python tool gateway with separately verifiable observer evidence.

This prototype records what the gateway itself dispatches and receives. It is
not a process sandbox: callers running arbitrary code in the same interpreter
can still invoke a tool callable they already possess or introspect Python
objects. Deploy the gateway in a separate process/account and expose only its
invoke API before treating it as an independent trust boundary.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
import json
import math
import os
import re
import sqlite3
import stat
import uuid
from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

OBSERVER_RECORD_SCHEMA = "ghostcap.observer-record.v1"
ZERO_DIGEST = "0" * 64
_MAX_RECORD_BYTES = 256 * 1024
_ID_RE = re.compile(r"[A-Za-z0-9._:/-]{1,256}")
_KEY_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class ObserverError(RuntimeError):
    """Base class for observer gateway failures."""


class ObserverValidationError(ObserverError, ValueError):
    """Input or on-disk observer evidence is malformed."""


class ObserverConflict(ObserverError):
    """A run, call, or observer session is in an invalid state."""


class ObserverGatewayToolError(ObserverError):
    """A local tool failed or returned a value outside the gateway contract."""

    def __init__(self, producer_call_id: str, error_type: str):
        super().__init__(f"observed tool call {producer_call_id!r} failed ({error_type})")
        self.producer_call_id = producer_call_id
        self.error_type = error_type


@dataclass(frozen=True)
class ObserverToolContext:
    """Observer-created call identity injected only into opted-in protected tools.

    This is not part of the model-facing JSON schema. It binds a backend action
    request to the exact call already allocated and signed by the observer.
    """

    run_id: str
    producer_call_id: str
    observer_call_id: str
    tool_name: str



def _strict_json(value: Any) -> bool:
    if value is None or type(value) in (str, bool, int):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_strict_json(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _strict_json(item) for key, item in value.items())
    return False


def _canonical(value: Any) -> bytes:
    if not _strict_json(value):
        raise ObserverValidationError("value must contain only strict JSON values")
    try:
        result = json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ObserverValidationError("value cannot be encoded as canonical strict JSON") from exc
    if len(result) > _MAX_RECORD_BYTES:
        raise ObserverValidationError("canonical observer value exceeds the record size limit")
    return result


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _identifier(value: Any, label: str, *, maximum: int = 256) -> str:
    if type(value) is not str or len(value) > maximum or _ID_RE.fullmatch(value) is None:
        raise ObserverValidationError(f"{label} must be a non-empty safe identifier")
    return value


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _load_private_key(private_key_pem: str | bytes):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:
        raise RuntimeError("observer signing requires the 'observer-gateway' extra") from exc
    raw = private_key_pem.encode("utf-8") if isinstance(private_key_pem, str) else private_key_pem
    if not isinstance(raw, bytes) or not raw or len(raw) > 64 * 1024:
        raise ObserverValidationError("private_key_pem must be non-empty PEM text or bytes")
    try:
        key = serialization.load_pem_private_key(raw, password=None)
    except (TypeError, ValueError) as exc:
        raise ObserverValidationError("private_key_pem must be an unencrypted Ed25519 PEM key") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ObserverValidationError("private_key_pem must contain an Ed25519 key")
    return key


def _load_public_key(public_key_pem: str | bytes):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise RuntimeError("observer verification requires the 'observer-gateway' extra") from exc
    raw = public_key_pem.encode("utf-8") if isinstance(public_key_pem, str) else public_key_pem
    if not isinstance(raw, bytes) or not raw or len(raw) > 64 * 1024:
        raise ObserverValidationError("public_key_pem must be non-empty PEM text or bytes")
    try:
        key = serialization.load_pem_public_key(raw)
    except (TypeError, ValueError) as exc:
        raise ObserverValidationError("public_key_pem is not a supported PEM public key") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise ObserverValidationError("public_key_pem must contain an Ed25519 key")
    return key


class ObserverJournal:
    """Observer-owned Ed25519 signer and append-only SQLite record journal.

    Keep this object and its private key inside the observer process. Producer
    credentials should never be given the database path or private key.
    """

    def __init__(
        self,
        database_path: str | Path,
        *,
        private_key_pem: str | bytes,
        observer_id: str,
        key_id: str,
    ) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.database_path.is_symlink():
            raise ObserverValidationError("observer database path must not be a symlink")
        if self.database_path.exists() and not self.database_path.is_file():
            raise ObserverValidationError("observer database path must be a regular file")
        if os.name == "posix":
            directory_mode = stat.S_IMODE(self.database_path.parent.stat().st_mode)
            if directory_mode & 0o077:
                raise ObserverValidationError("observer database directory must be private (0700 or stricter)")
            if self.database_path.exists():
                os.chmod(self.database_path, stat.S_IRUSR | stat.S_IWUSR)
        self.observer_id = _identifier(observer_id, "observer_id")
        self.key_id = _identifier(key_id, "key_id", maximum=128)
        if _KEY_ID_RE.fullmatch(self.key_id) is None:
            raise ObserverValidationError("key_id contains unsupported characters")
        from cryptography.hazmat.primitives import serialization
        self._private_key = _load_private_key(private_key_pem)
        self._public_key_pem = self._private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self._initialize_database()
        if os.name == "posix":
            os.chmod(self.database_path, stat.S_IRUSR | stat.S_IWUSR)

    @property
    def public_key_pem(self) -> bytes:
        """Public verification key; safe to distribute to producer/verifier."""
        return self._public_key_pem

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(str(self.database_path), timeout=15.0, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout = 15000")
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA synchronous = FULL")
            yield db
            if db.in_transaction:
                db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def _initialize_database(self) -> None:
        with self._connect() as db:
            check = db.execute("PRAGMA quick_check").fetchone()
            if check is None or check[0] != "ok":
                raise ObserverValidationError("observer database failed SQLite integrity check; refusing repair")
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS observer_sessions (
                    run_id TEXT PRIMARY KEY,
                    nonce_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('open','complete','incomplete')),
                    last_seq INTEGER NOT NULL,
                    chain_head TEXT NOT NULL,
                    opened_at TEXT NOT NULL,
                    closed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS observer_records (
                    run_id TEXT NOT NULL REFERENCES observer_sessions(run_id),
                    seq INTEGER NOT NULL,
                    record_id TEXT NOT NULL UNIQUE,
                    record_json TEXT NOT NULL,
                    record_sha256 TEXT NOT NULL,
                    PRIMARY KEY(run_id, seq)
                );
                CREATE TRIGGER IF NOT EXISTS observer_records_no_update
                BEFORE UPDATE ON observer_records
                BEGIN SELECT RAISE(ABORT, 'observer records are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS observer_records_no_delete
                BEFORE DELETE ON observer_records
                BEGIN SELECT RAISE(ABORT, 'observer records are append-only'); END;
                """
            )

    def open_session(self, run_id: str, observer_nonce: str) -> None:
        """Create a fresh challenge-bound session and signed session_start record."""
        _identifier(run_id, "run_id")
        if type(observer_nonce) is not str or len(observer_nonce) < 32 or len(observer_nonce) > 256:
            raise ObserverValidationError("observer_nonce must be 32-256 characters")
        nonce_hash = hashlib.sha256(observer_nonce.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM observer_sessions WHERE run_id=?", (run_id,)).fetchone():
                raise ObserverConflict("observer run_id already exists; sessions cannot be reopened")
            db.execute(
                """INSERT INTO observer_sessions
                   (run_id, nonce_sha256, status, last_seq, chain_head, opened_at)
                   VALUES (?, ?, 'open', 0, ?, ?)""",
                (run_id, nonce_hash, ZERO_DIGEST, _timestamp()),
            )
            self._append_locked(db, run_id, "session_start", {
                "protocol_version": 1,
            })

    def _append_locked(self, db: sqlite3.Connection, run_id: str, kind: str, fields: dict[str, Any]) -> dict[str, Any]:
        row = db.execute(
            "SELECT nonce_sha256,status,last_seq,chain_head FROM observer_sessions WHERE run_id=?",
            (run_id,),
        ).fetchone()
        if row is None or row["status"] != "open":
            raise ObserverConflict("observer session is missing or closed")
        seq = int(row["last_seq"]) + 1
        record = {
            "schema": OBSERVER_RECORD_SCHEMA,
            "observer_id": self.observer_id,
            "key_id": self.key_id,
            "run_id": run_id,
            "observer_nonce_sha256": row["nonce_sha256"],
            "seq": seq,
            "record_id": str(uuid.uuid4()),
            "kind": kind,
            "observed_at": _timestamp(),
            "previous_record_sha256": row["chain_head"],
            **fields,
        }
        payload = _canonical(record)
        signature = self._private_key.sign(payload)
        record["signature"] = base64.b64encode(signature).decode("ascii")
        encoded = _canonical(record)
        record_hash = hashlib.sha256(encoded).hexdigest()
        db.execute(
            "INSERT INTO observer_records(run_id,seq,record_id,record_json,record_sha256) VALUES(?,?,?,?,?)",
            (run_id, seq, record["record_id"], encoded.decode("utf-8"), record_hash),
        )
        db.execute(
            "UPDATE observer_sessions SET last_seq=?,chain_head=? WHERE run_id=?",
            (seq, record_hash, run_id),
        )
        return record

    def _dispatch(self, run_id: str, producer_call_id: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        _identifier(producer_call_id, "producer_call_id")
        _identifier(tool_name, "tool_name")
        if type(arguments) is not dict:
            raise ObserverValidationError("tool arguments must be a JSON object")
        arguments_hash = _digest(arguments)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT record_json FROM observer_records WHERE run_id=? ORDER BY seq", (run_id,)).fetchall()
            for item in prior:
                existing = json.loads(item["record_json"])
                if existing.get("kind") == "dispatch" and existing.get("producer_call_id") == producer_call_id:
                    raise ObserverConflict("producer_call_id has already been dispatched in this run")
            return self._append_locked(db, run_id, "dispatch", {
                "observer_call_id": str(uuid.uuid4()),
                "producer_call_id": producer_call_id,
                "tool_name": tool_name,
                "arguments_sha256": arguments_hash,
                "observed_status": "dispatched",
            })

    def _complete_call(
        self,
        run_id: str,
        dispatch: dict[str, Any],
        *,
        kind: str,
        outcome: Any,
        observed_status: str,
    ) -> dict[str, Any]:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            records = db.execute(
                "SELECT record_json FROM observer_records WHERE run_id=? ORDER BY seq", (run_id,)
            ).fetchall()
            dispatch_found = False
            already_completed = False
            for item in records:
                event = json.loads(item["record_json"])
                if event.get("observer_call_id") == dispatch["observer_call_id"]:
                    if event.get("kind") == "dispatch":
                        dispatch_found = True
                    elif event.get("kind") in ("response", "transport_error"):
                        already_completed = True
            if not dispatch_found or already_completed:
                raise ObserverConflict("dispatch is missing or already has a terminal observer record")
            return self._append_locked(db, run_id, kind, {
                "observer_call_id": dispatch["observer_call_id"],
                "producer_call_id": dispatch["producer_call_id"],
                "tool_name": dispatch["tool_name"],
                "outcome_sha256": _digest(outcome),
                "observed_status": observed_status,
            })

    def _close_session_locked(
        self,
        db: sqlite3.Connection,
        run_id: str,
        *,
        interrupted: bool = False,
    ) -> dict[str, Any]:
        current = db.execute(
            "SELECT status FROM observer_sessions WHERE run_id=?", (run_id,)
        ).fetchone()
        if current is None or current["status"] != "open":
            raise ObserverConflict("observer session is missing or already closed")
        if interrupted:
            # A process restart is itself a coverage event, even when the
            # crash happened before the first tool dispatch.
            self._append_locked(db, run_id, "session_interrupted", {
                "reason_code": "observer_process_restart",
                "observed_status": "process_restarted",
            })

        rows = db.execute(
            "SELECT record_json FROM observer_records WHERE run_id=? ORDER BY seq", (run_id,)
        ).fetchall()
        events = [json.loads(row["record_json"]) for row in rows]
        terminal = {
            event.get("observer_call_id")
            for event in events
            if event.get("kind") in ("response", "transport_error")
        }
        pending = [
            event for event in events
            if event.get("kind") == "dispatch" and event.get("observer_call_id") not in terminal
        ]
        for dispatch in pending:
            self._append_locked(db, run_id, "coverage_gap", {
                "observer_call_id": dispatch["observer_call_id"],
                "producer_call_id": dispatch["producer_call_id"],
                "tool_name": dispatch["tool_name"],
                "observed_status": "missing_terminal_record",
            })
        current = db.execute(
            "SELECT last_seq,chain_head FROM observer_sessions WHERE run_id=? AND status='open'",
            (run_id,),
        ).fetchone()
        if current is None:
            raise ObserverConflict("observer session is missing or already closed")
        incomplete = bool(interrupted or pending)
        final_seq = int(current["last_seq"]) + 1
        close_record = self._append_locked(db, run_id, "session_close", {
            "terminal_status": "incomplete" if incomplete else "complete",
            "final_seq": final_seq,
            "record_count": final_seq,
            "chain_head_before_close": current["chain_head"],
            "unresolved_dispatch_count": len(pending),
        })
        db.execute(
            "UPDATE observer_sessions SET status=?,closed_at=? WHERE run_id=?",
            ("incomplete" if incomplete else "complete", close_record["observed_at"], run_id),
        )
        return close_record

    def close_session(self, run_id: str) -> dict[str, Any]:
        """Close a live run; unresolved dispatches become explicit coverage gaps."""
        _identifier(run_id, "run_id")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._close_session_locked(db, run_id)

    def recover_interrupted_session(
        self,
        run_id: str,
        observer_nonce: str,
    ) -> dict[str, Any]:
        """Finalize a stale session after the prior observer process is confirmed dead.

        Recovery never resumes tool execution. It verifies the existing signed
        journal prefix with this observer key, appends a signed interruption
        marker, converts unresolved dispatches to coverage gaps, and closes the
        session as incomplete. The caller must establish out-of-band that the
        previous worker has stopped before invoking this administrative method.
        """
        _identifier(run_id, "run_id")
        if type(observer_nonce) is not str or len(observer_nonce) < 32 or len(observer_nonce) > 256:
            raise ObserverValidationError("observer_nonce must be 32-256 characters")
        nonce_hash = hashlib.sha256(observer_nonce.encode("utf-8")).hexdigest()
        public_key = self._private_key.public_key()

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            session = db.execute(
                "SELECT nonce_sha256,status,last_seq,chain_head FROM observer_sessions WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if session is None or session["status"] != "open":
                raise ObserverConflict("observer session is missing or already closed")
            if not hmac.compare_digest(session["nonce_sha256"], nonce_hash):
                raise ObserverValidationError("observer recovery nonce does not match the original run challenge")

            rows = db.execute(
                "SELECT record_json,record_sha256 FROM observer_records WHERE run_id=? ORDER BY seq",
                (run_id,),
            ).fetchall()
            if not rows:
                raise ObserverValidationError("observer recovery found no signed session prefix")

            expected_previous = ZERO_DIGEST
            record_ids: set[str] = set()
            for expected_seq, row in enumerate(rows, 1):
                try:
                    record = json.loads(row["record_json"])
                    if type(record) is not dict or not _strict_json(record):
                        raise ValueError("record is not strict JSON")
                    if (
                        record.get("schema") != OBSERVER_RECORD_SCHEMA
                        or record.get("run_id") != run_id
                        or record.get("observer_nonce_sha256") != nonce_hash
                        or record.get("observer_id") != self.observer_id
                        or record.get("key_id") != self.key_id
                        or type(record.get("seq")) is not int
                        or record["seq"] != expected_seq
                        or record.get("previous_record_sha256") != expected_previous
                    ):
                        raise ValueError("record identity, sequence or chain is inconsistent")
                    if expected_seq == 1:
                        if record.get("kind") != "session_start" or record.get("protocol_version") != 1:
                            raise ValueError("journal prefix does not begin with a supported session_start")
                    elif record.get("kind") in {"session_start", "session_interrupted", "session_close"}:
                        raise ValueError("journal prefix already contains a terminal or duplicate session record")
                    record_id = _identifier(record.get("record_id"), "record_id")
                    if record_id in record_ids:
                        raise ValueError("record_id is duplicated")
                    record_ids.add(record_id)
                    signature_text = record.get("signature")
                    if type(signature_text) is not str:
                        raise ValueError("record signature is missing")
                    signature = base64.b64decode(signature_text, validate=True)
                    if len(signature) != 64:
                        raise ValueError("record signature has an invalid length")
                    payload = {key: value for key, value in record.items() if key != "signature"}
                    public_key.verify(signature, _canonical(payload))
                    actual_hash = hashlib.sha256(_canonical(record)).hexdigest()
                    if not hmac.compare_digest(row["record_sha256"], actual_hash):
                        raise ValueError("stored record digest does not match its signed content")
                    expected_previous = actual_hash
                except Exception as exc:
                    raise ObserverValidationError(
                        "observer recovery refused an invalid or differently signed journal prefix"
                    ) from exc

            if (
                type(session["last_seq"]) is not int
                or session["last_seq"] != len(rows)
                or not hmac.compare_digest(session["chain_head"], expected_previous)
            ):
                raise ObserverValidationError("observer session head does not match its signed journal prefix")

            return self._close_session_locked(db, run_id, interrupted=True)

    def export_records(self, run_id: str) -> list[dict[str, Any]]:
        _identifier(run_id, "run_id")
        with self._connect() as db:
            rows = db.execute(
                "SELECT record_json FROM observer_records WHERE run_id=? ORDER BY seq", (run_id,)
            ).fetchall()
        return [json.loads(row["record_json"]) for row in rows]


class LocalPythonToolGateway:
    """Invoke registered local Python functions through an observer journal.

    Register only functions that the model-facing application does not also
    expose directly. This API deliberately has no producer-supplied record,
    sequence, digest, or signature parameter.
    """

    def __init__(
        self,
        journal: ObserverJournal,
        *,
        run_id: str,
        observer_nonce: str,
        tools: Mapping[str, Callable[..., dict[str, Any]]],
    ) -> None:
        if not isinstance(tools, Mapping) or not tools:
            raise ObserverValidationError("tools must be a non-empty mapping")
        checked: dict[str, Callable[..., dict[str, Any]]] = {}
        context_aware: set[str] = set()
        for name, function in tools.items():
            _identifier(name, "tool_name")
            if not callable(function):
                raise ObserverValidationError(f"tool {name!r} must be callable")
            try:
                parameters = inspect.signature(function).parameters
            except (TypeError, ValueError):
                parameters = {}
            context_parameter = parameters.get("observer_context")
            if context_parameter is not None:
                if context_parameter.kind is not inspect.Parameter.KEYWORD_ONLY:
                    raise ObserverValidationError(
                        f"tool {name!r} observer_context must be a keyword-only protected parameter"
                    )
                context_aware.add(name)
            checked[name] = function
        self._journal = journal
        self._run_id = _identifier(run_id, "run_id")
        self._tools = checked
        self._context_aware_tools = context_aware
        self._closed = False
        self._journal.open_session(self._run_id, observer_nonce)

    @property
    def tool_names(self) -> tuple[str, ...]:
        """Names only; executable callables are not part of the public API."""
        return tuple(sorted(self._tools))

    def invoke(self, producer_call_id: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._closed:
            raise ObserverConflict("gateway session is closed")
        _identifier(producer_call_id, "producer_call_id")
        _identifier(tool_name, "tool_name")
        if tool_name not in self._tools:
            raise KeyError(f"tool is not registered with the observer gateway: {tool_name}")
        if type(arguments) is not dict:
            raise ObserverValidationError("tool arguments must be a JSON object")
        if "observer_context" in arguments:
            raise ObserverValidationError(
                "observer_context is reserved and cannot be supplied by the producer"
            )
        # Validate/copy before recording so the observed digest is exactly the
        # JSON object passed into the registered local function.
        copied_arguments = json.loads(_canonical(arguments))
        dispatch = self._journal._dispatch(
            self._run_id, producer_call_id, tool_name, copied_arguments
        )
        try:
            invocation_arguments = deepcopy(copied_arguments)
            if tool_name in self._context_aware_tools:
                invocation_arguments["observer_context"] = ObserverToolContext(
                    run_id=self._run_id,
                    producer_call_id=producer_call_id,
                    observer_call_id=dispatch["observer_call_id"],
                    tool_name=tool_name,
                )
            result = self._tools[tool_name](**invocation_arguments)
            if type(result) is not dict or not _strict_json(result):
                raise ObserverGatewayToolError(producer_call_id, "NonJSONToolResult")
        except Exception as exc:
            error_type = exc.error_type if isinstance(exc, ObserverGatewayToolError) else type(exc).__name__
            error = {"error_type": error_type}
            self._journal._complete_call(
                self._run_id, dispatch, kind="transport_error",
                outcome=error, observed_status="raised",
            )
            if isinstance(exc, ObserverGatewayToolError):
                raise
            raise ObserverGatewayToolError(producer_call_id, type(exc).__name__) from exc
        self._journal._complete_call(
            self._run_id, dispatch, kind="response",
            outcome=result, observed_status="returned",
        )
        return deepcopy(result)

    def close(self) -> dict[str, Any]:
        if self._closed:
            raise ObserverConflict("gateway session is already closed")
        record = self._journal.close_session(self._run_id)
        self._closed = True
        return record

    def evidence_records(self) -> list[dict[str, Any]]:
        return self._journal.export_records(self._run_id)


def verify_observer_stream(
    records: list[dict[str, Any]],
    *,
    public_key_pem: str | bytes,
    expected_run_id: str,
    observer_nonce: str,
) -> dict[str, Any]:
    """Verify Ed25519 signatures, session binding, sequence and hash-chain closure."""
    _identifier(expected_run_id, "expected_run_id")
    if type(observer_nonce) is not str or len(observer_nonce) < 32 or len(observer_nonce) > 256:
        raise ObserverValidationError("observer_nonce must be 32-256 characters")
    if type(records) is not list or len(records) < 2:
        raise ObserverValidationError("observer stream must contain session_start and session_close")
    public_key = _load_public_key(public_key_pem)
    nonce_hash = hashlib.sha256(observer_nonce.encode("utf-8")).hexdigest()
    expected_previous = ZERO_DIGEST
    record_ids: set[str] = set()
    parsed: list[dict[str, Any]] = []
    observer_id = None
    key_id = None

    for expected_seq, record in enumerate(records, 1):
        if type(record) is not dict or not _strict_json(record):
            raise ObserverValidationError("observer record must be a strict JSON object")
        signature_text = record.get("signature")
        if type(signature_text) is not str:
            raise ObserverValidationError("observer record is missing its signature")
        signature = base64.b64decode(signature_text, validate=True)
        payload = {key: value for key, value in record.items() if key != "signature"}
        public_key.verify(signature, _canonical(payload))
        if record.get("schema") != OBSERVER_RECORD_SCHEMA:
            raise ObserverValidationError("unsupported observer record schema")
        if record.get("run_id") != expected_run_id:
            raise ObserverValidationError("observer record belongs to a different run")
        if record.get("observer_nonce_sha256") != nonce_hash:
            raise ObserverValidationError("observer record belongs to a different nonce")
        if type(record.get("seq")) is not int or record["seq"] != expected_seq:
            raise ObserverValidationError("observer sequence is missing, duplicated, or reordered")
        if record.get("previous_record_sha256") != expected_previous:
            raise ObserverValidationError("observer hash chain is broken")
        record_id = _identifier(record.get("record_id"), "record_id")
        if record_id in record_ids:
            raise ObserverValidationError("observer record_id is duplicated")
        record_ids.add(record_id)
        if observer_id is None:
            observer_id = _identifier(record.get("observer_id"), "observer_id")
            key_id = _identifier(record.get("key_id"), "key_id", maximum=128)
            if _KEY_ID_RE.fullmatch(key_id) is None:
                raise ObserverValidationError("observer key_id is malformed")
        elif record.get("observer_id") != observer_id or record.get("key_id") != key_id:
            raise ObserverValidationError("observer identity or key changed within a session")
        if expected_seq == 1 and record.get("kind") != "session_start":
            raise ObserverValidationError("first observer record must be session_start")
        if expected_seq > 1 and record.get("kind") == "session_start":
            raise ObserverValidationError("observer session_start is duplicated")
        if type(record.get("observed_at")) is not str or not record["observed_at"]:
            raise ObserverValidationError("observer record is missing its observation timestamp")
        expected_previous = hashlib.sha256(_canonical(record)).hexdigest()
        parsed.append(record)

    close = parsed[-1]
    if close.get("kind") != "session_close":
        raise ObserverValidationError("observer stream has no signed session_close")
    if any(event.get("kind") == "session_close" for event in parsed[:-1]):
        raise ObserverValidationError("observer session_close is not the final record")
    if (
        type(close.get("final_seq")) is not int
        or type(close.get("record_count")) is not int
        or close.get("final_seq") != len(parsed)
        or close.get("record_count") != len(parsed)
    ):
        raise ObserverValidationError("session_close does not bind the complete presented record count")
    prior_hash = hashlib.sha256(_canonical(parsed[-2])).hexdigest()
    if close.get("chain_head_before_close") != prior_hash:
        raise ObserverValidationError("session_close does not bind the prior chain head")

    allowed_kinds = {
        "session_start", "session_interrupted", "dispatch", "response",
        "transport_error", "coverage_gap", "session_close",
    }
    calls: dict[str, dict[str, str]] = {}
    terminal: set[str] = set()
    response_count = 0
    transport_error_count = 0
    gap_calls: set[str] = set()
    interrupted = False
    for event in parsed:
        kind = event.get("kind")
        if kind not in allowed_kinds:
            raise ObserverValidationError("observer record has an unsupported kind")
        if interrupted and kind not in {"coverage_gap", "session_close"}:
            raise ObserverValidationError("observer records continue after the signed interruption marker")
        if kind == "session_start":
            if event.get("protocol_version") != 1:
                raise ObserverValidationError("unsupported observer protocol version")
            continue
        if kind == "session_interrupted":
            if interrupted:
                raise ObserverValidationError("observer interruption marker is duplicated")
            if (
                event.get("reason_code") != "observer_process_restart"
                or event.get("observed_status") != "process_restarted"
            ):
                raise ObserverValidationError("observer interruption marker is malformed")
            interrupted = True
            continue
        if kind == "session_close":
            continue
        call_id = _identifier(event.get("observer_call_id"), "observer_call_id")
        producer_call_id = _identifier(event.get("producer_call_id"), "producer_call_id")
        tool_name = _identifier(event.get("tool_name"), "tool_name")
        dispatch_metadata = {"producer_call_id": producer_call_id, "tool_name": tool_name}
        if kind == "dispatch":
            if call_id in calls:
                raise ObserverValidationError("observer dispatch is duplicated")
            if _SHA256_RE.fullmatch(event.get("arguments_sha256", "")) is None:
                raise ObserverValidationError("observer dispatch has an invalid argument digest")
            if event.get("observed_status") != "dispatched":
                raise ObserverValidationError("observer dispatch has an invalid status")
            calls[call_id] = dispatch_metadata
        elif kind in ("response", "transport_error"):
            if call_id not in calls or call_id in terminal or calls[call_id] != dispatch_metadata:
                raise ObserverValidationError("observer terminal record has no matching unique dispatch")
            if _SHA256_RE.fullmatch(event.get("outcome_sha256", "")) is None:
                raise ObserverValidationError("observer terminal record has an invalid outcome digest")
            expected_status = "returned" if kind == "response" else "raised"
            if event.get("observed_status") != expected_status:
                raise ObserverValidationError("observer terminal record has an invalid status")
            terminal.add(call_id)
            if kind == "response":
                response_count += 1
            else:
                transport_error_count += 1
        elif kind == "coverage_gap":
            if call_id not in calls or calls[call_id] != dispatch_metadata:
                raise ObserverValidationError("coverage gap does not match an observed dispatch")
            if call_id in terminal or call_id in gap_calls:
                raise ObserverValidationError("coverage gap duplicates or follows a terminal record")
            if event.get("observed_status") != "missing_terminal_record":
                raise ObserverValidationError("coverage gap has an invalid status")
            gap_calls.add(call_id)

    unresolved = len(calls) - len(terminal)
    if unresolved != len(gap_calls):
        raise ObserverValidationError("observer close does not account for every unresolved dispatch")
    if type(close.get("unresolved_dispatch_count")) is not int or close["unresolved_dispatch_count"] != unresolved:
        raise ObserverValidationError("session_close has an incorrect unresolved dispatch count")
    if close.get("terminal_status") not in ("complete", "incomplete"):
        raise ObserverValidationError("session_close has an invalid terminal status")
    expected_complete = unresolved == 0 and not interrupted
    if (close.get("terminal_status") == "complete") != expected_complete:
        raise ObserverValidationError("session_close terminal status contradicts observer coverage or restart state")
    return {
        "observer_signature_verified": True,
        "observer_sequence_valid": True,
        "observer_session_complete": close["terminal_status"] == "complete",
        "observer_session_interrupted": interrupted,
        "observer_id": observer_id,
        "key_id": key_id,
        "record_count": len(parsed),
        "observed_dispatch_count": len(calls),
        "observed_terminal_count": len(terminal),
        "observed_response_count": response_count,
        "observed_transport_error_count": transport_error_count,
        "coverage_gap_count": len(gap_calls),
    }


def reconcile_observer_trace(
    producer_events: list[dict[str, Any]],
    observer_records: list[dict[str, Any]],
    *,
    public_key_pem: str | bytes,
    expected_run_id: str,
    observer_nonce: str,
) -> dict[str, Any]:
    """Reconcile producer tool_call/tool_result records against signed gateway observations."""
    result = {
        "observer_signature_verified": False,
        "observer_session_complete": False,
        "observer_session_interrupted": False,
        "observer_sequence_valid": False,
        "observer_reconciliation_complete": False,
        "observed_dispatch_count": 0,
        "observed_response_count": 0,
        "observed_transport_error_count": 0,
        "unmatched_producer_calls": 0,
        "unmatched_observer_calls": 0,
        "coverage_gaps": 0,
        "errors": [],
    }
    try:
        verified = verify_observer_stream(
            observer_records, public_key_pem=public_key_pem,
            expected_run_id=expected_run_id, observer_nonce=observer_nonce,
        )
        result.update({
            "observer_signature_verified": verified["observer_signature_verified"],
            "observer_sequence_valid": verified["observer_sequence_valid"],
            "observer_session_complete": verified["observer_session_complete"],
            "observer_session_interrupted": verified["observer_session_interrupted"],
            "observed_dispatch_count": verified["observed_dispatch_count"],
            "observed_response_count": verified["observed_response_count"],
            "observed_transport_error_count": verified["observed_transport_error_count"],
            "coverage_gaps": verified["coverage_gap_count"],
        })
    except Exception as exc:
        result["errors"].append(f"observer_verification:{type(exc).__name__}")
        return result

    if type(producer_events) is not list or any(type(event) is not dict for event in producer_events):
        result["errors"].append("producer_events_invalid")
        return result

    producer_calls: dict[str, dict[str, Any]] = {}
    producer_results: dict[str, dict[str, Any]] = {}
    for event in producer_events:
        kind = event.get("kind")
        if kind == "tool_call":
            call_id = event.get("call_id")
            if type(call_id) is not str or call_id in producer_calls:
                result["errors"].append("producer_call_duplicate_or_invalid")
                continue
            producer_calls[call_id] = event
        elif kind == "tool_result":
            call_id = event.get("call_id")
            if type(call_id) is not str or call_id in producer_results:
                result["errors"].append("producer_result_duplicate_or_invalid")
                continue
            producer_results[call_id] = event

    dispatches: dict[str, list[dict[str, Any]]] = {}
    terminals: dict[str, list[dict[str, Any]]] = {}
    for event in observer_records:
        if event.get("kind") == "dispatch":
            dispatches.setdefault(event.get("producer_call_id"), []).append(event)
        elif event.get("kind") in ("response", "transport_error"):
            terminals.setdefault(event.get("producer_call_id"), []).append(event)

    missing = 0
    for call_id, call in producer_calls.items():
        ds = dispatches.get(call_id, [])
        ts = terminals.get(call_id, [])
        tool = call.get("tool")
        args = call.get("arguments")
        if len(ds) != 1 or len(ts) != 1 or call_id not in producer_results:
            missing += 1
            continue
        dispatch, terminal = ds[0], ts[0]
        trace_result = producer_results[call_id]
        try:
            args_hash = _digest(args)
            outcome_hash = _digest(trace_result.get("result"))
        except ObserverValidationError:
            missing += 1
            continue
        if (
            dispatch.get("tool_name") != tool
            or dispatch.get("arguments_sha256") != args_hash
            or terminal.get("observer_call_id") != dispatch.get("observer_call_id")
            or terminal.get("outcome_sha256") != outcome_hash
            or (trace_result.get("ok") is True) != (terminal.get("kind") == "response")
        ):
            missing += 1

    extra_observer = sum(
        1 for call_id, events in dispatches.items()
        if call_id not in producer_calls or len(events) != 1
    )
    extra_producer_results = sum(1 for call_id in producer_results if call_id not in producer_calls)
    result["unmatched_producer_calls"] = missing + extra_producer_results
    result["unmatched_observer_calls"] = extra_observer
    complete = (
        verified["observer_session_complete"]
        and result["coverage_gaps"] == 0
        and missing == 0
        and extra_observer == 0
        and extra_producer_results == 0
        and not result["errors"]
        and len(producer_calls) == len(producer_results)
    )
    result["observer_reconciliation_complete"] = complete
    if not complete:
        result["errors"].append("producer_observer_streams_do_not_reconcile")
    return result
