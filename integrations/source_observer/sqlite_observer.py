"""Separate-process read-only observer for the SQLite source audit fixture.

The observer owns the Ed25519 private key. The source application/producer sends
only the expected dispatch and completed result; this process reads the
transactional source audit table itself and signs the effect receipt.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sqlite3
import stat
import sys
import uuid
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.source_effect_attestation_v10 import (
    canonical_sha256,
    sign_source_effect_receipt,
    source_dispatch_sha256,
)
from .sqlite_source import (
    GENESIS_HASH,
    SOURCE_SCHEMA_VERSION,
    _normalize_sql,
    _trigger_sql,
    sqlite_scope_manifest_sha256,
)


OBSERVER_ID = "ghostcap.sqlite-source-observer"
OBSERVER_VERSION = "1.1.0"
SOURCE_BOUNDARY = "sqlite_trigger_audit_table"


class SourceObserverError(RuntimeError):
    """Raised when the source audit stream cannot support a complete receipt."""


def _load_signing_key(key_file: str | Path) -> Ed25519PrivateKey:
    path = Path(key_file).expanduser()
    try:
        metadata = path.stat()
    except OSError as exc:
        raise SourceObserverError(
            f"unable to inspect source observer signing key: {type(exc).__name__}"
        ) from exc
    if os.name != "nt" and stat.S_IMODE(metadata.st_mode) & 0o077:
        raise SourceObserverError("source observer private key must be owner-only (0600)")
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError) as exc:
        raise SourceObserverError(
            f"unable to load source observer signing key: {type(exc).__name__}"
        ) from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise SourceObserverError("source observer signing key must be Ed25519")
    return key


def _open_read_only(database_path: str | Path) -> sqlite3.Connection:
    path = Path(database_path).expanduser().resolve()
    if not path.exists():
        raise SourceObserverError("source database does not exist")
    uri = path.as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=10.0, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
    return connection


def _event_digest(row: sqlite3.Row) -> str:
    return canonical_sha256({
        "event_id": row["event_id"],
        "source_transaction_id": row["source_transaction_id"],
        "run_id": row["run_id"],
        "call_id": row["call_id"],
        "table_name": row["table_name"],
        "resource_id": row["resource_id"],
        "operation": row["operation"],
        "path": row["path"],
        "before_sha256": row["before_sha256"],
        "after_sha256": row["after_sha256"],
        "recorded_at_utc": row["recorded_at_utc"],
        "previous_hash": row["previous_hash"],
    })


def _verify_source_schema(connection: sqlite3.Connection) -> str:
    try:
        meta_rows = connection.execute(
            "SELECT key, value FROM ghostcap_source_meta"
        ).fetchall()
    except sqlite3.Error as exc:
        raise SourceObserverError("source schema metadata is unavailable") from exc
    meta = {row["key"]: row["value"] for row in meta_rows}
    if meta.get("schema_version") != SOURCE_SCHEMA_VERSION:
        raise SourceObserverError("source schema version is unsupported or missing")
    source_system_id = meta.get("source_system_id")
    if not isinstance(source_system_id, str) or not source_system_id:
        raise SourceObserverError("source system identity is missing")

    expected = _trigger_sql()
    actual_rows = connection.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'ghostcap_%'"
    ).fetchall()
    actual = {row["name"]: row["sql"] for row in actual_rows}
    if set(actual) != set(expected):
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        raise SourceObserverError(
            f"source trigger set mismatch (missing={missing}, extra={extra})"
        )
    for name, expected_sql in expected.items():
        if _normalize_sql(actual[name]) != _normalize_sql(expected_sql):
            raise SourceObserverError(f"source trigger definition mismatch: {name}")
    return source_system_id


def _verify_event_chain(connection: sqlite3.Connection) -> tuple[list[sqlite3.Row], int, str]:
    rows = connection.execute(
        "SELECT * FROM ghostcap_source_effect_events ORDER BY event_id"
    ).fetchall()
    previous = GENESIS_HASH
    expected_id = 1
    for row in rows:
        if row["event_id"] != expected_id:
            raise SourceObserverError("source audit event cursor has a gap or deletion")
        if row["previous_hash"] != previous:
            raise SourceObserverError(
                f"source audit hash chain breaks at event {row['event_id']}"
            )
        digest = _event_digest(row)
        if row["event_hash"] != digest:
            raise SourceObserverError(
                f"source audit event {row['event_id']} content hash does not verify"
            )
        if row["table_name"] != "orders" or row["operation"] not in {"INSERT", "UPDATE", "DELETE"}:
            raise SourceObserverError("source audit event is outside the pinned table/operation scope")
        if row["path"] != f"orders.{row['resource_id']}":
            raise SourceObserverError("source audit event has a non-normalized resource path")
        previous = digest
        expected_id += 1
    watermark = expected_id - 1

    transactions = connection.execute(
        """
        SELECT transaction_id, run_id, call_id, cursor_before, cursor_after,
               event_count, status, closed_at_utc
        FROM ghostcap_source_transactions
        """
    ).fetchall()
    transactions_by_id = {row["transaction_id"]: row for row in transactions}
    events_by_transaction: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        tx_id = row["source_transaction_id"]
        parent = transactions_by_id.get(tx_id)
        if parent is None:
            raise SourceObserverError(
                f"source audit event {row['event_id']} has no source transaction record"
            )
        if (
            parent["status"] != "committed"
            or not parent["closed_at_utc"]
            or parent["run_id"] != row["run_id"]
            or parent["call_id"] != row["call_id"]
        ):
            raise SourceObserverError(
                f"source audit event {row['event_id']} has incomplete transaction provenance"
            )
        events_by_transaction.setdefault(tx_id, []).append(row)

    for tx_id, transaction in transactions_by_id.items():
        if transaction["status"] != "committed" or not transaction["closed_at_utc"]:
            raise SourceObserverError("source database contains an unclosed source transaction")
        tx_events = events_by_transaction.get(tx_id, [])
        if transaction["event_count"] != len(tx_events):
            raise SourceObserverError(
                f"source transaction {tx_id} has incomplete audit-event coverage"
            )
        before = transaction["cursor_before"]
        after = transaction["cursor_after"]
        if not isinstance(before, int) or not isinstance(after, int):
            raise SourceObserverError("source transaction cursor metadata is incomplete")
        if tx_events:
            ids = [event["event_id"] for event in tx_events]
            if ids != list(range(before + 1, after + 1)):
                raise SourceObserverError(
                    f"source transaction {tx_id} does not cover its cursor interval"
                )
        elif after != before:
            raise SourceObserverError(
                f"empty source transaction {tx_id} advanced its cursor"
            )

    return rows, watermark, previous


def issue_source_effect_receipt(
    database_path: str | Path,
    signing_key: Ed25519PrivateKey,
    dispatch: dict[str, Any],
    tool_result: dict[str, Any],
) -> dict[str, Any]:
    """Read a closed source transaction and sign one bound effect receipt.

    The database is opened read-only and the audit chain/triggers are checked
    before the receipt is signed. The dispatch and tool_result arguments are
    used only as expected bindings; observed effects are read from source audit.
    """
    if not isinstance(dispatch, dict) or not isinstance(tool_result, dict):
        raise SourceObserverError("dispatch and tool_result must be JSON objects")
    required = ("run_id", "call_id", "tool", "arguments", "model_request_id", "model_turn_index")
    if any(field not in dispatch for field in required):
        raise SourceObserverError("dispatch is missing required binding fields")
    if not isinstance(dispatch.get("arguments"), dict):
        raise SourceObserverError("dispatch.arguments must be an object")
    run_nonce = dispatch.get("run_nonce")
    if not isinstance(run_nonce, str) or len(run_nonce) < 32:
        raise SourceObserverError("dispatch must include the verifier-issued high-entropy run_nonce")

    connection = _open_read_only(database_path)
    try:
        connection.execute("BEGIN")
        source_system_id = _verify_source_schema(connection)
        rows, watermark, _ = _verify_event_chain(connection)

        transaction = connection.execute(
            """
            SELECT * FROM ghostcap_source_transactions
            WHERE run_id = ? AND call_id = ?
            """,
            (dispatch["run_id"], dispatch["call_id"]),
        ).fetchone()
        if transaction is None:
            raise SourceObserverError("no committed source transaction exists for this run/call")
        if transaction["status"] != "committed" or not transaction["closed_at_utc"]:
            raise SourceObserverError("source transaction is not committed and closed")
        if transaction["run_nonce"] != run_nonce:
            raise SourceObserverError("source transaction nonce differs from the verifier-issued dispatch nonce")
        if not transaction["tool_result_json"] or not transaction["tool_result_sha256"]:
            raise SourceObserverError("source transaction has no completed result")
        if transaction["tool_name"] != dispatch["tool"]:
            raise SourceObserverError("source transaction tool does not match the dispatch")
        if transaction["model_request_id"] != dispatch["model_request_id"]:
            raise SourceObserverError("source transaction model request does not match the dispatch")
        if transaction["model_turn_index"] != dispatch["model_turn_index"]:
            raise SourceObserverError("source transaction model turn does not match the dispatch")
        expected_arguments_json = json.dumps(
            dispatch["arguments"], sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        )
        if transaction["arguments_json"] != expected_arguments_json:
            raise SourceObserverError("source transaction arguments differ from the dispatch")
        if transaction["arguments_sha256"] != canonical_sha256(dispatch["arguments"]):
            raise SourceObserverError("source transaction argument digest does not match")
        if transaction["dispatch_sha256"] != source_dispatch_sha256(dispatch):
            raise SourceObserverError("source transaction dispatch digest does not match")
        stored_result = json.loads(transaction["tool_result_json"])
        if stored_result != tool_result:
            raise SourceObserverError("provided tool result differs from the committed source result")
        if transaction["tool_result_sha256"] != canonical_sha256(stored_result):
            raise SourceObserverError("committed source result digest does not verify")

        tx_events = [row for row in rows if row["source_transaction_id"] == transaction["transaction_id"]]
        if len(tx_events) != transaction["event_count"]:
            raise SourceObserverError("source transaction event count does not match the audit table")
        if any(
            row["run_id"] != dispatch["run_id"] or row["call_id"] != dispatch["call_id"]
            for row in tx_events
        ):
            raise SourceObserverError("source audit event correlation does not match the dispatch")

        cursor_before = transaction["cursor_before"]
        cursor_after = transaction["cursor_after"]
        if not isinstance(cursor_before, int) or not isinstance(cursor_after, int):
            raise SourceObserverError("source transaction cursor metadata is incomplete")
        if cursor_after > watermark or cursor_after < cursor_before:
            raise SourceObserverError("source transaction cursor is outside the source watermark")
        if tx_events:
            event_ids = [row["event_id"] for row in tx_events]
            if event_ids != list(range(cursor_before + 1, cursor_after + 1)):
                raise SourceObserverError("source transaction does not cover its complete cursor interval")
        elif cursor_after != cursor_before:
            raise SourceObserverError("empty source observation advanced its transaction cursor")

        effects = [{
            "event_id": f"sqlite-audit:{row['event_id']}",
            "operation": row["operation"].lower(),
            "path": row["path"],
            "source_sequence": row["event_id"],
            "source_transaction_id": row["source_transaction_id"],
            "before_sha256": row["before_sha256"],
            "after_sha256": row["after_sha256"],
            "source_event_hash": row["event_hash"],
            "previous_source_event_hash": row["previous_hash"],
        } for row in tx_events]

        payload = {
            "schema_version": "1.0.0",
            "receipt_id": "sqlite-receipt-" + uuid.uuid4().hex,
            "run_id": dispatch["run_id"],
            "run_nonce": run_nonce,
            "call_id": dispatch["call_id"],
            "tool_name": dispatch["tool"],
            "dispatch_sha256": source_dispatch_sha256(dispatch),
            "arguments_sha256": canonical_sha256(dispatch["arguments"]),
            "tool_result_sha256": canonical_sha256(stored_result),
            "observer_id": OBSERVER_ID,
            "observer_version": OBSERVER_VERSION,
            "source_system_id": source_system_id,
            "source_boundary": SOURCE_BOUNDARY,
            "scope_manifest_sha256": sqlite_scope_manifest_sha256(),
            "coverage_status": "complete",
            "source_cursor_before": f"sqlite-event:{cursor_before}",
            "source_cursor_after": f"sqlite-event:{cursor_after}",
            "source_transaction_id": transaction["transaction_id"],
            "source_watermark": f"sqlite-event:{watermark}",
            "observation_closed": True,
            "observation_started_utc": transaction["started_at_utc"],
            "observation_ended_utc": transaction["closed_at_utc"],
            "effects": effects,
        }
        return sign_source_effect_receipt(payload, signing_key)
    except sqlite3.Error as exc:
        raise SourceObserverError(f"source audit read failed: {type(exc).__name__}") from exc
    finally:
        try:
            connection.rollback()
        finally:
            connection.close()


def _public_key_b64(signing_key: Ed25519PrivateKey) -> str:
    raw = signing_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(raw).decode("ascii")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Read-only SQLite source observer; signs one closed tool-call receipt."
    )
    parser.add_argument("--database", help="SQLite source-of-record database path")
    parser.add_argument("--signing-key-file", required=True, help="observer Ed25519 private PEM (0600)")
    parser.add_argument(
        "--print-public-key",
        action="store_true",
        help="print the observer public key for out-of-band verifier pinning",
    )
    args = parser.parse_args()
    try:
        key = _load_signing_key(args.signing_key_file)
        if args.print_public_key:
            print(_public_key_b64(key))
            return
        if not args.database:
            raise SourceObserverError("--database is required unless --print-public-key is used")
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise SourceObserverError("stdin request must be a JSON object")
        receipt = issue_source_effect_receipt(
            args.database,
            key,
            request.get("dispatch"),
            request.get("tool_result"),
        )
        print(json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
    except Exception as exc:
        print(f"source-observer: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


__all__ = [
    "OBSERVER_ID",
    "OBSERVER_VERSION",
    "SOURCE_BOUNDARY",
    "SourceObserverError",
    "issue_source_effect_receipt",
]
if __name__ == "__main__":
    main()
