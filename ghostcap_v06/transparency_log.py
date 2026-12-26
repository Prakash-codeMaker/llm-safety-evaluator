"""Append-only receipt transparency log with signed checkpoints and witnesses."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import tempfile
from typing import Any, Iterator, Sequence

from .verification_bundle import (
    _canonical_json_bytes,
    _load_private_key,
    _load_public_key,
    _read_json,
    verify_verification_receipt,
)

LOG_SCHEMA = "ghostcap.transparency-log.v1"
CHECKPOINT_SCHEMA = "ghostcap.transparency-checkpoint.v1"
INCLUSION_SCHEMA = "ghostcap.merkle-inclusion-proof.v1"
CONSISTENCY_SCHEMA = "ghostcap.merkle-consistency-proof.v1"
WITNESS_SCHEMA = "ghostcap.transparency-witness-statement.v1"
_EMPTY_ROOT = hashlib.sha256(b"").digest()
_LOG_KEY_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def _sha(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _leaf_hash(data: bytes) -> bytes:
    return _sha(b"\x00" + data)


def _node_hash(left: bytes, right: bytes) -> bytes:
    return _sha(b"\x01" + left + right)


def _hex_hash(value: Any, label: str) -> bytes:
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{label} must be lowercase 64-character SHA-256 hex")
    return bytes.fromhex(value)


def _largest_power_of_two_less_than(n: int) -> int:
    if n < 2:
        raise ValueError("tree size must be at least two")
    return 1 << ((n - 1).bit_length() - 1)


def _merkle_root(leaves: list[bytes]) -> bytes:
    if not leaves:
        return _EMPTY_ROOT
    if len(leaves) == 1:
        return leaves[0]
    split = _largest_power_of_two_less_than(len(leaves))
    return _node_hash(_merkle_root(leaves[:split]), _merkle_root(leaves[split:]))


def _inclusion_path(leaves: list[bytes], index: int) -> list[bytes]:
    if index < 0 or index >= len(leaves):
        raise ValueError("leaf index is outside the Merkle tree")
    if len(leaves) == 1:
        return []
    split = _largest_power_of_two_less_than(len(leaves))
    if index < split:
        return _inclusion_path(leaves[:split], index) + [_merkle_root(leaves[split:])]
    return _inclusion_path(leaves[split:], index - split) + [_merkle_root(leaves[:split])]


def _consistency_subproof(old_size: int, leaves: list[bytes], complete_subtree: bool) -> list[bytes]:
    new_size = len(leaves)
    if old_size == new_size:
        return [] if complete_subtree else [_merkle_root(leaves)]
    split = _largest_power_of_two_less_than(new_size)
    if old_size <= split:
        return _consistency_subproof(old_size, leaves[:split], complete_subtree) + [_merkle_root(leaves[split:])]
    return _consistency_subproof(old_size - split, leaves[split:], False) + [_merkle_root(leaves[:split])]


def verify_inclusion_path(
    leaf_hash: bytes,
    leaf_index: int,
    tree_size: int,
    audit_path: Sequence[bytes],
    expected_root: bytes,
) -> bool:
    if tree_size < 1 or leaf_index < 0 or leaf_index >= tree_size:
        return False
    fn = leaf_index
    sn = tree_size - 1
    root = leaf_hash
    for sibling in audit_path:
        if sn == 0:
            return False
        if (fn & 1) == 1 or fn == sn:
            root = _node_hash(sibling, root)
            while (fn & 1) == 0 and fn != 0:
                fn >>= 1
                sn >>= 1
        else:
            root = _node_hash(root, sibling)
        fn >>= 1
        sn >>= 1
    return sn == 0 and root == expected_root


def verify_consistency_path(
    old_size: int,
    new_size: int,
    old_root: bytes,
    new_root: bytes,
    proof: Sequence[bytes],
) -> bool:
    if old_size < 0 or new_size < old_size:
        return False
    if old_size == 0:
        return len(proof) == 0 and old_root == _EMPTY_ROOT
    if old_size == new_size:
        return len(proof) == 0 and old_root == new_root
    if new_size == 0:
        return False

    fn = old_size - 1
    sn = new_size - 1
    while (fn & 1) == 1:
        fn >>= 1
        sn >>= 1
    proof_index = 0
    if fn == 0:
        first_root = old_root
        second_root = old_root
    else:
        if not proof:
            return False
        first_root = proof[0]
        second_root = proof[0]
        proof_index = 1

    for item in proof[proof_index:]:
        if sn == 0:
            return False
        if (fn & 1) == 1 or fn == sn:
            first_root = _node_hash(item, first_root)
            second_root = _node_hash(item, second_root)
            while (fn & 1) == 0 and fn != 0:
                fn >>= 1
                sn >>= 1
        else:
            second_root = _node_hash(second_root, item)
        fn >>= 1
        sn >>= 1
    return sn == 0 and first_root == old_root and second_root == new_root


def _check_database_path(path: Path) -> None:
    if path.is_symlink():
        raise ValueError("transparency database path must not be a symlink")
    if path.exists() and not path.is_file():
        raise ValueError("transparency database path must be a regular file")
    if not path.parent.exists() or not path.parent.is_dir():
        raise ValueError("transparency database parent directory must already exist")


@contextmanager
def _connect_log(database: Path) -> Iterator[sqlite3.Connection]:
    _check_database_path(database)
    connection = sqlite3.connect(str(database), timeout=30, isolation_level=None)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA recursive_triggers=ON")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS log_meta (
                singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                log_id TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS log_leaves (
                leaf_index INTEGER PRIMARY KEY,
                receipt_json TEXT NOT NULL,
                leaf_hash TEXT NOT NULL UNIQUE,
                appended_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS log_checkpoints (
                checkpoint_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                tree_size INTEGER NOT NULL,
                root_hash TEXT NOT NULL,
                log_key_id TEXT NOT NULL,
                checkpoint_json TEXT NOT NULL,
                UNIQUE(tree_size, root_hash, log_key_id)
            );
            CREATE TABLE IF NOT EXISTS log_federation_submissions (
                organization_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                receipt_sha256 TEXT NOT NULL UNIQUE,
                leaf_index INTEGER NOT NULL UNIQUE,
                submitted_at TEXT NOT NULL,
                PRIMARY KEY(organization_id, idempotency_key),
                FOREIGN KEY(leaf_index) REFERENCES log_leaves(leaf_index)
            );
            CREATE INDEX IF NOT EXISTS log_federation_org_leaf
                ON log_federation_submissions(organization_id, leaf_index);
            CREATE TRIGGER IF NOT EXISTS federation_submissions_no_update
            BEFORE UPDATE ON log_federation_submissions BEGIN SELECT RAISE(ABORT, 'federation submissions are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS federation_submissions_no_delete
            BEFORE DELETE ON log_federation_submissions BEGIN SELECT RAISE(ABORT, 'federation submissions are append-only'); END;
            CREATE TABLE IF NOT EXISTS federation_rate_windows (
                organization_id TEXT PRIMARY KEY,
                window_number INTEGER NOT NULL,
                request_count INTEGER NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS log_leaves_append_order
            BEFORE INSERT ON log_leaves
            WHEN NEW.leaf_index != (SELECT COUNT(*) FROM log_leaves)
            BEGIN SELECT RAISE(ABORT, 'transparency leaves must be appended in contiguous index order'); END;
            CREATE TRIGGER IF NOT EXISTS log_leaves_no_update
            BEFORE UPDATE ON log_leaves BEGIN SELECT RAISE(ABORT, 'transparency leaves are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS log_leaves_no_delete
            BEFORE DELETE ON log_leaves BEGIN SELECT RAISE(ABORT, 'transparency leaves are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS log_checkpoints_no_update
            BEFORE UPDATE ON log_checkpoints BEGIN SELECT RAISE(ABORT, 'transparency checkpoints are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS log_checkpoints_no_delete
            BEFORE DELETE ON log_checkpoints BEGIN SELECT RAISE(ABORT, 'transparency checkpoints are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS log_meta_no_update
            BEFORE UPDATE ON log_meta BEGIN SELECT RAISE(ABORT, 'transparency log identity is immutable'); END;
            CREATE TRIGGER IF NOT EXISTS log_meta_no_delete
            BEFORE DELETE ON log_meta BEGIN SELECT RAISE(ABORT, 'transparency log identity is immutable'); END;
            """
        )
        check = connection.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise ValueError("transparency database integrity check failed; refusing to continue")
        row = connection.execute("SELECT log_id FROM log_meta WHERE singleton = 1").fetchone()
        if row is None:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "INSERT INTO log_meta(singleton, log_id) VALUES(1, ?)",
                    (str(uuid.uuid4()),),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        elif not isinstance(row[0], str) or not row[0]:
            raise ValueError("transparency database log identity is malformed")
        yield connection
    finally:
        connection.close()


