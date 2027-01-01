"""Crash-durable SQLite lifecycle store for CloudTrail observer evidence.

SQLite provides process-restart recovery and transactional local event claims.
Rollback-resistant uniqueness is supplied separately by S3 Object Lock; this
local database alone is not tamper-proof.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import time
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


def cloudtrail_call_identity_sha256(
    *,
    tool: str,
    arguments: dict[str, Any],
    binding: dict[str, Any],
    resource_name: str,
    resource_arn: str | None,
) -> str:
    """Digest stable call identity fields, excluding worker-local timing snapshots."""
    if (
        not isinstance(tool, str)
        or not tool
        or not isinstance(arguments, dict)
        or not isinstance(binding, dict)
        or not isinstance(resource_name, str)
        or not resource_name
        or (resource_arn is not None and not isinstance(resource_arn, str))
    ):
        raise CloudTrailStoreError("CloudTrail call identity fields are malformed")
    return canonical_sha256({
        "tool": tool,
        "arguments": arguments,
        "binding": binding,
        "resource_name": resource_name,
        "resource_arn": resource_arn,
    })


_CLAIM_IDENTITY_FIELDS = (
    "account_id",
    "region",
    "event_id",
    "event_sha256",
    "request_id",
    "run_id",
    "call_id",
    "tool",
    "call_event_sha256",
    "result_event_sha256",
)


def _same_anchor_claim_identity(left: Any, right: Any) -> bool:
    """Compare effect and signer identity while excluding worker-local receipt time."""
    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        return False
    if not all(left.get(field) == right.get(field) for field in _CLAIM_IDENTITY_FIELDS):
        return False
    left_receipt = left.get("receipt")
    right_receipt = right.get("receipt")
    if not isinstance(left_receipt, Mapping) or not isinstance(right_receipt, Mapping):
        return False
    signer_fields = (
        "scheme",
        "observer_id",
        "key_id",
        "run_id",
        "call_id",
        "tool",
        "arguments_sha256",
        "result_sha256",
        "state_before_sha256",
    )
    if not all(left_receipt.get(field) == right_receipt.get(field) for field in signer_fields):
        return False
    left_coverage = left_receipt.get("coverage")
    right_coverage = right_receipt.get("coverage")
    if not isinstance(left_coverage, Mapping) or not isinstance(right_coverage, Mapping):
        return left_coverage == right_coverage
    coverage_fields = (
        "complete",
        "source",
        "scope",
        "pagination_complete",
        "pages_fully_consumed",
        "query_start_time",
        "assertion_kind",
    )
    return (
        left_receipt.get("effects") == right_receipt.get("effects")
        and all(
            left_coverage.get(field) == right_coverage.get(field)
            for field in coverage_fields
        )
    )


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
        self.supports_atomic_run_close = True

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
        schema = """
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

            CREATE TABLE IF NOT EXISTS cloudtrail_run_closures (
                run_id TEXT PRIMARY KEY REFERENCES cloudtrail_runs(run_id),
                trace_sha256 TEXT NOT NULL,
                trace_call_manifest_sha256 TEXT NOT NULL,
                checkpoint_ids_json TEXT NOT NULL,
                state_snapshot_json TEXT NOT NULL,
                receipt_json TEXT NOT NULL,
                anchor_record_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('anchoring','closed')),
                anchor_proof_json TEXT,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                closed_at TEXT
            );
        """
        deadline = time.monotonic() + self.busy_timeout_ms / 1000
        while True:
            try:
                with self._connection() as db:
                    db.execute("PRAGMA journal_mode = WAL")
                    db.executescript(schema)
                break
            except sqlite3.OperationalError as exc:
                message = str(exc).lower()
                if ("locked" not in message and "busy" not in message) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.025)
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
                closure = db.execute(
                    "SELECT 1 FROM cloudtrail_run_closures WHERE run_id=?",
                    (run_id,),
                ).fetchone()
                if row["status"] != "active" or closure is not None:
                    db.rollback()
                    raise CloudTrailStoreError("CloudTrail run is already closed or not active")
                db.commit()
                return True
            db.execute("INSERT INTO cloudtrail_runs(run_id,status) VALUES (?, 'active')", (run_id,))
            db.commit()
        self._restrict_sidecar_permissions()
        return False

    def has_run(self, run_id: str) -> bool:
        with self._connection() as db:
            row = db.execute(
                """
                SELECT 1 FROM cloudtrail_runs r
                 WHERE r.run_id=? AND r.status='active'
                   AND NOT EXISTS (
                       SELECT 1 FROM cloudtrail_run_closures c WHERE c.run_id=r.run_id
                   )
                """,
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
            closure = db.execute(
                "SELECT 1 FROM cloudtrail_run_closures WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if closure is not None:
                db.rollback()
                raise CloudTrailStoreError("CloudTrail run is closing or has already been closed")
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
        identity = {
            "account_id": account_id,
            "region": region,
            "event_id": event_id,
            "event_sha256": event_sha256,
            "request_id": request_id,
        }
        if any(anchor_record.get(field) != value for field, value in identity.items()):
            raise CloudTrailStoreError(
                "anchor record identity does not match its durable checkpoint"
            )
        if anchor_record.get("receipt") != receipt or anchor_record.get("result") != result:
            raise CloudTrailStoreError(
                "anchor record receipt/result does not match its prepared values"
            )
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
            checkpoint_identity = {
                "account_id": account_id,
                "region": region,
                "event_id": event_id,
                "event_sha256": event_sha256,
                "request_id": request_id,
                "run_id": row["run_id"],
                "call_id": row["call_id"],
                "tool": row["tool"],
                "call_event_sha256": call_event_sha256,
                "result_event_sha256": result_event_sha256,
            }
            if any(anchor_record.get(field) != value for field, value in checkpoint_identity.items()):
                db.rollback()
                raise CloudTrailStoreError(
                    "anchor record identity does not match its durable checkpoint"
                )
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
                # One worker's first durable claim is canonical. Other workers
                # can observe the same CloudTrail effect at slightly different
                # times and generate different receipt timestamps; return the
                # stored winner when the immutable event/call/result identity
                # still matches.
                stored_record = json.loads(row["anchor_record_json"])
                row_identity_matches = all(
                    row[name] == value for name, value in fields[:7]
                )
                if not row_identity_matches or not _same_anchor_claim_identity(
                    stored_record, anchor_record
                ):
                    db.rollback()
                    raise CloudTrailStoreError(
                        "CloudTrail checkpoint replay differs from its prepared anchor claim"
                    )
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




    def list_run_checkpoints(self, run_id: str) -> list[dict[str, Any]]:
        """Return the stable, call-ID-ordered observer ledger for one run."""
        with self._connection() as db:
            run = db.execute(
                "SELECT 1 FROM cloudtrail_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if run is None:
                raise CloudTrailStoreError("CloudTrail run does not exist")
            rows = db.execute(
                "SELECT * FROM cloudtrail_checkpoints WHERE run_id=? ORDER BY call_id",
                (run_id,),
            ).fetchall()
        return [self._row(row) for row in rows]

    @staticmethod
    def _run_closure_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "run_id": row["run_id"],
            "trace_sha256": row["trace_sha256"],
            "trace_call_manifest_sha256": row["trace_call_manifest_sha256"],
            "checkpoint_ids": json.loads(row["checkpoint_ids_json"]),
            "state_snapshot": json.loads(row["state_snapshot_json"]),
            "receipt": json.loads(row["receipt_json"]),
            "anchor_record": json.loads(row["anchor_record_json"]),
            "status": row["status"],
            "anchor_proof": json.loads(row["anchor_proof_json"]) if row["anchor_proof_json"] else None,
        }

    def get_run_closure(self, run_id: str) -> dict[str, Any] | None:
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM cloudtrail_run_closures WHERE run_id=?",
                (run_id,),
            ).fetchone()
        return self._run_closure_row(row)

    def prepare_run_close(
        self,
        *,
        run_id: str,
        trace_sha256: str,
        trace_call_manifest_sha256: str,
        expected_checkpoint_ids: list[str],
        state_snapshot: dict[str, Any],
        receipt: dict[str, Any],
        anchor_record: dict[str, Any],
    ) -> dict[str, Any]:
        """Atomically fence further calls and persist an immutable close intent."""
        for name, value in (
            ("trace_sha256", trace_sha256),
            ("trace_call_manifest_sha256", trace_call_manifest_sha256),
        ):
            if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise CloudTrailStoreError(f"{name} must be a lowercase SHA-256 digest")
        if not isinstance(expected_checkpoint_ids, list) or any(
            not isinstance(item, str) or not item for item in expected_checkpoint_ids
        ):
            raise CloudTrailStoreError("expected_checkpoint_ids must be a list of non-empty identifiers")
        if len(expected_checkpoint_ids) != len(set(expected_checkpoint_ids)):
            raise CloudTrailStoreError("expected_checkpoint_ids must be unique")
        if not all(isinstance(value, dict) for value in (state_snapshot, receipt, anchor_record)):
            raise CloudTrailStoreError("run-close snapshot, receipt and anchor record must be objects")
        if anchor_record.get("receipt") != receipt or anchor_record.get("state_snapshot") != state_snapshot:
            raise CloudTrailStoreError("run-close anchor record does not match its receipt and snapshot")
        checkpoint_ids_json = canonical_json(sorted(expected_checkpoint_ids))
        snapshot_json = canonical_json(state_snapshot)
        receipt_json = canonical_json(receipt)
        anchor_record_json = canonical_json(anchor_record)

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
                "SELECT * FROM cloudtrail_run_closures WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if existing is not None:
                expected = {
                    "trace_sha256": trace_sha256,
                    "trace_call_manifest_sha256": trace_call_manifest_sha256,
                    "checkpoint_ids_json": checkpoint_ids_json,
                    "state_snapshot_json": snapshot_json,
                    "receipt_json": receipt_json,
                    "anchor_record_json": anchor_record_json,
                }
                if any(existing[key] != value for key, value in expected.items()):
                    db.rollback()
                    raise CloudTrailStoreError("run-close replay differs from the durable close intent")
                db.commit()
                return self._run_closure_row(existing)

            rows = db.execute(
                "SELECT checkpoint_id,status FROM cloudtrail_checkpoints WHERE run_id=? ORDER BY call_id",
                (run_id,),
            ).fetchall()
            actual_ids = sorted(row["checkpoint_id"] for row in rows)
            if actual_ids != sorted(expected_checkpoint_ids):
                db.rollback()
                raise CloudTrailStoreError("observer checkpoint set changed while the run was being closed")
            if any(row["status"] != "completed" for row in rows):
                db.rollback()
                raise CloudTrailStoreError("run contains pending or anchoring CloudTrail checkpoints")
            db.execute(
                """
                INSERT INTO cloudtrail_run_closures(
                    run_id,trace_sha256,trace_call_manifest_sha256,checkpoint_ids_json,
                    state_snapshot_json,receipt_json,anchor_record_json,status
                ) VALUES (?,?,?,?,?,?,?,'anchoring')
                """,
                (
                    run_id, trace_sha256, trace_call_manifest_sha256, checkpoint_ids_json,
                    snapshot_json, receipt_json, anchor_record_json,
                ),
            )
            prepared = db.execute(
                "SELECT * FROM cloudtrail_run_closures WHERE run_id=?",
                (run_id,),
            ).fetchone()
            db.commit()
        self._restrict_sidecar_permissions()
        return self._run_closure_row(prepared)

    def complete_run_close(
        self,
        *,
        run_id: str,
        anchor_proof: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(anchor_proof, dict):
            raise CloudTrailStoreError("run-close anchor proof must be an object")
        proof_json = canonical_json(anchor_proof)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM cloudtrail_run_closures WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if row is None:
                db.rollback()
                raise CloudTrailStoreError("durable run-close intent does not exist")
            if row["status"] == "closed":
                if row["anchor_proof_json"] != proof_json:
                    db.rollback()
                    raise CloudTrailStoreError("closed run-close replay has a different anchor proof")
                db.commit()
                return self._run_closure_row(row)
            if row["status"] != "anchoring":
                db.rollback()
                raise CloudTrailStoreError("durable run-close intent is not anchoring")
            db.execute(
                """
                UPDATE cloudtrail_run_closures
                   SET status='closed', anchor_proof_json=?,
                       closed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                 WHERE run_id=? AND status='anchoring'
                """,
                (proof_json, run_id),
            )
            closed = db.execute(
                "SELECT * FROM cloudtrail_run_closures WHERE run_id=?",
                (run_id,),
            ).fetchone()
            db.commit()
        self._restrict_sidecar_permissions()
        return self._run_closure_row(closed)

    @contextmanager
    def lookup_rate_slot(
        self,
        *,
        account_id: str,
        region: str,
        min_interval_seconds: float,
    ):
        """Serialize CloudTrail LookupEvents calls across local processes.

        The account/Region-specific lock file is on the same local filesystem
        as the SQLite database. It is held across the provider call, and the
        next allowed start time is durably reserved before yielding. A process
        crash releases the OS lock while preserving the reservation. This is
        not a multi-host/NFS lock.
        """
        if not isinstance(account_id, str) or len(account_id) != 12 or not account_id.isdigit():
            raise ValueError("account_id must be a 12-digit AWS account ID")
        if (
            not isinstance(region, str)
            or not region
            or len(region) > 32
            or any(not (char.islower() or char.isdigit() or char == "-") for char in region)
        ):
            raise ValueError("region must be a bounded AWS Region identifier")
        if (
            not isinstance(min_interval_seconds, (int, float))
            or isinstance(min_interval_seconds, bool)
            or not 0 <= min_interval_seconds <= 10
        ):
            raise ValueError("min_interval_seconds must be between 0 and 10 seconds")

        limiter_key = hashlib.sha256(
            f"{account_id}:{region}".encode("ascii")
        ).hexdigest()[:24]
        lock_path = Path(f"{self.path}.lookup.{limiter_key}.lock")
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW

        fd = -1
        stream = None
        locked = False

        def release_lock() -> None:
            nonlocal fd, stream, locked
            if stream is not None:
                if locked:
                    try:
                        if os.name == "nt":
                            import msvcrt

                            stream.seek(0)
                            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl

                            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                stream.close()
                stream = None
            elif fd >= 0:
                os.close(fd)
                fd = -1
            locked = False

        try:
            try:
                fd = os.open(lock_path, flags, 0o600)
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise CloudTrailStoreError("CloudTrail rate-limit lock must be a regular file")
                os.chmod(lock_path, 0o600)
                stream = os.fdopen(fd, "r+b", buffering=0)
                fd = -1
            except CloudTrailStoreError:
                raise
            except OSError as exc:
                raise CloudTrailStoreError("could not securely open the shared CloudTrail rate-limit lock") from exc

            if os.name == "nt":
                import msvcrt

                stream.seek(0, os.SEEK_END)
                if stream.tell() == 0:
                    stream.write(b"0")
                    stream.flush()
                    os.fsync(stream.fileno())
                while not locked:
                    try:
                        stream.seek(0)
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                    except OSError:
                        time.sleep(0.01)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                locked = True

            stream.seek(0)
            raw = stream.read(256)
            try:
                next_allowed = float(raw.decode("ascii").strip()) if raw else 0.0
            except (UnicodeDecodeError, ValueError) as exc:
                raise CloudTrailStoreError("shared CloudTrail rate-limit state is corrupt") from exc

            now = time.time()
            scheduled_start = max(now, next_allowed)
            wait_seconds = scheduled_start - now
            if wait_seconds > 0:
                time.sleep(wait_seconds)
            actual_start = max(scheduled_start, time.time())

            # Persist before the provider call, so a killed worker cannot
            # release the lock and immediately permit a second request.
            stream.seek(0)
            stream.truncate()
            stream.write(f"{actual_start + float(min_interval_seconds):.9f}".encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        except CloudTrailStoreError:
            release_lock()
            raise
        except Exception as exc:
            release_lock()
            raise CloudTrailStoreError("shared CloudTrail rate-limit coordination failed") from exc

        try:
            # Expose the reserved slot timestamp so callers and tests can
            # reason about pacing without measuring scheduler entry latency.
            yield actual_start
        finally:
            release_lock()

    def pending_anchor_count(self) -> int:
        with self._connection() as db:
            return int(
                db.execute(
                    "SELECT COUNT(*) FROM cloudtrail_checkpoints WHERE status='anchoring'"
                ).fetchone()[0]
            )

