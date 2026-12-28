"""Separate-process observer for PostgreSQL WAL logical decoding.

This reference reads committed changes from a temporary logical replication slot
using the built-in test_decoding output plugin. The slot is created and consumed
by the observer role; the application has no REPLICATION or DDL permissions.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import stat
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.source_effect_attestation_v10 import (
    canonical_sha256,
    sign_source_effect_receipt,
    source_dispatch_sha256,
)
from .postgres_source import (
    SCHEMA_VERSION,
    PostgresSourceError,
    _identifier,
    _validate_dispatch,
)

OBSERVER_ID = "ghostcap.postgres-wal-observer"
OBSERVER_VERSION = "1.2.0"
SOURCE_BOUNDARY = "postgresql_logical_decoding_wal"
OUTPUT_PLUGIN = "test_decoding"

_TABLE_RE = re.compile(
    r"^table (?P<schema>[a-z_][a-z0-9_]*)\."
    r"(?P<table>[a-z_][a-z0-9_]*): "
    r"(?P<operation>[A-Z]+): (?P<rest>.*)$"
)
_COLUMN_RE = re.compile(
    r"(?P<name>[a-z_][a-z0-9_]*)\[[^\]]+\]:"
    r"'(?P<value>[A-Za-z0-9+/=]*)'"
)


class SourceObserverError(RuntimeError):
    """Raised when PostgreSQL WAL cannot support a complete source receipt."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(
        timespec="microseconds"
    ).replace("+00:00", "Z")


def _load_signing_key(key_file: str | Path) -> Ed25519PrivateKey:
    path = Path(key_file).expanduser()
    try:
        metadata = path.stat()
    except OSError as exc:
        raise SourceObserverError(
            f"unable to inspect source observer signing key: {type(exc).__name__}"
        ) from exc
    if os.name != "nt" and stat.S_IMODE(metadata.st_mode) & 0o077:
        raise SourceObserverError(
            "source observer private key must be owner-only (0600)"
        )
    try:
        key = serialization.load_pem_private_key(
            path.read_bytes(), password=None
        )
    except (OSError, ValueError, TypeError) as exc:
        raise SourceObserverError(
            f"unable to load source observer signing key: {type(exc).__name__}"
        ) from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise SourceObserverError("source observer signing key must be Ed25519")
    return key