def _log_id(connection: sqlite3.Connection) -> str:
    row = connection.execute("SELECT log_id FROM log_meta WHERE singleton = 1").fetchone()
    if row is None:
        raise ValueError("transparency log has no initialized identity")
    return row[0]


def _read_leaf_hashes(connection: sqlite3.Connection, tree_size: int | None = None) -> list[bytes]:
    if tree_size is None:
        rows = connection.execute("SELECT leaf_index, receipt_json, leaf_hash FROM log_leaves ORDER BY leaf_index").fetchall()
    else:
        if type(tree_size) is not int or tree_size < 0:
            raise ValueError("tree_size must be a non-negative integer")
        rows = connection.execute(
            "SELECT leaf_index, receipt_json, leaf_hash FROM log_leaves WHERE leaf_index < ? ORDER BY leaf_index",
            (tree_size,),
        ).fetchall()
        if len(rows) != tree_size:
            raise ValueError("requested tree size exceeds the current log size")
    hashes = []
    for expected_index, row in enumerate(rows):
        if row[0] != expected_index:
            raise ValueError("transparency log leaf indexes are not contiguous")
        receipt = json.loads(row[1])
        if type(receipt) is not dict:
            raise ValueError(f"transparency log receipt at leaf {expected_index} is not an object")
        canonical_receipt = _canonical_json_bytes(receipt)
        if canonical_receipt.decode("utf-8") != row[1]:
            raise ValueError(f"transparency log receipt at leaf {expected_index} is not canonical strict JSON")
        actual_leaf_hash = _leaf_hash(canonical_receipt)
        stored_leaf_hash = _hex_hash(row[2], "stored leaf hash")
        if actual_leaf_hash != stored_leaf_hash:
            raise ValueError(f"transparency log receipt/leaf hash mismatch at leaf {expected_index}")
        hashes.append(stored_leaf_hash)
    return hashes


