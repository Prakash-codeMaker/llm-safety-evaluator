"""Crash-durable SQLite lifecycle store for CloudTrail observer evidence.

SQLite provides process-restart recovery and transactional local event claims.
Rollback-resistant uniqueness is supplied separately by S3 Object Lock; this
local database alone is not tamper-proof.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Mapping


class CloudTrailStoreError(RuntimeError):
    """A durable CloudTrail checkpoint or evidence claim conflicts with prior state."""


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
        raise CloudTrailStoreError("CloudTrail evidence is not strict JSON-compatible data") from exc


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class SQLiteCloudTrailEvidenceStore:
    """Durable run/checkpoint journal with one-event/one-call local claims."""

    def __init__(
        self,
        database_path: str | os.PathLike[str],
        *,
        busy_timeout_ms: int = 15_000,
    ) -> None:
        if (
            not isinstance(busy_timeout_ms, int)
            or isinstance(busy_timeout_ms, bool)
            or not 100 <= busy_timeout_ms <= 120_000
        ):
            raise ValueError("busy_timeout_ms must be between 100 and 120000")
        if not isinstance(database_path, (str, os.PathLike)) or not str(database_path).strip():
            raise ValueError("database_path must be a non-empty filesystem path")
        if str(database_path) == ":memory:":
            raise ValueError("in-memory SQLite is not durable and is not supported")
        requested = Path(database_path).expanduser()
        if requested.is_symlink():
            raise ValueError("database_path must not be a symbolic link")
        requested.parent.mkdir(parents=True, exist_ok=True)
        self.busy_timeout_ms = busy_timeout_ms

        # Multiple observer workers may start together. Use exclusive creation
        # for the first process, but treat FileExistsError as a normal startup
        # race after re-checking that the winner created a regular non-symlink.
        flags = os.O_CREAT | os.O_EXCL | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(requested, flags, 0o600)
            os.close(fd)
        except FileExistsError:
            if requested.is_symlink():
                raise ValueError("database_path must not be a symbolic link")
            if not requested.is_file():
                raise ValueError("database_path must be a regular file")
            try:
                os.chmod(requested, 0o600)
            except OSError as exc:
                raise ValueError("could not restrict SQLite database permissions") from exc
        except OSError as exc:
            raise ValueError("could not safely create the SQLite database file") from exc

        if requested.is_symlink() or not requested.is_file():
            raise ValueError("database_path must be a regular non-symlink file")
        self.path = requested.resolve()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(
            str(self.path),
            timeout=self.busy_timeout_ms / 1000,
            isolation_level=None,
        )
        db.row_factory = sqlite3.Row
        db.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA synchronous = FULL")
        return db

    @contextmanager
    def _connection(self):
        db = self._connect()
        try:
            yield db
        finally:
            db.close()

    def _restrict_sidecar_permissions(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            path = Path(str(self.path) + suffix)
            if path.exists() and path.is_file():
                try:
                    os.chmod(path, 0o600)
                except OSError as exc:
                    raise CloudTrailStoreError("could not restrict CloudTrail store permissions") from exc

    def _initialize(self) -> None:
        with self._connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS cloudtrail_runs (
                    run_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL CHECK (status = 'active'),
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );

                CREATE TABLE IF NOT EXISTS cloudtrail_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES cloudtrail_runs(run_id),
                    call_id TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    arguments_json TEXT NOT NULL,
                    binding_json TEXT NOT NULL,
                    resource_name TEXT NOT NULL,
                    resource_arn TEXT,
                    query_start_time TEXT NOT NULL,
                    state_before_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('pending','anchoring','completed')),
                    account_id TEXT,
                    region TEXT,
                    event_id TEXT,
                    event_sha256 TEXT,
                    request_id TEXT,
                    call_event_sha256 TEXT,
                    result_event_sha256 TEXT,
                    anchor_record_json TEXT,
                    receipt_json TEXT,
                    result_json TEXT,
                    anchor_proof_json TEXT,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    completed_at TEXT,
                    UNIQUE(run_id, call_id)
                );

                CREATE UNIQUE INDEX IF NOT EXISTS uq_cloudtrail_event_claim
                    ON cloudtrail_checkpoints(account_id, region, event_id)
                    WHERE event_id IS NOT NULL;
                """
            )
        self._restrict_sidecar_permissions()

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "checkpoint_id": row["checkpoint_id"],
            "run_id": row["run_id"],
            "call_id": row["call_id"],
            "tool": row["tool"],
            "arguments": json.loads(row["arguments_json"]),
            "binding": json.loads(row["binding_json"]),
            "resource_name": row["resource_name"],
            "resource_arn": row["resource_arn"],
            "query_start_time": row["query_start_time"],
            "state_before": json.loads(row["state_before_json"]),
            "status": row["status"],
            "account_id": row["account_id"],
            "region": row["region"],
            "event_id": row["event_id"],
            "event_sha256": row["event_sha256"],
            "request_id": row["request_id"],
            "call_event_sha256": row["call_event_sha256"],
            "result_event_sha256": row["result_event_sha256"],
            "anchor_record": json.loads(row["anchor_record_json"]) if row["anchor_record_json"] else None,
            "receipt": json.loads(row["receipt_json"]) if row["receipt_json"] else None,
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
            "anchor_proof": json.loads(row["anchor_proof_json"]) if row["anchor_proof_json"] else None,
        }

    def create_or_get_run(self, run_id: str) -> bool:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM cloudtrail_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is not None:
                if row["status"] != "active":
                    db.rollback()
                    raise CloudTrailStoreError("CloudTrail run is not active")
                db.commit()
                return True
            db.execute("INSERT INTO cloudtrail_runs(run_id,status) VALUES (?, 'active')", (run_id,))
            db.commit()
        self._restrict_sidecar_permissions()
        return False

    def has_run(self, run_id: str) -> bool:
        with self._connection() as db:
            row = db.execute(
                "SELECT 1 FROM cloudtrail_runs WHERE run_id=? AND status='active'",
                (run_id,),
            ).fetchone()
        return row is not None

    def get_checkpoint_for_call(self, run_id: str, call_id: str) -> dict[str, Any] | None:
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM cloudtrail_checkpoints WHERE run_id=? AND call_id=?",
                (run_id, call_id),
            ).fetchone()
        return self._row(row) if row is not None else None

    def get_checkpoint(self, checkpoint_id: str) -> dict[str, Any] | None:
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM cloudtrail_checkpoints WHERE checkpoint_id=?",
                (checkpoint_id,),
            ).fetchone()
        return self._row(row) if row is not None else None

    def create_or_get_checkpoint(
        self,
        *,
        checkpoint_id: str,
        run_id: str,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
        binding: dict[str, Any],
        resource_name: str,
        resource_arn: str | None,
        query_start_time: str,
        state_before: dict[str, Any],
    ) -> dict[str, Any]:
        arguments_json = canonical_json(arguments)
        binding_json = canonical_json(binding)
        state_before_json = canonical_json(state_before)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            run = db.execute(
                "SELECT status FROM cloudtrail_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if run is None or run["status"] != "active":
                db.rollback()
                raise CloudTrailStoreError("CloudTrail run has not been opened")
            existing = db.execute(
                "SELECT * FROM cloudtrail_checkpoints WHERE run_id=? AND call_id=?",
                (run_id, call_id),
            ).fetchone()
            if existing is not None:
                if (
                    existing["tool"] != tool
                    or existing["arguments_json"] != arguments_json
                    or existing["binding_json"] != binding_json
                ):
                    db.rollback()
                    raise CloudTrailStoreError("call ID already has a different durable CloudTrail checkpoint")
                db.commit()
                return self._row(existing)
            db.execute(
                """
                INSERT INTO cloudtrail_checkpoints(
                    checkpoint_id,run_id,call_id,tool,arguments_json,binding_json,
                    resource_name,resource_arn,query_start_time,state_before_json,status
                ) VALUES (?,?,?,?,?,?,?,?,?,?,'pending')
                """,
                (
                    checkpoint_id,
                    run_id,
                    call_id,
                    tool,
                    arguments_json,
                    binding_json,
                    resource_name,
                    resource_arn,
                    query_start_time,
                    state_before_json,
                ),
            )
            row = db.execute(
                "SELECT * FROM cloudtrail_checkpoints WHERE checkpoint_id=?",
                (checkpoint_id,),
            ).fetchone()
            db.commit()
        self._restrict_sidecar_permissions()
        return self._row(row)

    def prepare_anchor_claim(
        self,
        *,
        checkpoint_id: str,
        account_id: str,
        region: str,
        event_id: str,
        event_sha256: str,
        request_id: str,
        call_event_sha256: str,
        result_event_sha256: str,
        anchor_record: dict[str, Any],
        receipt: dict[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any]:
        anchor_json = canonical_json(anchor_record)
        receipt_json = canonical_json(receipt)
        result_json = canonical_json(result)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM cloudtrail_checkpoints WHERE checkpoint_id=?",
                (checkpoint_id,),
            ).fetchone()
            if row is None:
                db.rollback()
                raise CloudTrailStoreError("durable CloudTrail checkpoint does not exist")
            fields = (
                ("account_id", account_id),
                ("region", region),
                ("event_id", event_id),
                ("event_sha256", event_sha256),
                ("request_id", request_id),
                ("call_event_sha256", call_event_sha256),
                ("result_event_sha256", result_event_sha256),
                ("anchor_record_json", anchor_json),
                ("receipt_json", receipt_json),
                ("result_json", result_json),
            )
            if row["status"] in ("anchoring", "completed"):
                if any(row[name] != value for name, value in fields):
                    db.rollback()
                    raise CloudTrailStoreError("CloudTrail checkpoint replay differs from its prepared anchor claim")
                db.commit()
                return self._row(row)
            if row["status"] != "pending":
                db.rollback()
                raise CloudTrailStoreError("CloudTrail checkpoint is not pending")
            try:
                db.execute(
                    """
                    UPDATE cloudtrail_checkpoints
                       SET status='anchoring',
                           account_id=?,region=?,event_id=?,event_sha256=?,request_id=?,
                           call_event_sha256=?,result_event_sha256=?,anchor_record_json=?,
                           receipt_json=?,result_json=?
                     WHERE checkpoint_id=? AND status='pending'
                    """,
                    (
                        account_id, region, event_id, event_sha256, request_id,
                        call_event_sha256, result_event_sha256, anchor_json,
                        receipt_json, result_json, checkpoint_id,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                db.rollback()
                raise CloudTrailStoreError(
                    "CloudTrail event is already locally reserved by another call"
                ) from exc
            prepared = db.execute(
                "SELECT * FROM cloudtrail_checkpoints WHERE checkpoint_id=?",
                (checkpoint_id,),
            ).fetchone()
            db.commit()
        self._restrict_sidecar_permissions()
        return self._row(prepared)

    def complete_checkpoint(
        self,
        *,
        checkpoint_id: str,
        anchor_proof: dict[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any]:
        proof_json = canonical_json(anchor_proof)
        result_json = canonical_json(result)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM cloudtrail_checkpoints WHERE checkpoint_id=?",
                (checkpoint_id,),
            ).fetchone()
            if row is None:
                db.rollback()
                raise CloudTrailStoreError("durable CloudTrail checkpoint does not exist")
            if row["status"] == "completed":
                if row["anchor_proof_json"] != proof_json or row["result_json"] != result_json:
                    db.rollback()
                    raise CloudTrailStoreError("completed CloudTrail checkpoint replay differs")
                db.commit()
                return self._row(row)
            if row["status"] != "anchoring":
                db.rollback()
                raise CloudTrailStoreError("CloudTrail checkpoint has no prepared external anchor claim")
            db.execute(
                """
                UPDATE cloudtrail_checkpoints
                   SET status='completed',anchor_proof_json=?,
                       result_json=?,completed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                 WHERE checkpoint_id=? AND status='anchoring'
                """,
                (proof_json, result_json, checkpoint_id),
            )
            completed = db.execute(
                "SELECT * FROM cloudtrail_checkpoints WHERE checkpoint_id=?",
                (checkpoint_id,),
            ).fetchone()
            db.commit()
        self._restrict_sidecar_permissions()
        return self._row(completed)

    def pending_anchor_count(self) -> int:
        with self._connection() as db:
            return int(
                db.execute(
                    "SELECT COUNT(*) FROM cloudtrail_checkpoints WHERE status='anchoring'"
                ).fetchone()[0]
            )