def _decode_b64_text(value: str, label: str) -> str:
    try:
        return base64.b64decode(value, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise SourceObserverError(f"WAL {label} is not valid base64 UTF-8") from exc


def _parse_tuple(text: str) -> dict[str, str]:
    values = {match.group("name"): match.group("value")
              for match in _COLUMN_RE.finditer(text)}
    if set(values) != {"id_b64", "row_b64"}:
        raise SourceObserverError(
            "WAL row image does not contain the exact source-table columns"
        )
    return values


def _decode_order_tuple(text: str) -> tuple[str, dict[str, Any]]:
    encoded = _parse_tuple(text)
    order_id = _decode_b64_text(encoded["id_b64"], "order id")
    try:
        row = json.loads(
            base64.b64decode(encoded["row_b64"], validate=True).decode("utf-8")
        )
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise SourceObserverError("WAL order row payload is invalid") from exc
    if (
        not isinstance(row, dict)
        or row.get("id") != order_id
        or not order_id
        or "." in order_id
        or order_id in {".", ".."}
    ):
        raise SourceObserverError("WAL order row identity is invalid or out of scope")
    return order_id, row


def _decode_context_tuple(text: str) -> tuple[str, dict[str, Any]]:
    values = {match.group("name"): match.group("value")
              for match in _COLUMN_RE.finditer(text)}
    if set(values) != {"call_id_b64", "context_b64"}:
        raise SourceObserverError(
            "WAL call context does not contain the exact correlation columns"
        )
    call_id = _decode_b64_text(values["call_id_b64"], "call id")
    try:
        context = json.loads(
            base64.b64decode(values["context_b64"], validate=True).decode("utf-8")
        )
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise SourceObserverError("WAL call context payload is invalid") from exc
    if not isinstance(context, dict) or not call_id:
        raise SourceObserverError("WAL call context identity is invalid")
    return call_id, context


def _scope_manifest(schema: str, database_name: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "source_system": "postgresql-logical-decoding-reference",
        "database": database_name,
        "schema": schema,
        "business_tables": {
            "orders": {
                "primary_key": "id_b64",
                "row_image": "row_b64",
                "operations": ["INSERT", "UPDATE", "DELETE"],
                "replica_identity": "FULL",
                "observation": "committed PostgreSQL WAL via logical decoding",
            }
        },
        "correlation_table": "ghostcap_call_context",
        "correlation": "one call context INSERT in the same xid as business DML",
        "output_plugin": OUTPUT_PLUGIN,
        "coverage_rule": (
            "the temporary slot observes database-wide DML; unknown relations, "
            "operations, missing context or multiple xids fail closed"
        ),
        "ddl_visibility": (
            "logical row decoding does not emit DDL; application role has no "
            "schema ownership or CREATE privilege"
        ),
        "coverage_limit": (
            "one PostgreSQL database and the pinned orders table; external "
            "services, files, queues and non-transactional effects are not covered"
        ),
    }


class PostgresSourceObservation:
    """One temporary, observer-owned WAL slot around exactly one app transaction.

    Create this object in the observer process *before* the application call.
    The source application uses its own restricted DSN and commits independently.
    """

    def __init__(self, observer_dsn: str, schema: str):
        self.observer_dsn = observer_dsn
        self.schema = _identifier(schema, "schema")
        self.connection = None
        self.slot_name = "gcap_" + uuid.uuid4().hex[:24]
        self.source_cursor_before: str | None = None
        self.observation_started_utc: str | None = None
        self.source_system_id: str | None = None
        self.database_name: str | None = None

    def __enter__(self) -> "PostgresSourceObservation":
        try:
            import psycopg
            self.connection = psycopg.connect(
                self.observer_dsn, autocommit=True
            )
            role = self.connection.execute(
                "SELECT rolsuper, rolreplication FROM pg_roles "
                "WHERE rolname = current_user"
            ).fetchone()
            if role is None or role[0] or not role[1]:
                raise SourceObserverError(
                    "observer connection must use a non-superuser REPLICATION role"
                )
            self.database_name = self.connection.execute(
                "SELECT current_database()"
            ).fetchone()[0]
            privileges = self.connection.execute(
                "SELECT has_table_privilege(current_user, %s, 'SELECT'), "
                "has_table_privilege(current_user, %s, 'INSERT'), "
                "has_table_privilege(current_user, %s, 'UPDATE'), "
                "has_table_privilege(current_user, %s, 'DELETE')",
                (
                    f"{self.schema}.orders",
                    f"{self.schema}.orders",
                    f"{self.schema}.orders",
                    f"{self.schema}.orders",
                ),
            ).fetchone()
            if any(privileges):
                raise SourceObserverError(
                    "observer role must not have direct business-table privileges"
                )
            meta = dict(self.connection.execute(
                f'SELECT key, value FROM "{self.schema}".ghostcap_source_meta'
            ).fetchall())
            if meta.get("schema_version") != SCHEMA_VERSION:
                raise SourceObserverError(
                    "PostgreSQL source schema version is unsupported or missing"
                )
            self.source_system_id = meta.get("source_system_id")
            if not isinstance(self.source_system_id, str) or not self.source_system_id:
                raise SourceObserverError("PostgreSQL source identity is missing")
            wal_level = self.connection.execute("SHOW wal_level").fetchone()[0]
            if wal_level != "logical":
                raise SourceObserverError("PostgreSQL wal_level is not logical")
            slot = self.connection.execute(
                "SELECT slot_name, lsn::text "
                "FROM pg_create_logical_replication_slot(%s, 'test_decoding', true, false)",
                (self.slot_name,),
            ).fetchone()
            if slot is None or slot[0] != self.slot_name:
                raise SourceObserverError("unable to create temporary logical slot")
            self.source_cursor_before = str(slot[1])
            self.observation_started_utc = utc_now()
            return self
        except SourceObserverError:
            self.close()
            raise
        except Exception as exc:
            self.close()
            raise SourceObserverError(
                f"unable to initialize PostgreSQL WAL observer: {type(exc).__name__}: {exc}"
            ) from exc

    def issue_receipt(
        self,
        signing_key: Ed25519PrivateKey,
        dispatch: dict[str, Any],
        tool_result: dict[str, Any],
    ) -> dict[str, Any]:
        if self.connection is None:
            raise SourceObserverError("PostgreSQL WAL observation is not open")
        try:
            _validate_dispatch(dispatch)
        except (TypeError, ValueError) as exc:
            raise SourceObserverError(str(exc)) from exc
        if not isinstance(tool_result, dict):
            raise SourceObserverError("tool_result must be a JSON object")
        assert self.source_cursor_before is not None
        assert self.observation_started_utc is not None
        assert self.database_name is not None
        assert self.source_system_id is not None

        try:
            watermark = str(self.connection.execute(
                "SELECT pg_current_wal_lsn()::text"
            ).fetchone()[0])
            rows = self.connection.execute(
                "SELECT lsn::text, xid::text, data "
                "FROM pg_logical_slot_get_changes("
                "%s, %s::pg_lsn, NULL, 'include-xids', '1', "
                "'skip-empty-xacts', '1')",
                (self.slot_name, watermark),
            ).fetchall()
        except Exception as exc:
            raise SourceObserverError(
                f"PostgreSQL logical decoding failed: {type(exc).__name__}: {exc}"
            ) from exc

        if not rows:
            raise SourceObserverError(
                "no committed source transaction was present in the WAL observation window"
            )
        xids = {str(row[1]) for row in rows if row[1] is not None}
        if len(xids) != 1:
            raise SourceObserverError(
                "WAL observation window contains zero or multiple transaction IDs"
            )
        xid = next(iter(xids))
        begin_seen = False
        commit_seen = False
        commit_lsn: str | None = None
        context_records: list[tuple[str, str, dict[str, Any]]] = []
        order_records: list[tuple[str, str, str, dict[str, Any] | None, dict[str, Any] | None]] = []

        for lsn, record_xid, data in rows:
            if str(record_xid) != xid:
                raise SourceObserverError("WAL transaction identity changed inside the observation")
            if data.startswith("BEGIN "):
                if begin_seen:
                    raise SourceObserverError("WAL transaction contains duplicate BEGIN markers")
                begin_seen = True
                continue
            if data.startswith("COMMIT "):
                if commit_seen:
                    raise SourceObserverError("WAL transaction contains duplicate COMMIT markers")
                commit_seen = True
                commit_lsn = str(lsn)
                continue

            match = _TABLE_RE.match(data)
            if match is None:
                raise SourceObserverError(
                    f"unsupported WAL record inside source transaction: {data[:80]!r}"
                )
            if match.group("schema") != self.schema:
                raise SourceObserverError("WAL record escaped the pinned source schema")
            table = match.group("table")
            operation = match.group("operation")
            rest = match.group("rest")

            if table == "ghostcap_call_context":
                if operation != "INSERT":
                    raise SourceObserverError("call context must be INSERT-only")
                call_id, context = _decode_context_tuple(rest)
                context_records.append((call_id, str(lsn), context))
                continue

            if table != "orders" or operation not in {"INSERT", "UPDATE", "DELETE"}:
                raise SourceObserverError(
                    f"WAL operation is outside the pinned scope: {table}.{operation}"
                )

            before: dict[str, Any] | None = None
            after: dict[str, Any] | None = None
            if operation == "UPDATE":
                images = re.search(
                    r"(?:old-key|old-tuple):\s*(.*?)\s+new-tuple:\s*(.*)$",
                    rest,
                )
                if images is None:
                    raise SourceObserverError(
                        "UPDATE WAL record lacks both full old and new row images"
                    )
                old_id, before = _decode_order_tuple(images.group(1))
                new_id, after = _decode_order_tuple(images.group(2))
                if old_id != new_id:
                    raise SourceObserverError("UPDATE changed the immutable source resource ID")
                resource_id = new_id
            elif operation == "INSERT":
                resource_id, after = _decode_order_tuple(rest)
            else:
                old_text = rest.split("old-key:", 1)[1] if rest.startswith("old-key:") else rest
                resource_id, before = _decode_order_tuple(old_text)
            order_records.append((
                str(lsn), operation, resource_id, before, after
            ))

        if not begin_seen or not commit_seen or commit_lsn is None:
            raise SourceObserverError("WAL transaction is missing BEGIN or COMMIT")
        if len(context_records) != 1:
            raise SourceObserverError(
                "WAL transaction must contain exactly one committed call-context INSERT"
            )
        call_id, context_lsn, context = context_records[0]
        if call_id != dispatch["call_id"]:
            raise SourceObserverError("WAL call context belongs to a different call")
        observed_dispatch = context.get("dispatch")
        if observed_dispatch != dispatch:
            raise SourceObserverError(
                "WAL call context dispatch differs from the verifier-provided dispatch"
            )
        if context.get("dispatch_sha256") != source_dispatch_sha256(dispatch):
            raise SourceObserverError("WAL call context dispatch digest does not verify")
        observed_result = context.get("tool_result")
        if observed_result != tool_result:
            raise SourceObserverError(
                "provided tool result differs from the committed WAL call context"
            )
        if context.get("tool_result_sha256") != canonical_sha256(observed_result):
            raise SourceObserverError("WAL call context tool-result digest does not verify")

        effects: list[dict[str, Any]] = []
        for index, (lsn, operation, resource_id, before, after) in enumerate(order_records):
            event = {
                "event_id": f"pgwal:{xid}:{lsn}:{index}",
                "operation": operation.lower(),
                "path": f"orders.{resource_id}",
                "source_sequence": lsn,
                "source_transaction_id": f"postgres-xid:{xid}@{commit_lsn}",
                "before_sha256": canonical_sha256(before) if before is not None else None,
                "after_sha256": canonical_sha256(after) if after is not None else None,
                "source_record_sha256": canonical_sha256({
                    "xid": xid,
                    "lsn": lsn,
                    "operation": operation,
                    "resource_id": resource_id,
                    "before": before,
                    "after": after,
                }),
            }
            effects.append(event)

        manifest = _scope_manifest(self.schema, self.database_name)
        ended = utc_now()
        payload = {
            "schema_version": "1.0.0",
            "receipt_id": "postgres-wal-receipt-" + uuid.uuid4().hex,
            "run_id": dispatch["run_id"],
            "run_nonce": dispatch["run_nonce"],
            "call_id": dispatch["call_id"],
            "tool_name": dispatch["tool"],
            "dispatch_sha256": source_dispatch_sha256(dispatch),
            "arguments_sha256": canonical_sha256(dispatch["arguments"]),
            "tool_result_sha256": canonical_sha256(tool_result),
            "observer_id": OBSERVER_ID,
            "observer_version": OBSERVER_VERSION,
            "source_system_id": self.source_system_id,
            "source_boundary": SOURCE_BOUNDARY,
            "scope_manifest_sha256": canonical_sha256(manifest),
            "coverage_status": "complete",
            "source_cursor_before": f"pg-lsn:{self.source_cursor_before}",
            "source_cursor_after": f"pg-lsn:{commit_lsn}",
            "source_transaction_id": f"postgres-xid:{xid}@{commit_lsn}",
            "source_watermark": f"pg-lsn:{watermark}",
            "observation_closed": True,
            "observation_started_utc": self.observation_started_utc,
            "observation_ended_utc": ended,
            "effects": effects,
        }
        try:
            return sign_source_effect_receipt(payload, signing_key)
        except (TypeError, ValueError) as exc:
            raise SourceObserverError(
                f"unable to sign PostgreSQL source receipt: {exc}"
            ) from exc

    def close(self) -> None:
        connection = self.connection
        self.connection = None
        if connection is not None:
            try:
                connection.close()  # Temporary slot is dropped with its session.
            except Exception:
                pass

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.close()
        return False


def run_streaming_observer(
    observer_dsn: str,
    schema: str,
    signing_key_file: str,
    input_stream,
    output_stream,
) -> None:
    """Two-line protocol: dispatch -> ready -> tool result -> signed receipt."""
    first_line = input_stream.readline()
    if not first_line:
        raise SourceObserverError("stream input is missing the dispatch line")
    try:
        dispatch = json.loads(first_line)
    except (json.JSONDecodeError, TypeError) as exc:
        raise SourceObserverError("first stream line must be dispatch JSON") from exc
    if not isinstance(dispatch, dict):
        raise SourceObserverError("dispatch stream line must be a JSON object")

    signing_key = _load_signing_key(signing_key_file)
    with PostgresSourceObservation(observer_dsn, schema) as observation:
        output_stream.write(json.dumps({
            "ready": True,
            "source_cursor_before": observation.source_cursor_before,
        }) + "\n")
        output_stream.flush()

        result_line = input_stream.readline()
        if not result_line:
            raise SourceObserverError("stream ended before the tool-result line")
        try:
            tool_result = json.loads(result_line)
        except (json.JSONDecodeError, TypeError) as exc:
            raise SourceObserverError("second stream line must be tool-result JSON") from exc
        receipt = observation.issue_receipt(signing_key, dispatch, tool_result)
        output_stream.write(json.dumps(receipt, sort_keys=True) + "\n")
        output_stream.flush()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Separate-process PostgreSQL WAL observer (test_decoding reference)."
    )
    parser.add_argument("--schema", required=True)
    parser.add_argument("--signing-key-file", required=True)
    parser.add_argument(
        "--dsn-env-var",
        default="GHOSTCAP_SOURCE_OBSERVER_DSN",
        help="environment variable containing the observer-only PostgreSQL DSN",
    )
    parser.add_argument(
        "--stream-input",
        action="store_true",
        help="read dispatch, create slot and emit ready, then read the tool result",
    )
    args = parser.parse_args()
    observer_dsn = os.environ.get(args.dsn_env_var)
    if not observer_dsn:
        raise SystemExit(f"missing observer DSN environment variable: {args.dsn_env_var}")
    if not args.stream_input:
        raise SystemExit("--stream-input is required so the slot opens before the source call")
    try:
        run_streaming_observer(
            observer_dsn, args.schema, args.signing_key_file, sys.stdin, sys.stdout
        )
    except SourceObserverError as exc:
        print(f"source observer rejected receipt: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