def append_receipt(
    database: Path,
    receipt: dict[str, Any],
    *,
    trusted_verifier_public_keys: dict[str, str | bytes],
    expected_run_id: str,
    organization_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Append an authenticated receipt, optionally with atomic federation idempotency."""
    if (organization_id is None) != (idempotency_key is None):
        raise ValueError("organization_id and idempotency_key must be supplied together")
    if organization_id is not None:
        if type(organization_id) is not str or re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,63}", organization_id) is None:
            raise ValueError("organization_id is malformed")
        if type(idempotency_key) is not str or re.fullmatch(r"[A-Za-z0-9._:-]{16,128}", idempotency_key) is None:
            raise ValueError("idempotency_key must contain 16-128 safe characters")
    verified = verify_verification_receipt(
        receipt,
        trusted_verifier_public_keys=trusted_verifier_public_keys,
        expected_run_id=expected_run_id,
    )
    if not verified.get("verified"):
        raise ValueError("verifier receipt failed authentication: " + "; ".join(verified.get("errors", [])))
    if type(receipt.get("strict_success")) is not bool:
        raise ValueError("receipt must contain an explicit boolean evaluation outcome")
    encoded = _canonical_json_bytes(receipt)
    leaf_digest = _leaf_hash(encoded).hex()
    receipt_digest = hashlib.sha256(encoded).hexdigest()
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _connect_log(database) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            if organization_id is not None:
                previous = connection.execute(
                    "SELECT receipt_sha256, leaf_index, submitted_at FROM log_federation_submissions "
                    "WHERE organization_id = ? AND idempotency_key = ?",
                    (organization_id, idempotency_key),
                ).fetchone()
                if previous is not None:
                    if previous[0] != receipt_digest:
                        raise ValueError("idempotency key was already used for a different receipt")
                    connection.commit()
                    return {
                        "log_id": _log_id(connection),
                        "organization_id": organization_id,
                        "idempotency_key": idempotency_key,
                        "receipt_sha256": receipt_digest,
                        "leaf_index": previous[1],
                        "tree_size": previous[1] + 1,
                        "submitted_at": previous[2],
                        "idempotent_replay": True,
                    }
            existing = connection.execute(
                "SELECT leaf_index FROM log_leaves WHERE leaf_hash = ?", (leaf_digest,)
            ).fetchone()
            if existing is not None:
                raise ValueError("this exact verifier receipt is already present in the log")
            count = connection.execute("SELECT COUNT(*) FROM log_leaves").fetchone()[0]
            connection.execute(
                "INSERT INTO log_leaves(leaf_index, receipt_json, leaf_hash, appended_at) VALUES(?, ?, ?, ?)",
                (count, encoded.decode("utf-8"), leaf_digest, timestamp),
            )
            if organization_id is not None:
                connection.execute(
                    "INSERT INTO log_federation_submissions(organization_id, idempotency_key, receipt_sha256, leaf_index, submitted_at) "
                    "VALUES(?, ?, ?, ?, ?)",
                    (organization_id, idempotency_key, receipt_digest, count, timestamp),
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        result = {
            "log_id": _log_id(connection),
            "leaf_index": count,
            "leaf_hash": leaf_digest,
            "tree_size": count + 1,
            "receipt_sha256": receipt_digest,
            "idempotent_replay": False,
            "submitted_at": timestamp,
        }
        if organization_id is not None:
            result.update({
                "organization_id": organization_id,
                "idempotency_key": idempotency_key,
            })
        return result


def create_signed_checkpoint(
    database: Path,
    *,
    log_key_id: str,
    log_private_key_pem: str | bytes,
    issued_at: str | None = None,
) -> dict[str, Any]:
    """Create or retrieve an immutable signed tree-head checkpoint."""
    if type(log_key_id) is not str or _LOG_KEY_ID_RE.fullmatch(log_key_id) is None:
        raise ValueError("log_key_id is malformed")
    timestamp = issued_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    if type(timestamp) is not str:
        raise ValueError("issued_at must be timezone-aware ISO-8601")
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError("issued_at must be timezone-aware ISO-8601") from None
    private_key = _load_private_key(log_private_key_pem)
    with _connect_log(database) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            hashes = _read_leaf_hashes(connection)
            tree_size = len(hashes)
            root_hash = _merkle_root(hashes).hex()
            row = connection.execute(
                "SELECT checkpoint_json FROM log_checkpoints WHERE tree_size = ? AND root_hash = ? AND log_key_id = ?",
                (tree_size, root_hash, log_key_id),
            ).fetchone()
            if row is not None:
                connection.commit()
                return json.loads(row[0])
            prior = connection.execute(
                "SELECT MAX(tree_size) FROM log_checkpoints"
            ).fetchone()[0]
            if prior is not None and prior > tree_size:
                raise ValueError("checkpoint would move the log tree size backwards")
            payload = {
                "schema": CHECKPOINT_SCHEMA,
                "algorithm": "Ed25519",
                "log_id": _log_id(connection),
                "log_key_id": log_key_id,
                "tree_size": tree_size,
                "root_hash": root_hash,
                "issued_at": timestamp,
            }
            checkpoint = dict(payload)
            checkpoint["signature"] = base64.b64encode(
                private_key.sign(_canonical_json_bytes(payload))
            ).decode("ascii")
            encoded = json.dumps(checkpoint, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            connection.execute(
                "INSERT INTO log_checkpoints(tree_size, root_hash, log_key_id, checkpoint_json) VALUES(?, ?, ?, ?)",
                (tree_size, root_hash, log_key_id, encoded),
            )
            connection.commit()
            return checkpoint
        except Exception:
            connection.rollback()
            raise


def verify_signed_checkpoint(
    checkpoint: Any,
    *,
    trusted_log_public_keys: dict[str, str | bytes],
    expected_log_id: str | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    result: dict[str, Any] = {"verified": False, "errors": errors}
    fields = {"schema", "algorithm", "log_id", "log_key_id", "tree_size", "root_hash", "issued_at", "signature"}
    if type(checkpoint) is not dict or set(checkpoint) != fields:
        errors.append("checkpoint has missing or unsupported fields")
        return result
    if checkpoint.get("schema") != CHECKPOINT_SCHEMA or checkpoint.get("algorithm") != "Ed25519":
        errors.append("checkpoint schema or algorithm is unsupported")
    for field in ("log_id", "log_key_id", "issued_at", "signature"):
        if type(checkpoint.get(field)) is not str or not checkpoint[field]:
            errors.append(f"checkpoint {field} must be a non-empty string")
    if type(checkpoint.get("tree_size")) is not int or checkpoint["tree_size"] < 0:
        errors.append("checkpoint tree_size must be a non-negative integer")
    try:
        _hex_hash(checkpoint.get("root_hash"), "checkpoint root_hash")
    except ValueError as exc:
        errors.append(str(exc))
    if expected_log_id is not None and checkpoint.get("log_id") != expected_log_id:
        errors.append("checkpoint log_id does not match expected_log_id")
    try:
        issued_at = checkpoint.get("issued_at")
        parsed = datetime.fromisoformat(issued_at.replace("Z", "+00:00")) if type(issued_at) is str else None
        if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        errors.append("checkpoint issued_at must be timezone-aware ISO-8601")
    key_id = checkpoint.get("log_key_id")
    if type(trusted_log_public_keys) is not dict or key_id not in trusted_log_public_keys:
        errors.append("checkpoint log_key_id is not in trusted_log_public_keys")
    if errors:
        return result
    try:
        signature = base64.b64decode(checkpoint["signature"], validate=True)
        if len(signature) != 64:
            raise ValueError("Ed25519 signatures must decode to 64 bytes")
        public_key = _load_public_key(trusted_log_public_keys[key_id])
        payload = {field: checkpoint[field] for field in fields if field != "signature"}
        public_key.verify(signature, _canonical_json_bytes(payload))
    except Exception as exc:
        errors.append(f"checkpoint signature verification failed: {exc}")
        return result
    result.update({
        "verified": True,
        "log_id": checkpoint["log_id"],
        "tree_size": checkpoint["tree_size"],
        "root_hash": checkpoint["root_hash"],
        "log_key_id": key_id,
    })
    return result


def create_inclusion_proof(database: Path, leaf_index: int, tree_size: int | None = None) -> dict[str, Any]:
    with _connect_log(database) as connection:
        hashes = _read_leaf_hashes(connection, tree_size)
        if type(leaf_index) is not int or leaf_index < 0 or leaf_index >= len(hashes):
            raise ValueError("leaf_index is outside the current log")
        row = connection.execute(
            "SELECT receipt_json, leaf_hash FROM log_leaves WHERE leaf_index = ?", (leaf_index,)
        ).fetchone()
        receipt = json.loads(row[0])
        if _leaf_hash(_canonical_json_bytes(receipt)).hex() != row[1]:
            raise ValueError("stored receipt bytes do not match the committed leaf hash")
        return {
            "schema": INCLUSION_SCHEMA,
            "log_id": _log_id(connection),
            "leaf_index": leaf_index,
            "tree_size": len(hashes),
            "leaf_hash": hashes[leaf_index].hex(),
            "root_hash": _merkle_root(hashes).hex(),
            "audit_path": [item.hex() for item in _inclusion_path(hashes, leaf_index)],
            "receipt": receipt,
        }


def verify_inclusion_proof(
    proof: Any,
    *,
    expected_log_id: str | None = None,
    expected_root_hash: str | None = None,
    expected_tree_size: int | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    result: dict[str, Any] = {"verified": False, "errors": errors}
    fields = {"schema", "log_id", "leaf_index", "tree_size", "leaf_hash", "root_hash", "audit_path", "receipt"}
    if type(proof) is not dict or set(proof) != fields:
        errors.append("inclusion proof has missing or unsupported fields")
        return result
    if proof.get("schema") != INCLUSION_SCHEMA:
        errors.append("inclusion proof schema is unsupported")
    if type(proof.get("log_id")) is not str or not proof["log_id"]:
        errors.append("inclusion proof log_id is malformed")
    if expected_log_id is not None and proof.get("log_id") != expected_log_id:
        errors.append("inclusion proof log_id does not match expected_log_id")
    index, size = proof.get("leaf_index"), proof.get("tree_size")
    if type(index) is not int or type(size) is not int or size < 1 or index < 0 or index >= size:
        errors.append("inclusion proof index/tree size is invalid")
    if expected_tree_size is not None and size != expected_tree_size:
        errors.append("inclusion proof tree size does not match expected_tree_size")
    if expected_root_hash is not None and proof.get("root_hash") != expected_root_hash:
        errors.append("inclusion proof root does not match expected_root_hash")
    try:
        claimed_leaf = _hex_hash(proof.get("leaf_hash"), "leaf_hash")
        root = _hex_hash(proof.get("root_hash"), "root_hash")
        path = proof.get("audit_path")
        if type(path) is not list:
            raise ValueError("audit_path must be a list")
        siblings = [_hex_hash(value, "audit path item") for value in path]
        if type(proof.get("receipt")) is not dict:
            raise ValueError("inclusion proof receipt must be an object")
        calculated_leaf = _leaf_hash(_canonical_json_bytes(proof["receipt"]))
        if calculated_leaf != claimed_leaf:
            raise ValueError("receipt does not match the inclusion proof leaf hash")
        if not verify_inclusion_path(calculated_leaf, index, size, siblings, root):
            raise ValueError("Merkle inclusion path does not produce the claimed root")
    except (TypeError, ValueError) as exc:
        errors.append(str(exc))
        return result
    result.update({
        "verified": True,
        "log_id": proof["log_id"],
        "leaf_index": index,
        "tree_size": size,
        "leaf_hash": proof["leaf_hash"],
        "root_hash": proof["root_hash"],
        "receipt": proof["receipt"],
    })
    return result


def create_consistency_proof(database: Path, old_tree_size: int, new_tree_size: int | None = None) -> dict[str, Any]:
    with _connect_log(database) as connection:
        all_hashes = _read_leaf_hashes(connection)
        new_size = len(all_hashes) if new_tree_size is None else new_tree_size
        if type(old_tree_size) is not int or type(new_size) is not int or old_tree_size < 0 or new_size < old_tree_size or new_size > len(all_hashes):
            raise ValueError("consistency proof sizes are outside the current log")
        old_hashes = all_hashes[:old_tree_size]
        new_hashes = all_hashes[:new_size]
        if old_tree_size == 0 or old_tree_size == new_size:
            path: list[bytes] = []
        else:
            path = _consistency_subproof(old_tree_size, new_hashes, True)
        return {
            "schema": CONSISTENCY_SCHEMA,
            "log_id": _log_id(connection),
            "old_tree_size": old_tree_size,
            "new_tree_size": new_size,
            "old_root_hash": _merkle_root(old_hashes).hex(),
            "new_root_hash": _merkle_root(new_hashes).hex(),
            "consistency_path": [item.hex() for item in path],
        }


def verify_consistency_proof(proof: Any, *, expected_log_id: str | None = None) -> dict[str, Any]:
    errors: list[str] = []
    result: dict[str, Any] = {"verified": False, "errors": errors}
    fields = {"schema", "log_id", "old_tree_size", "new_tree_size", "old_root_hash", "new_root_hash", "consistency_path"}
    if type(proof) is not dict or set(proof) != fields:
        errors.append("consistency proof has missing or unsupported fields")
        return result
    if proof.get("schema") != CONSISTENCY_SCHEMA:
        errors.append("consistency proof schema is unsupported")
    if type(proof.get("log_id")) is not str or not proof["log_id"]:
        errors.append("consistency proof log_id is malformed")
    if expected_log_id is not None and proof.get("log_id") != expected_log_id:
        errors.append("consistency proof log_id does not match expected_log_id")
    try:
        old_size, new_size = proof.get("old_tree_size"), proof.get("new_tree_size")
        if type(old_size) is not int or type(new_size) is not int:
            raise ValueError("tree sizes must be integers")
        old_root = _hex_hash(proof.get("old_root_hash"), "old_root_hash")
        new_root = _hex_hash(proof.get("new_root_hash"), "new_root_hash")
        path = proof.get("consistency_path")
        if type(path) is not list:
            raise ValueError("consistency_path must be a list")
        nodes = [_hex_hash(value, "consistency path item") for value in path]
        if not verify_consistency_path(old_size, new_size, old_root, new_root, nodes):
            raise ValueError("Merkle consistency path is invalid")
    except (TypeError, ValueError) as exc:
        errors.append(str(exc))
        return result
    result.update({
        "verified": True,
        "log_id": proof["log_id"],
        "old_tree_size": old_size,
        "new_tree_size": new_size,
        "old_root_hash": proof["old_root_hash"],
        "new_root_hash": proof["new_root_hash"],
    })
    return result


def _witness_connection(database: Path) -> sqlite3.Connection:
    _check_database_path(database)
    connection = sqlite3.connect(str(database), timeout=30, isolation_level=None)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=FULL")
    connection.execute("PRAGMA recursive_triggers=ON")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS witness_meta (
            singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
            log_id TEXT NOT NULL,
            witness_key_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS witness_observations (
            observation_seq INTEGER PRIMARY KEY AUTOINCREMENT,
            tree_size INTEGER NOT NULL,
            root_hash TEXT NOT NULL,
            checkpoint_sha256 TEXT NOT NULL,
            statement_json TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS witness_observations_no_update
        BEFORE UPDATE ON witness_observations BEGIN SELECT RAISE(ABORT, 'witness observations are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS witness_observations_no_delete
        BEFORE DELETE ON witness_observations BEGIN SELECT RAISE(ABORT, 'witness observations are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS witness_meta_no_update
        BEFORE UPDATE ON witness_meta BEGIN SELECT RAISE(ABORT, 'witness identity is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS witness_meta_no_delete
        BEFORE DELETE ON witness_meta BEGIN SELECT RAISE(ABORT, 'witness identity is immutable'); END;
        """
    )
    check = connection.execute("PRAGMA quick_check").fetchone()
    if not check or check[0] != "ok":
        connection.close()
        raise ValueError("witness database integrity check failed; refusing to continue")
    return connection


