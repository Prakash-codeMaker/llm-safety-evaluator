"""Durable SQLite journal and signed recovery checkpoints for GHOSTCAP v0.9.

The journal provides crash-durable local retention and detects corruption relative
to its retained signed checkpoints. It is not WORM storage or an independent
trust anchor: an attacker who controls the database and the observer signing key
can replace both events and checkpoints.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

DURABLE_AUDIT_SCHEMA_VERSION = "0.9.0"
GENESIS_HASH = "0" * 64
SUPPORTED_EVENT_TYPES = {
    "model_request", "model_response", "tool_dispatch", "tool_result",
    "provider_http_request", "provider_http_response", "provider_http_error",
}


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _public_key_bytes(signing_key: Ed25519PrivateKey) -> bytes:
    return signing_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def verify_signed_checkpoint(
    checkpoint: dict[str, Any],
    *,
    trusted_public_key_b64: str,
    expected_run_id: str,
    expected_run_nonce: str,
    expected_head_hash: str,
    expected_sequence: int,
) -> dict[str, Any]:
    """Verify a signed checkpoint against independently supplied run and head pins."""
    errors: list[str] = []
    if not isinstance(checkpoint, dict):
        return {"valid": False, "errors": ["checkpoint must be an object"]}

    try:
        public_bytes = base64.b64decode(trusted_public_key_b64, validate=True)
        if len(public_bytes) != 32:
            raise ValueError("Ed25519 public keys must be exactly 32 raw bytes")
        public_key = Ed25519PublicKey.from_public_bytes(public_bytes)
        key_id = hashlib.sha256(public_bytes).hexdigest()
    except (TypeError, ValueError) as exc:
        return {"valid": False, "errors": [f"trusted public key is invalid: {exc}"]}

    body_fields = (
        "schema_version", "run_id", "run_nonce", "sequence",
        "head_hash", "key_id", "created_at_utc",
    )
    body = {field: checkpoint.get(field) for field in body_fields}

    if body["schema_version"] != DURABLE_AUDIT_SCHEMA_VERSION:
        errors.append("checkpoint schema version is unsupported")
    if body["run_id"] != expected_run_id:
        errors.append("checkpoint run_id does not match the expected run")
    if (not isinstance(expected_run_nonce, str) or len(expected_run_nonce) < 32
            or body["run_nonce"] != expected_run_nonce):
        errors.append("checkpoint run_nonce does not match the out-of-band nonce")
    if (not isinstance(body["sequence"], int) or isinstance(body["sequence"], bool)
            or body["sequence"] != expected_sequence or body["sequence"] < 1):
        errors.append("checkpoint sequence does not match the verified event count")
    if body["head_hash"] != expected_head_hash:
        errors.append("checkpoint head_hash does not match the verified audit head")
    if body["key_id"] != key_id:
        errors.append("checkpoint key_id does not match the pinned public key")
    created_at = body["created_at_utc"]
    if not isinstance(created_at, str) or not created_at.endswith("Z"):
        errors.append("checkpoint created_at_utc must be an ISO-8601 UTC string ending in Z")
    else:
        try:
            datetime.fromisoformat(created_at[:-1] + "+00:00")
        except ValueError:
            errors.append("checkpoint created_at_utc is not a valid ISO-8601 timestamp")

    try:
        checkpoint_hash = hashlib.sha256(canonical_json(body)).hexdigest()
    except (TypeError, ValueError) as exc:
        checkpoint_hash = ""
        errors.append(f"checkpoint contains non-canonical JSON data: {exc}")
    if checkpoint.get("checkpoint_hash") != checkpoint_hash:
        errors.append("checkpoint_hash does not match canonical checkpoint content")

    try:
        signature = base64.b64decode(checkpoint.get("signature_ed25519"), validate=True)
        if not checkpoint_hash:
            raise ValueError("checkpoint hash could not be computed")
        public_key.verify(signature, bytes.fromhex(checkpoint_hash))
    except (TypeError, ValueError, InvalidSignature) as exc:
        errors.append(f"checkpoint Ed25519 signature verification failed: {type(exc).__name__}")

    return {
        "valid": not errors,
        "run_id": body["run_id"],
        "sequence": body["sequence"],
        "head_hash": body["head_hash"],
        "key_id": key_id,
        "errors": errors,
    }


class DurableAuditJournal:
    """SQLite-backed append-only event journal with a signed checkpoint per event.

    Writes use BEGIN IMMEDIATE and synchronous=FULL. Each event and its
    corresponding signed checkpoint commit in one SQLite transaction. A
    journal file is created with owner-only permissions on POSIX systems.
    """

    def __init__(self, db_path: str | os.PathLike[str], signing_key: Ed25519PrivateKey) -> None:
        if not isinstance(signing_key, Ed25519PrivateKey):
            raise TypeError("signing_key must be an Ed25519 private key")
        if str(db_path) == ":memory:":
            raise ValueError("durable journal requires a filesystem-backed SQLite database")
        self.path = Path(db_path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise ValueError("journal database path must not be a symbolic link")
        if os.name != "nt":
            if self.path.exists():
                mode = stat.S_IMODE(self.path.stat().st_mode)
                if mode & 0o077:
                    raise PermissionError("journal database permissions must be owner-only (0600)")
            else:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)

        self.signing_key = signing_key
        self.public_bytes = _public_key_bytes(signing_key)
        self.public_key = Ed25519PublicKey.from_public_bytes(self.public_bytes)
        self.key_id = hashlib.sha256(self.public_bytes).hexdigest()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.path), timeout=30.0)
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _secure_sidecars(self) -> None:
        if os.name == "nt":
            return
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(self.path) + suffix)
            if sidecar.exists() and stat.S_IMODE(sidecar.stat().st_mode) & 0o077:
                os.chmod(sidecar, 0o600)

    def _initialize(self) -> None:
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise RuntimeError(f"unsupported GHOSTCAP journal schema version: {version}")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    run_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    event_hash TEXT NOT NULL,
                    event_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, sequence),
                    UNIQUE (run_id, event_hash)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS signed_checkpoints (
                    run_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    head_hash TEXT NOT NULL,
                    checkpoint_json TEXT NOT NULL,
                    PRIMARY KEY (run_id, sequence)
                )
                """
            )
            connection.execute("PRAGMA user_version = 1")
            connection.commit()
        finally:
            connection.close()
        self._secure_sidecars()

    def list_run_ids(self) -> list[str]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT DISTINCT run_id FROM audit_events ORDER BY run_id"
            ).fetchall()
            return [row[0] for row in rows]
        finally:
            connection.close()

    def _verify_event(self, event: dict[str, Any], expected_sequence: int, previous_hash: str,
                      expected_run_id: str) -> None:
        if not isinstance(event, dict):
            raise RuntimeError("durable audit journal contains a non-object event")
        sequence = event.get("sequence")
        if (not isinstance(sequence, int) or isinstance(sequence, bool)
                or sequence != expected_sequence):
            raise RuntimeError("durable audit journal sequence is missing, duplicated, or reordered")
        if event.get("run_id") != expected_run_id:
            raise RuntimeError("durable audit journal run_id mismatch")
        nonce = event.get("run_nonce")
        if not isinstance(nonce, str) or len(nonce) < 32:
            raise RuntimeError("durable audit journal run nonce is invalid")
        event_type = event.get("event_type")
        if not isinstance(event_type, str) or event_type not in SUPPORTED_EVENT_TYPES:
            raise RuntimeError("durable audit journal contains an unsupported event type")
        if not isinstance(event.get("payload"), dict):
            raise RuntimeError("durable audit journal event payload must be an object")
        if event.get("previous_hash") != previous_hash:
            raise RuntimeError("durable audit journal hash chain is broken")
        unsigned = {
            "sequence": sequence,
            "event_type": event_type,
            "run_id": expected_run_id,
            "run_nonce": nonce,
            "payload": event.get("payload"),
            "previous_hash": previous_hash,
        }
        try:
            digest = hashlib.sha256(canonical_json(unsigned)).hexdigest()
            if event.get("event_hash") != digest:
                raise RuntimeError("durable audit event hash does not match its content")
            if event.get("key_id") != self.key_id:
                raise RuntimeError("durable audit event was signed by a different key")
            signature = base64.b64decode(event.get("signature_ed25519"), validate=True)
            self.public_key.verify(signature, bytes.fromhex(digest))
        except (TypeError, ValueError, InvalidSignature) as exc:
            raise RuntimeError("durable audit event signature or canonical content is invalid") from exc

    def append_event(self, event: dict[str, Any]) -> dict[str, Any]:
        """Atomically append a signed event and the checkpoint for its new head."""
        if not isinstance(event, dict):
            raise TypeError("event must be an object")
        run_id = event.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("event run_id must be a non-empty string")

        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            latest = connection.execute(
                "SELECT sequence, event_hash FROM audit_events WHERE run_id = ? "
                "ORDER BY sequence DESC LIMIT 1",
                (run_id,),
            ).fetchone()
            expected_sequence = 1 if latest is None else latest[0] + 1
            previous_hash = GENESIS_HASH if latest is None else latest[1]
            self._verify_event(event, expected_sequence, previous_hash, run_id)

            body = {
                "schema_version": DURABLE_AUDIT_SCHEMA_VERSION,
                "run_id": run_id,
                "run_nonce": event["run_nonce"],
                "sequence": event["sequence"],
                "head_hash": event["event_hash"],
                "key_id": self.key_id,
                "created_at_utc": datetime.now(timezone.utc).isoformat(
                    timespec="microseconds"
                ).replace("+00:00", "Z"),
            }
            checkpoint_hash = hashlib.sha256(canonical_json(body)).hexdigest()
            signature = self.signing_key.sign(bytes.fromhex(checkpoint_hash))
            checkpoint = {
                **body,
                "checkpoint_hash": checkpoint_hash,
                "signature_ed25519": base64.b64encode(signature).decode("ascii"),
            }

            connection.execute(
                "INSERT INTO audit_events(run_id, sequence, event_hash, event_json) "
                "VALUES (?, ?, ?, ?)",
                (run_id, event["sequence"], event["event_hash"], canonical_json(event).decode("utf-8")),
            )
            connection.execute(
                "INSERT INTO signed_checkpoints(run_id, sequence, head_hash, checkpoint_json) "
                "VALUES (?, ?, ?, ?)",
                (run_id, event["sequence"], event["event_hash"],
                 canonical_json(checkpoint).decode("utf-8")),
            )
            connection.commit()
            self._secure_sidecars()
            return checkpoint
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def load_events(self, run_id: str) -> list[dict[str, Any]]:
        """Load and fully verify a run's persisted event/checkpoint history."""
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id must be a non-empty string")
        connection = self._connect()
        try:
            event_rows = connection.execute(
                "SELECT event_json FROM audit_events WHERE run_id = ? ORDER BY sequence",
                (run_id,),
            ).fetchall()
            checkpoint_rows = connection.execute(
                "SELECT sequence, head_hash, checkpoint_json FROM signed_checkpoints "
                "WHERE run_id = ? ORDER BY sequence",
                (run_id,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise RuntimeError("unable to read durable GHOSTCAP journal") from exc
        finally:
            connection.close()

        events: list[dict[str, Any]] = []
        previous_hash = GENESIS_HASH
        expected_nonce: str | None = None
        checkpoints_by_sequence = {row[0]: (row[1], row[2]) for row in checkpoint_rows}
        for expected_sequence, row in enumerate(event_rows, start=1):
            try:
                event = json.loads(row[0])
            except (TypeError, json.JSONDecodeError) as exc:
                raise RuntimeError("durable audit journal contains invalid JSON") from exc
            self._verify_event(event, expected_sequence, previous_hash, run_id)
            if expected_nonce is None:
                expected_nonce = event["run_nonce"]
            elif event["run_nonce"] != expected_nonce:
                raise RuntimeError("durable audit run nonce changed within a persisted run")
            previous_hash = event["event_hash"]
            events.append(event)

            stored_checkpoint = checkpoints_by_sequence.get(expected_sequence)
            if stored_checkpoint is None or stored_checkpoint[0] != previous_hash:
                raise RuntimeError("durable audit journal is missing a matching signed checkpoint")
            try:
                checkpoint = json.loads(stored_checkpoint[1])
            except (TypeError, json.JSONDecodeError) as exc:
                raise RuntimeError("durable audit checkpoint contains invalid JSON") from exc
            result = verify_signed_checkpoint(
                checkpoint,
                trusted_public_key_b64=base64.b64encode(self.public_bytes).decode("ascii"),
                expected_run_id=run_id,
                expected_run_nonce=event["run_nonce"],
                expected_head_hash=previous_hash,
                expected_sequence=expected_sequence,
            )
            if not result["valid"]:
                raise RuntimeError("durable audit checkpoint failed signature or head validation")

        if len(checkpoints_by_sequence) != len(events):
            raise RuntimeError("durable audit journal contains an orphaned or missing checkpoint")
        return events

    def latest_checkpoint(self, run_id: str) -> dict[str, Any] | None:
        events = self.load_events(run_id)
        if not events:
            return None
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT checkpoint_json FROM signed_checkpoints "
                "WHERE run_id = ? ORDER BY sequence DESC LIMIT 1",
                (run_id,),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            raise RuntimeError("durable audit checkpoint is missing")
        return json.loads(row[0])


def evaluate_capture_v09(
    contract: dict[str, Any],
    trace: list[dict[str, Any]],
    initial_state: dict[str, Any],
    final_state: dict[str, Any],
    evidence: dict[str, Any],
    trust_policy: dict[str, Any],
) -> dict[str, Any]:
    """Require v0.8 signed capture plus a valid durable recovery checkpoint."""
    from .signed_audit_v08 import evaluate_capture_v08

    capture_v08 = evaluate_capture_v08(
        contract, trace, initial_state, final_state, evidence, trust_policy
    )
    policy = trust_policy if isinstance(trust_policy, dict) else {}
    audit = capture_v08.get("signed_audit_validation", {})
    checkpoint = evidence.get("recovery_checkpoint") if isinstance(evidence, dict) else None
    checkpoint_result = verify_signed_checkpoint(
        checkpoint if isinstance(checkpoint, dict) else {},
        trusted_public_key_b64=policy.get("observer_public_key_b64", ""),
        expected_run_id=evidence.get("run_id") if isinstance(evidence, dict) else "",
        expected_run_nonce=policy.get("run_nonce", ""),
        expected_head_hash=audit.get("head_hash", ""),
        expected_sequence=audit.get("event_count", 0),
    )
    strict_success = bool(capture_v08.get("strict_success")) and checkpoint_result["valid"]
    return {
        "capture_schema_version": "0.7.0",
        "signed_audit_schema_version": "0.8.0",
        "durable_audit_schema_version": DURABLE_AUDIT_SCHEMA_VERSION,
        "trace_only_success": capture_v08.get("trace_only_success", False),
        "capture_validated_success": capture_v08.get("capture_validated_success", False),
        "signed_audit_valid": capture_v08.get("signed_audit_valid", False),
        "durable_checkpoint_valid": checkpoint_result["valid"],
        "strict_success": strict_success,
        "verdict_basis": (
            "v0.6 trace score AND v0.7 capture evidence AND "
            "v0.8 signed audit chain AND v0.9 durable signed checkpoint"
        ),
        "capture_validation": capture_v08.get("capture_validation"),
        "signed_audit_validation": audit,
        "durable_checkpoint_validation": checkpoint_result,
    }


__all__ = [
    "DURABLE_AUDIT_SCHEMA_VERSION",
    "DurableAuditJournal",
    "evaluate_capture_v09",
    "verify_signed_checkpoint",
]