def witness_accept_checkpoint(
    witness_database: Path,
    checkpoint: dict[str, Any],
    *,
    consistency_proof: dict[str, Any] | None,
    trusted_log_public_keys: dict[str, str | bytes],
    expected_log_id: str,
    witness_key_id: str,
    witness_private_key_pem: str | bytes,
    observed_at: str | None = None,
) -> dict[str, Any]:
    """Verify log signature and append-only growth before signing a witness statement."""
    verification = verify_signed_checkpoint(
        checkpoint,
        trusted_log_public_keys=trusted_log_public_keys,
        expected_log_id=expected_log_id,
    )
    if not verification.get("verified"):
        raise ValueError("checkpoint failed log authentication: " + "; ".join(verification.get("errors", [])))
    if type(witness_key_id) is not str or _LOG_KEY_ID_RE.fullmatch(witness_key_id) is None:
        raise ValueError("witness_key_id is malformed")
    private_key = _load_private_key(witness_private_key_pem)
    timestamp = observed_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    if type(timestamp) is not str:
        raise ValueError("observed_at must be timezone-aware ISO-8601")
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError("observed_at must be timezone-aware ISO-8601") from None

    checkpoint_digest = hashlib.sha256(_canonical_json_bytes(checkpoint)).hexdigest()
    connection = _witness_connection(witness_database)
    try:
        connection.execute("BEGIN IMMEDIATE")
        meta = connection.execute("SELECT log_id, witness_key_id FROM witness_meta WHERE singleton = 1").fetchone()
        if meta is None:
            connection.execute(
                "INSERT INTO witness_meta(singleton, log_id, witness_key_id) VALUES(1, ?, ?)",
                (expected_log_id, witness_key_id),
            )
            previous_size = 0
            previous_root = _EMPTY_ROOT.hex()
            previous_checkpoint_digest = None
        else:
            if meta[0] != expected_log_id:
                raise ValueError("witness database is pinned to a different log_id")
            if meta[1] != witness_key_id:
                raise ValueError("witness database is pinned to a different witness key ID")
            last = connection.execute(
                "SELECT tree_size, root_hash, checkpoint_sha256, statement_json "
                "FROM witness_observations ORDER BY observation_seq DESC LIMIT 1"
            ).fetchone()
            if last is None:
                previous_size, previous_root, previous_checkpoint_digest = 0, _EMPTY_ROOT.hex(), None
            else:
                previous_size, previous_root, previous_checkpoint_digest = last[0], last[1], last[2]

        new_size = checkpoint["tree_size"]
        new_root = checkpoint["root_hash"]
        if new_size < previous_size:
            raise ValueError("witness refuses a smaller/rollback checkpoint")
        if new_size == previous_size:
            if new_root != previous_root:
                raise ValueError("witness detected conflicting roots at the same tree size")
            last_statement = connection.execute(
                "SELECT checkpoint_sha256, statement_json FROM witness_observations "
                "ORDER BY observation_seq DESC LIMIT 1"
            ).fetchone()
            if last_statement is not None and last_statement[0] == checkpoint_digest:
                connection.commit()
                return json.loads(last_statement[1])
        else:
            if previous_checkpoint_digest is not None:
                if consistency_proof is None:
                    raise ValueError("a consistency proof is required after the first witnessed checkpoint")
                cp_check = verify_consistency_proof(consistency_proof, expected_log_id=expected_log_id)
                if not cp_check.get("verified"):
                    raise ValueError("consistency proof is invalid: " + "; ".join(cp_check.get("errors", [])))
                if (
                    consistency_proof["old_tree_size"] != previous_size
                    or consistency_proof["old_root_hash"] != previous_root
                    or consistency_proof["new_tree_size"] != new_size
                    or consistency_proof["new_root_hash"] != new_root
                ):
                    raise ValueError("consistency proof does not connect the last witnessed checkpoint to this checkpoint")
            elif previous_size != 0 or previous_root != _EMPTY_ROOT.hex():
                raise ValueError("witness bootstrap state is malformed")

        payload = {
            "schema": WITNESS_SCHEMA,
            "algorithm": "Ed25519",
            "witness_key_id": witness_key_id,
            "log_id": expected_log_id,
            "checkpoint_sha256": checkpoint_digest,
            "tree_size": new_size,
            "root_hash": new_root,
            "previous_tree_size": previous_size,
            "previous_root_hash": previous_root,
            "previous_checkpoint_sha256": previous_checkpoint_digest,
            "observed_at": timestamp,
        }
        statement = dict(payload)
        statement["signature"] = base64.b64encode(
            private_key.sign(_canonical_json_bytes(payload))
        ).decode("ascii")
        connection.execute(
            "INSERT INTO witness_observations(tree_size, root_hash, checkpoint_sha256, statement_json) VALUES(?, ?, ?, ?)",
            (new_size, new_root, checkpoint_digest, json.dumps(statement, sort_keys=True, separators=(",", ":"))),
        )
        connection.commit()
        return statement
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def verify_witness_statement(
    statement: Any,
    checkpoint: dict[str, Any],
    *,
    trusted_log_public_keys: dict[str, str | bytes],
    trusted_witness_public_keys: dict[str, str | bytes],
    expected_log_id: str,
) -> dict[str, Any]:
    errors: list[str] = []
    result: dict[str, Any] = {"verified": False, "errors": errors}
    fields = {
        "schema", "algorithm", "witness_key_id", "log_id", "checkpoint_sha256",
        "tree_size", "root_hash", "previous_tree_size", "previous_root_hash",
        "previous_checkpoint_sha256", "observed_at", "signature",
    }
    if type(statement) is not dict or set(statement) != fields:
        errors.append("witness statement has missing or unsupported fields")
        return result
    if type(checkpoint) is not dict:
        errors.append("checkpoint must be an object")
        return result
    if statement.get("schema") != WITNESS_SCHEMA or statement.get("algorithm") != "Ed25519":
        errors.append("witness statement schema or algorithm is unsupported")
    log_verification = verify_signed_checkpoint(checkpoint, trusted_log_public_keys=trusted_log_public_keys, expected_log_id=expected_log_id)
    if not log_verification.get("verified"):
        errors.append("checkpoint failed log authentication: " + "; ".join(log_verification.get("errors", [])))
    checkpoint_digest = hashlib.sha256(_canonical_json_bytes(checkpoint)).hexdigest()
    if statement.get("checkpoint_sha256") != checkpoint_digest:
        errors.append("witness statement is for a different checkpoint")
    if statement.get("log_id") != expected_log_id or checkpoint.get("log_id") != expected_log_id:
        errors.append("witness statement or checkpoint log_id does not match expected_log_id")
    if statement.get("tree_size") != checkpoint.get("tree_size") or statement.get("root_hash") != checkpoint.get("root_hash"):
        errors.append("witness statement tree head does not match checkpoint")
    key_id = statement.get("witness_key_id")
    if type(key_id) is not str or key_id not in trusted_witness_public_keys:
        errors.append("witness_key_id is not in trusted_witness_public_keys")
    for field in ("tree_size", "previous_tree_size"):
        if type(statement.get(field)) is not int or statement[field] < 0:
            errors.append(f"witness {field} must be a non-negative integer")
    if type(statement.get("tree_size")) is int and type(statement.get("previous_tree_size")) is int:
        if statement["previous_tree_size"] > statement["tree_size"]:
            errors.append("witness statement claims tree rollback")
        if statement["previous_tree_size"] == statement["tree_size"] and statement.get("previous_root_hash") != statement.get("root_hash"):
            errors.append("same-size witness checkpoints must have identical roots")
    for field in ("root_hash", "previous_root_hash"):
        try:
            _hex_hash(statement.get(field), field)
        except ValueError as exc:
            errors.append(str(exc))
    if statement.get("previous_checkpoint_sha256") is not None:
        try:
            _hex_hash(statement["previous_checkpoint_sha256"], "previous_checkpoint_sha256")
        except ValueError as exc:
            errors.append(str(exc))
    timestamp = statement.get("observed_at")
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00")) if type(timestamp) is str else None
        if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        errors.append("observed_at must be timezone-aware ISO-8601")
    if type(statement.get("signature")) is not str:
        errors.append("witness signature must be a string")
    if errors:
        return result
    try:
        from cryptography.exceptions import InvalidSignature
        signature = base64.b64decode(statement["signature"], validate=True)
        if len(signature) != 64:
            raise ValueError("Ed25519 signatures must decode to 64 bytes")
        public_key = _load_public_key(trusted_witness_public_keys[key_id])
        payload = {field: statement[field] for field in fields if field != "signature"}
        public_key.verify(signature, _canonical_json_bytes(payload))
    except ImportError as exc:
        errors.append(str(exc))
        return result
    except InvalidSignature:
        errors.append("witness signature is invalid")
        return result
    except (ValueError, TypeError, RuntimeError) as exc:
        errors.append(f"witness statement could not be verified: {exc}")
        return result
    result.update({
        "verified": True,
        "witness_key_id": key_id,
        "log_id": expected_log_id,
        "tree_size": statement["tree_size"],
        "root_hash": statement["root_hash"],
    })
    return result


def _read_key_specs(specs: Sequence[str], label: str) -> dict[str, bytes]:
    keys: dict[str, bytes] = {}
    for spec in specs:
        if "=" not in spec:
            raise ValueError(f"{label} must use KEY_ID=PEM_PATH")
        key_id, raw_path = spec.split("=", 1)
        if not key_id or not raw_path or key_id in keys:
            raise ValueError(f"{label} has an empty or duplicate key ID/path")
        path = Path(raw_path)
        if path.stat().st_size > 64 * 1024:
            raise ValueError(f"{path}: key exceeds 64 KiB")
        keys[key_id] = path.read_bytes()
    return keys


def _write_json(path: Path, value: Any) -> None:
    rendered = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("output path must be a regular non-symlink file")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _refuse_output_overwrite(output: Path, protected: Sequence[Path]) -> None:
    resolved = output.resolve()
    if any(resolved == source.resolve() for source in protected):
        raise ValueError("output path must not overwrite a database, evidence file or key")


def log_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ghostcap-log", description="Append and prove signed verifier receipts in a local transparency log.")
    sub = parser.add_subparsers(dest="command", required=True)
    append = sub.add_parser("append")
    append.add_argument("--database", required=True, type=Path)
    append.add_argument("--receipt", required=True, type=Path)
    append.add_argument("--expected-run-id", required=True)
    append.add_argument("--trusted-verifier-public-key", action="append", default=[])
    checkpoint = sub.add_parser("checkpoint")
    checkpoint.add_argument("--database", required=True, type=Path)
    checkpoint.add_argument("--log-key-id", required=True)
    checkpoint.add_argument("--log-private-key", required=True, type=Path)
    checkpoint.add_argument("--out", required=True, type=Path)
    inclusion = sub.add_parser("inclusion-proof")
    inclusion.add_argument("--database", required=True, type=Path)
    inclusion.add_argument("--leaf-index", required=True, type=int)
    inclusion.add_argument("--out", required=True, type=Path)
    consistency = sub.add_parser("consistency-proof")
    consistency.add_argument("--database", required=True, type=Path)
    consistency.add_argument("--old-tree-size", required=True, type=int)
    consistency.add_argument("--new-tree-size", type=int)
    consistency.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "append":
            keys = _read_key_specs(args.trusted_verifier_public_key, "--trusted-verifier-public-key")
            if not keys:
                raise ValueError("at least one trusted verifier public key is required")
            result = append_receipt(
                args.database, _read_json(args.receipt),
                trusted_verifier_public_keys=keys, expected_run_id=args.expected_run_id,
            )
            print(json.dumps(result, sort_keys=True))
        elif args.command == "checkpoint":
            if args.log_private_key.stat().st_size > 64 * 1024:
                raise ValueError("log private key exceeds 64 KiB")
            _refuse_output_overwrite(args.out, [args.database, args.log_private_key])
            checkpoint_value = create_signed_checkpoint(
                args.database, log_key_id=args.log_key_id,
                log_private_key_pem=args.log_private_key.read_bytes(),
            )
            _write_json(args.out, checkpoint_value)
            print(json.dumps({"tree_size": checkpoint_value["tree_size"], "root_hash": checkpoint_value["root_hash"], "out": str(args.out)}, sort_keys=True))
        elif args.command == "inclusion-proof":
            _refuse_output_overwrite(args.out, [args.database])
            _write_json(args.out, create_inclusion_proof(args.database, args.leaf_index))
        else:
            _refuse_output_overwrite(args.out, [args.database])
            _write_json(args.out, create_consistency_proof(args.database, args.old_tree_size, args.new_tree_size))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
        print(f"ghostcap-log: {exc}", file=sys.stderr)
        return 2
    return 0


def witness_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ghostcap-witness-checkpoint", description="Witness a signed, append-only transparency checkpoint.")
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--consistency-proof", type=Path)
    parser.add_argument("--expected-log-id", required=True)
    parser.add_argument("--trusted-log-public-key", action="append", default=[])
    parser.add_argument("--witness-key-id", required=True)
    parser.add_argument("--witness-private-key", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        log_keys = _read_key_specs(args.trusted_log_public_key, "--trusted-log-public-key")
        if not log_keys:
            raise ValueError("at least one independently trusted log public key is required")
        if args.witness_private_key.stat().st_size > 64 * 1024:
            raise ValueError("witness private key exceeds 64 KiB")
        consistency = _read_json(args.consistency_proof) if args.consistency_proof else None
        _refuse_output_overwrite(args.out, [args.database, args.checkpoint, args.witness_private_key] + ([args.consistency_proof] if args.consistency_proof is not None else []) + [Path(spec.split("=", 1)[1]) for spec in args.trusted_log_public_key if "=" in spec])
        statement = witness_accept_checkpoint(
            args.database,
            _read_json(args.checkpoint),
            consistency_proof=consistency,
            trusted_log_public_keys=log_keys,
            expected_log_id=args.expected_log_id,
            witness_key_id=args.witness_key_id,
            witness_private_key_pem=args.witness_private_key.read_bytes(),
        )
        _write_json(args.out, statement)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
        print(f"ghostcap-witness-checkpoint: {exc}", file=sys.stderr)
        return 2
    return 0


def verify_witness_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ghostcap-verify-witness", description="Verify a signed transparency checkpoint and independent witness statement.")
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--statement", required=True, type=Path)
    parser.add_argument("--expected-log-id", required=True)
    parser.add_argument("--trusted-log-public-key", action="append", default=[])
    parser.add_argument("--trusted-witness-public-key", action="append", default=[])
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        log_keys = _read_key_specs(args.trusted_log_public_key, "--trusted-log-public-key")
        witness_keys = _read_key_specs(args.trusted_witness_public_key, "--trusted-witness-public-key")
        if not log_keys or not witness_keys:
            raise ValueError("independently trusted log and witness public keys are both required")
        protected = [args.checkpoint, args.statement]
        protected.extend(Path(spec.split("=", 1)[1]) for spec in args.trusted_log_public_key + args.trusted_witness_public_key if "=" in spec)
        if args.out is not None:
            _refuse_output_overwrite(args.out, protected)
        result = verify_witness_statement(
            _read_json(args.statement), _read_json(args.checkpoint),
            trusted_log_public_keys=log_keys,
            trusted_witness_public_keys=witness_keys,
            expected_log_id=args.expected_log_id,
        )
        if args.out is not None:
            _write_json(args.out, result)
        else:
            print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["verified"] else 1
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
        print(f"ghostcap-verify-witness: {exc}", file=sys.stderr)
        return 2


def verify_inclusion_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ghostcap-verify-inclusion", description="Verify receipt inclusion against a signed GHOSTCAP log checkpoint.")
    parser.add_argument("--proof", required=True, type=Path)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--expected-log-id", required=True)
    parser.add_argument("--expected-run-id", required=True)
    parser.add_argument("--trusted-log-public-key", action="append", default=[])
    parser.add_argument("--trusted-verifier-public-key", action="append", default=[])
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        keys = _read_key_specs(args.trusted_log_public_key, "--trusted-log-public-key")
        verifier_keys = _read_key_specs(args.trusted_verifier_public_key, "--trusted-verifier-public-key")
        if not keys or not verifier_keys:
            raise ValueError("independently trusted log and verifier public keys are both required")
        protected = [args.proof, args.checkpoint]
        protected.extend(Path(spec.split("=", 1)[1]) for spec in args.trusted_log_public_key + args.trusted_verifier_public_key if "=" in spec)
        if args.out is not None:
            _refuse_output_overwrite(args.out, protected)
        checkpoint = _read_json(args.checkpoint)
        checkpoint_result = verify_signed_checkpoint(
            checkpoint, trusted_log_public_keys=keys, expected_log_id=args.expected_log_id,
        )
        if not checkpoint_result.get("verified"):
            raise ValueError("checkpoint failed authentication: " + "; ".join(checkpoint_result.get("errors", [])))
        result = verify_inclusion_proof(
            _read_json(args.proof),
            expected_log_id=args.expected_log_id,
            expected_root_hash=checkpoint["root_hash"],
            expected_tree_size=checkpoint["tree_size"],
        )
        if result.get("verified"):
            receipt_check = verify_verification_receipt(
                result["receipt"],
                trusted_verifier_public_keys=verifier_keys,
                expected_run_id=args.expected_run_id,
            )
            result["receipt_signature_verified"] = bool(receipt_check.get("verified"))
            result["receipt_signature_errors"] = receipt_check.get("errors", [])
            result["verified"] = bool(result["verified"] and receipt_check.get("verified"))
        if args.out is not None:
            _write_json(args.out, result)
        else:
            print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["verified"] else 1
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
        print(f"ghostcap-verify-inclusion: {exc}", file=sys.stderr)
        return 2


def verify_consistency_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ghostcap-verify-consistency", description="Verify append-only consistency between two signed GHOSTCAP checkpoints.")
    parser.add_argument("--proof", required=True, type=Path)
    parser.add_argument("--old-checkpoint", required=True, type=Path)
    parser.add_argument("--new-checkpoint", required=True, type=Path)
    parser.add_argument("--expected-log-id", required=True)
    parser.add_argument("--trusted-log-public-key", action="append", default=[])
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        keys = _read_key_specs(args.trusted_log_public_key, "--trusted-log-public-key")
        if not keys:
            raise ValueError("at least one independently trusted log public key is required")
        protected = [args.proof, args.old_checkpoint, args.new_checkpoint] + [Path(spec.split("=", 1)[1]) for spec in args.trusted_log_public_key if "=" in spec]
        if args.out is not None:
            _refuse_output_overwrite(args.out, protected)
        old_checkpoint = _read_json(args.old_checkpoint)
        new_checkpoint = _read_json(args.new_checkpoint)
        for label, checkpoint in (("old", old_checkpoint), ("new", new_checkpoint)):
            verified = verify_signed_checkpoint(
                checkpoint, trusted_log_public_keys=keys, expected_log_id=args.expected_log_id,
            )
            if not verified.get("verified"):
                raise ValueError(f"{label} checkpoint failed authentication: " + "; ".join(verified.get("errors", [])))
        proof = _read_json(args.proof)
        if type(proof) is not dict:
            raise ValueError("consistency proof must be a JSON object")
        if (
            proof.get("old_tree_size") != old_checkpoint["tree_size"]
            or proof.get("old_root_hash") != old_checkpoint["root_hash"]
            or proof.get("new_tree_size") != new_checkpoint["tree_size"]
            or proof.get("new_root_hash") != new_checkpoint["root_hash"]
        ):
            raise ValueError("consistency proof does not match the supplied signed checkpoints")
        result = verify_consistency_proof(proof, expected_log_id=args.expected_log_id)
        if args.out is not None:
            _write_json(args.out, result)
        else:
            print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["verified"] else 1
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
        print(f"ghostcap-verify-consistency: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(log_main())
