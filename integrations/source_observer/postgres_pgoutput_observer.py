"""Separate-process observer for PostgreSQL's built-in pgoutput WAL protocol."""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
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
    postgres_scope_manifest_sha256,
)
from .vendor.pgoutput_core import (
    Begin, Commit, Decoder, Delete, Insert, LogicalMessage, Origin,
    Relation, Truncate, TupleKind, TupleData, Type, Update,
)

OBSERVER_ID = "ghostcap.postgres-pgoutput-observer"
OBSERVER_VERSION = "1.4.0"
SOURCE_BOUNDARY = "postgresql_pgoutput_logical_wal"


class SourceObserverError(RuntimeError):
    """Raised when PostgreSQL WAL cannot support a complete source receipt."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(
        timespec="microseconds"
    ).replace("+00:00", "Z")


def format_lsn(value: int) -> str:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1 << 64:
        raise SourceObserverError("PostgreSQL WAL LSN is invalid")
    return f"{value >> 32:X}/{value & 0xFFFFFFFF:08X}"


def parse_lsn(value: str) -> int:
    if not isinstance(value, str) or "/" not in value:
        raise SourceObserverError("PostgreSQL WAL LSN text is invalid")
    high, low = value.split("/", 1)
    try:
        if not high or not low or len(high) > 8 or len(low) > 8:
            raise ValueError("bad LSN width")
        parsed = (int(high, 16) << 32) | int(low, 16)
    except ValueError as exc:
        raise SourceObserverError("PostgreSQL WAL LSN text is invalid") from exc
    if not 0 <= parsed < 1 << 64:
        raise SourceObserverError("PostgreSQL WAL LSN is outside uint64 range")
    return parsed


def _load_signing_key(key_file: str | Path) -> Ed25519PrivateKey:
    path = Path(key_file).expanduser()
    try:
        metadata = path.stat()
    except OSError as exc:
        raise SourceObserverError(
            f"unable to inspect observer key: {type(exc).__name__}"
        ) from exc
    if os.name != "nt" and stat.S_IMODE(metadata.st_mode) & 0o077:
        raise SourceObserverError("source observer private key must be owner-only (0600)")
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError) as exc:
        raise SourceObserverError(
            f"unable to load observer key: {type(exc).__name__}"
        ) from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise SourceObserverError("source observer key must be Ed25519")
    return key


def _decode_b64_text(value: bytes, label: str) -> str:
    try:
        return base64.b64decode(value, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise SourceObserverError(f"pgoutput {label} is invalid base64 UTF-8") from exc


def _tuple_fields(
    row: TupleData | None, relation: Relation | None, expected: set[str], label: str
) -> dict[str, str]:
    if row is None or relation is None:
        raise SourceObserverError(f"pgoutput {label} row image is missing")
    values = row.as_dict(relation)
    if set(values) != expected:
        raise SourceObserverError(f"pgoutput {label} column set differs from the pinned schema")
    out: dict[str, str] = {}
    for name, value in values.items():
        if value.kind != TupleKind.TEXT or value.data is None:
            raise SourceObserverError(f"pgoutput {label}.{name} must be non-NULL text")
        try:
            out[name] = value.data.decode("ascii")
        except UnicodeDecodeError as exc:
            raise SourceObserverError(f"pgoutput {label}.{name} is not ASCII") from exc
    return out


def _decode_order(row: TupleData | None, relation: Relation | None, label: str):
    values = _tuple_fields(row, relation, {"id_b64", "row_b64"}, label)
    order_id = _decode_b64_text(values["id_b64"].encode("ascii"), "order id")
    try:
        record = json.loads(
            base64.b64decode(values["row_b64"], validate=True).decode("utf-8")
        )
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise SourceObserverError("pgoutput order JSON row is invalid") from exc
    if (
        not isinstance(record, dict) or record.get("id") != order_id
        or not order_id or "." in order_id or order_id in {".", ".."}
    ):
        raise SourceObserverError("pgoutput order resource identity is invalid")
    return order_id, record


def _decode_context(row: TupleData | None, relation: Relation | None):
    values = _tuple_fields(
        row, relation, {"call_id_b64", "context_b64"}, "call context"
    )
    call_id = _decode_b64_text(values["call_id_b64"].encode("ascii"), "call id")
    try:
        context = json.loads(
            base64.b64decode(values["context_b64"], validate=True).decode("utf-8")
        )
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise SourceObserverError("pgoutput call-context JSON is invalid") from exc
    if not call_id or not isinstance(context, dict):
        raise SourceObserverError("pgoutput call-context identity is invalid")
    return call_id, context


class PostgresPgoutputObservation:
    """A temporary pgoutput slot bounded around one committed source-call XID."""

    def __init__(
        self,
        observer_dsn: str,
        schema: str,
        publication_name: str,
        *,
        persistent_slot_name: str | None = None,
        create_persistent_slot: bool = False,
        persistent_initial_lsn: str | None = None,
        failover_slot: bool = False,
    ):
        self.observer_dsn = observer_dsn
        self.schema = _identifier(schema, "schema")
        self.publication_name = _identifier(publication_name, "publication_name")
        self.persistent_slot_name = (
            _identifier(persistent_slot_name, "persistent_slot_name")
            if persistent_slot_name is not None else None
        )
        self.persistent = self.persistent_slot_name is not None
        self.create_persistent_slot = bool(create_persistent_slot)
        self.persistent_initial_lsn = persistent_initial_lsn
        if not isinstance(failover_slot, bool):
            raise ValueError("failover_slot must be a boolean")
        self.failover_slot = failover_slot
        if not self.persistent and (
            create_persistent_slot or persistent_initial_lsn or failover_slot
        ):
            raise ValueError("persistent slot options require persistent_slot_name")
        self.connection = None
        self.slot_name = self.persistent_slot_name or ("gcap_" + uuid.uuid4().hex[:24])
        self.source_cursor_before: str | None = None
        self.observation_started_utc: str | None = None
        self.source_system_id: str | None = None
        self.database_name: str | None = None
        self.app_role: str | None = None
        self.expected_inventory: tuple = ()
        # Rows peeked and fully validated for the one receipt currently being
        # persisted. They are consumed only after the signed checkpoint is durable.
        self._pending_ack_rows: list[tuple[str, str, bytes]] | None = None

    def _verify_publication(self) -> tuple:
        assert self.connection is not None
        pub = self.connection.execute(
            "SELECT puballtables, pubinsert, pubupdate, pubdelete, pubtruncate "
            "FROM pg_publication WHERE pubname = %s",
            (self.publication_name,),
        ).fetchone()
        if pub is None or tuple(pub) != (True, True, True, True, True):
            raise SourceObserverError(
                "publication must be FOR ALL TABLES with INSERT/UPDATE/DELETE/TRUNCATE"
            )
        rows = self.connection.execute(
            "SELECT schemaname, tablename, attnames, rowfilter "
            "FROM pg_publication_tables WHERE pubname = %s "
            "ORDER BY schemaname, tablename",
            (self.publication_name,),
        ).fetchall()
        inventory = []
        for schema, table, columns, rowfilter in rows:
            if rowfilter is not None or columns is None:
                raise SourceObserverError(
                    "publication row filters or missing column inventory are not allowed"
                )
            inventory.append((str(schema), str(table), tuple(sorted(map(str, columns)))))
        expected = tuple(sorted((
            (self.schema, "orders", ("id_b64", "row_b64")),
            (self.schema, "ghostcap_call_context", ("call_id_b64", "context_b64")),
            (self.schema, "ghostcap_source_meta", ("key", "value")),
        )))
        actual = tuple(sorted(inventory))
        if actual != expected:
            raise SourceObserverError(
                f"publication inventory differs from pinned scope (expected={expected}, actual={actual})"
            )
        return actual

    def __enter__(self) -> "PostgresPgoutputObservation":
        try:
            import psycopg
            self.connection = psycopg.connect(self.observer_dsn, autocommit=True)
            role = self.connection.execute(
                "SELECT rolsuper, rolreplication, rolcreatedb, rolcreaterole "
                "FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            if role is None or tuple(role) != (False, True, False, False):
                raise SourceObserverError(
                    "observer must be a non-superuser REPLICATION role without role/database creation"
                )
            self.database_name = self.connection.execute(
                "SELECT current_database()"
            ).fetchone()[0]
            meta = dict(self.connection.execute(
                f'SELECT key, value FROM "{self.schema}".ghostcap_source_meta'
            ).fetchall())
            if meta.get("schema_version") != SCHEMA_VERSION:
                raise SourceObserverError("PostgreSQL source schema version is unsupported")
            self.source_system_id = meta.get("source_system_id")
            self.app_role = meta.get("app_role")
            if not isinstance(self.source_system_id, str) or not self.source_system_id:
                raise SourceObserverError("source system identity is missing")
            if meta.get("publication_name") != self.publication_name:
                raise SourceObserverError("publication differs from source-pinned metadata")
            if not isinstance(self.app_role, str) or not self.app_role:
                raise SourceObserverError("application role identity is missing")
            app_flags = self.connection.execute(
                "SELECT rolsuper, rolreplication, rolcreatedb, rolcreaterole, rolbypassrls "
                "FROM pg_roles WHERE rolname = %s",
                (self.app_role,),
            ).fetchone()
            if app_flags is None or tuple(app_flags) != (False, False, False, False, False):
                raise SourceObserverError("application role has a privileged role attribute")
            if self.connection.execute(
                "SELECT has_schema_privilege(%s, %s, 'CREATE')",
                (self.app_role, self.schema),
            ).fetchone()[0]:
                raise SourceObserverError("application role has CREATE on source schema")

            direct = self.connection.execute(
                "SELECT has_table_privilege(current_user, %s, 'SELECT') OR "
                "has_table_privilege(current_user, %s, 'INSERT') OR "
                "has_table_privilege(current_user, %s, 'UPDATE') OR "
                "has_table_privilege(current_user, %s, 'DELETE')",
                tuple([f"{self.schema}.orders"] * 4),
            ).fetchone()[0]
            if direct:
                raise SourceObserverError("observer has direct business-table privileges")
            context_write = self.connection.execute(
                "SELECT has_table_privilege(current_user, %s, 'UPDATE') OR "
                "has_table_privilege(current_user, %s, 'DELETE')",
                (f"{self.schema}.ghostcap_call_context",) * 2,
            ).fetchone()[0]
            if context_write:
                raise SourceObserverError("observer has context-table mutation privileges")

            replident = dict(self.connection.execute(
                "SELECT c.relname, c.relreplident FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relname IN "
                "('orders', 'ghostcap_call_context')",
                (self.schema,),
            ).fetchall())
            if replident != {"orders": "f", "ghostcap_call_context": "f"}:
                raise SourceObserverError("orders/context must use REPLICA IDENTITY FULL")

            self.expected_inventory = self._verify_publication()
            if self.connection.execute("SHOW wal_level").fetchone()[0] != "logical":
                raise SourceObserverError("PostgreSQL wal_level is not logical")
            if self.persistent:
                server_version_num = int(
                    self.connection.execute("SHOW server_version_num").fetchone()[0]
                )
                if self.failover_slot and server_version_num < 170000:
                    raise SourceObserverError(
                        "PostgreSQL logical failover slots require PostgreSQL 17 or newer"
                    )
                lock_acquired = self.connection.execute(
                    "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
                    (self.slot_name,),
                ).fetchone()[0]
                if not lock_acquired:
                    raise SourceObserverError(
                        "persistent pgoutput slot is already locked by another observer"
                    )
                slot_columns = {
                    str(row[0])
                    for row in self.connection.execute(
                        "SELECT attname FROM pg_catalog.pg_attribute "
                        "WHERE attrelid = 'pg_catalog.pg_replication_slots'::regclass "
                        "AND attnum > 0 AND NOT attisdropped"
                    ).fetchall()
                }
                if self.failover_slot and "failover" not in slot_columns:
                    raise SourceObserverError(
                        "server does not expose logical failover slot state"
                    )
                selected_slot_columns = (
                    "plugin, slot_type, database, temporary, active, "
                    "confirmed_flush_lsn::text, restart_lsn::text, wal_status"
                )
                if self.failover_slot:
                    selected_slot_columns += ", failover"
                slot_row = self.connection.execute(
                    f"SELECT {selected_slot_columns} "
                    "FROM pg_replication_slots WHERE slot_name = %s",
                    (self.slot_name,),
                ).fetchone()
                if slot_row is None:
                    if not self.create_persistent_slot:
                        raise SourceObserverError(
                            "persistent logical slot is missing; refusing to recreate it"
                        )
                    if self.failover_slot:
                        slot = self.connection.execute(
                            "SELECT slot_name, lsn::text FROM "
                            "pg_create_logical_replication_slot(%s, 'pgoutput', false, false, true)",
                            (self.slot_name,),
                        ).fetchone()
                    else:
                        slot = self.connection.execute(
                            "SELECT slot_name, lsn::text FROM "
                            "pg_create_logical_replication_slot(%s, 'pgoutput', false, false)",
                            (self.slot_name,),
                        ).fetchone()
                    if slot is None or slot[0] != self.slot_name:
                        raise SourceObserverError("unable to create persistent pgoutput slot")
                    self.source_cursor_before = str(slot[1])
                else:
                    if self.create_persistent_slot:
                        raise SourceObserverError(
                            "persistent slot exists without a checkpoint; orphan slot needs explicit review"
                        )
                    (
                        plugin, slot_type, slot_database, temporary, active,
                        confirmed_lsn, restart_lsn, wal_status,
                    ) = slot_row[:8]
                    failover_enabled = slot_row[8] if self.failover_slot else False
                    if (
                        plugin != "pgoutput"
                        or slot_type != "logical"
                        or slot_database != self.database_name
                        or temporary is not False
                        or active
                        or wal_status not in {"reserved", "extended"}
                        or (self.failover_slot and failover_enabled is not True)
                    ):
                        raise SourceObserverError(
                            "persistent slot identity, lifecycle, activity or WAL status is invalid"
                        )
                    cursor = confirmed_lsn or self.persistent_initial_lsn
                    if not cursor:
                        raise SourceObserverError(
                            "persistent slot has no confirmed cursor and checkpoint initial LSN is missing"
                        )
                    self.source_cursor_before = str(cursor)
            else:
                slot = self.connection.execute(
                    "SELECT slot_name, lsn::text FROM "
                    "pg_create_logical_replication_slot(%s, 'pgoutput', true, false)",
                    (self.slot_name,),
                ).fetchone()
                if slot is None or slot[0] != self.slot_name:
                    raise SourceObserverError("unable to create temporary pgoutput slot")
                self.source_cursor_before = str(slot[1])
            self.observation_started_utc = utc_now()
            return self
        except SourceObserverError:
            self.close()
            raise
        except Exception as exc:
            self.close()
            raise SourceObserverError(
                f"unable to initialize pgoutput observer: {type(exc).__name__}: {exc}"
            ) from exc

    def _read_binary_changes(self, watermark: str):
        assert self.connection is not None
        options = [
            "proto_version", "1",
            "publication_names", self.publication_name,
        ]
        try:
            function_name = (
                "pg_logical_slot_peek_binary_changes"
                if self.persistent else "pg_logical_slot_get_binary_changes"
            )
            cursor = self.connection.execute(
                f"SELECT lsn::text, xid::text, data FROM {function_name}("
                "%s, %s::pg_lsn, NULL::integer, VARIADIC %s::text[])",
                (self.slot_name, watermark, options),
            )
            return cursor.fetchall()
        except Exception as exc:
            raise SourceObserverError(
                f"pgoutput binary WAL read failed: {type(exc).__name__}: {exc}"
            ) from exc

    def acknowledge(self, upto_lsn: str) -> str:
        """Consume only checkpointed WAL and verify the exact slot boundary.

        Persistent observations first peek and validate one complete XID. The
        caller invokes this method only after the external evidence transaction
        and local signed checkpoint are durable. Using get_binary_changes here
        makes the slot a real logical-decoding consumer (including catalog
        horizon advancement needed by PostgreSQL failover-slot synchronization)
        without consuming anything before evidence is durable.
        """
        if not self.persistent or self.connection is None:
            raise SourceObserverError("slot acknowledgement requires an open persistent slot")
        target = parse_lsn(upto_lsn)
        if self.source_cursor_before is None:
            raise SourceObserverError("slot acknowledgement has no captured starting LSN")
        current = parse_lsn(self.source_cursor_before)
        if current > target:
            raise SourceObserverError("persistent slot is already beyond the durable checkpoint")
        if current == target:
            self._pending_ack_rows = None
            return format_lsn(current)

        try:
            options = [
                "proto_version", "1",
                "publication_names", self.publication_name,
            ]
            # Bound decoding at the receipt's exact commit end LSN. The
            # slot's confirmed_flush_lsn must remain equal to the signed cursor.
            consume_through = format_lsn(target)
            rows = self.connection.execute(
                "SELECT lsn::text, xid::text, data "
                "FROM pg_logical_slot_get_binary_changes("
                "%s, %s::pg_lsn, NULL::integer, VARIADIC %s::text[])",
                (self.slot_name, consume_through, options),
            ).fetchall()
            consumed = [
                (str(lsn), str(xid), bytes(data))
                for lsn, xid, data in rows
            ]
            expected = self._pending_ack_rows
            if expected is not None and consumed != expected:
                expected_bounds = [
                    (row[0], row[1]) for row in expected
                ]
                consumed_bounds = [
                    (row[0], row[1]) for row in consumed
                ]
                raise SourceObserverError(
                    "consumed pgoutput records differ from the previously validated peek "
                    f"(expected_count={len(expected)}, consumed_count={len(consumed)}, "
                    f"expected={expected_bounds[:4]}, consumed={consumed_bounds[:4]})"
                )
            if not consumed:
                raise SourceObserverError(
                    "PostgreSQL did not consume the receipt-covered pgoutput transaction"
                )
            row = self.connection.execute(
                "SELECT confirmed_flush_lsn::text FROM pg_replication_slots "
                "WHERE slot_name = %s AND slot_type = 'logical'",
                (self.slot_name,),
            ).fetchone()
            if row is None or row[0] is None:
                raise SourceObserverError("PostgreSQL logical slot acknowledgement is unavailable")
            acknowledged = str(row[0])
            if parse_lsn(acknowledged) != target:
                raise SourceObserverError(
                    "PostgreSQL logical consumption did not stop at the receipt commit LSN "
                    f"(target={format_lsn(target)}, actual={acknowledged}, "
                    f"consume_through={consume_through})"
                )
            self._pending_ack_rows = None
            return acknowledged
        except SourceObserverError:
            raise
        except Exception as exc:
            raise SourceObserverError(
                f"persistent slot acknowledgement failed: {type(exc).__name__}: {exc}"
            ) from exc

    @staticmethod
    def _effect(xid, lsn, index, operation, resource_id, before, after):
        return {
            "event_id": f"pgoutput:{xid}:{lsn}:{index}",
            "operation": operation,
            "path": f"orders.{resource_id}",
            "source_sequence": lsn,
            "source_transaction_id": f"postgres-xid:{xid}",
            "before_sha256": canonical_sha256(before) if before is not None else None,
            "after_sha256": canonical_sha256(after) if after is not None else None,
            "source_record_sha256": canonical_sha256({
                "xid": xid, "lsn": lsn, "operation": operation,
                "resource_id": resource_id, "before": before, "after": after,
            }),
        }

    def _decode_transaction(
        self,
        rows,
        dispatch,
        tool_result,
        *,
        first_transaction_only: bool = False,
    ):
        """Decode one source call, optionally stopping at the first committed XID.

        Persistent slots are peeked, not consumed, so the durable observer may
        safely process only the first complete transaction and leave later XIDs
        for subsequent observe() calls. Temporary one-shot slots retain the
        strict whole-window/one-XID rule because their read consumes the window.
        """
        if not rows:
            raise SourceObserverError("no committed pgoutput transaction in observation window")
        decoder = Decoder(strict_relations=True)
        decoded = []
        xids: set[int] = set()
        first_xid = None
        found_first_commit = False
        for lsn_text, xid_text, payload in rows:
            try:
                xid = int(xid_text)
                parse_lsn(str(lsn_text))
                message = decoder.decode(bytes(payload))
            except Exception as exc:
                raise SourceObserverError(
                    f"pgoutput message decode failed: {type(exc).__name__}: {exc}"
                ) from exc

            if first_transaction_only:
                if not decoded:
                    if not isinstance(message, Begin):
                        raise SourceObserverError(
                            "first pgoutput record is not the beginning of a transaction"
                        )
                    first_xid = xid
                elif xid != first_xid:
                    raise SourceObserverError(
                        "pgoutput XID changed before the first transaction COMMIT"
                    )

            xids.add(xid)
            decoded.append((str(lsn_text), xid, message))
            if first_transaction_only and isinstance(message, Commit):
                found_first_commit = True
                break

        if first_transaction_only:
            if not found_first_commit or first_xid is None:
                raise SourceObserverError(
                    "first pgoutput transaction has no complete COMMIT in the observation window"
                )
            xid = first_xid
        else:
            if len(xids) != 1:
                raise SourceObserverError("pgoutput window contains zero or multiple XIDs")
            xid = next(iter(xids))

        begins = [item for item in decoded if isinstance(item[2], Begin)]
        commits = [item for item in decoded if isinstance(item[2], Commit)]
        if len(begins) != 1 or len(commits) != 1:
            raise SourceObserverError("pgoutput transaction requires exactly one BEGIN and COMMIT")
        if not isinstance(decoded[0][2], Begin) or not isinstance(decoded[-1][2], Commit):
            raise SourceObserverError("pgoutput records fall outside one complete transaction")
        begin = begins[0][2]
        commit = commits[0][2]
        if begin.xid != xid or commit.end_lsn < begin.final_lsn:
            raise SourceObserverError("pgoutput XID/commit boundary is inconsistent")

        contexts = []
        effects = []
        effect_index = 0
        for lsn_text, record_xid, message in decoded:
            if record_xid != xid:
                raise SourceObserverError("pgoutput record XID changed inside transaction")
            if isinstance(message, (Begin, Commit, Relation, Type)):
                continue
            if isinstance(message, (Origin, LogicalMessage)):
                raise SourceObserverError("pgoutput origin/logical messages are outside scope")
            if isinstance(message, Truncate):
                raise SourceObserverError("pgoutput TRUNCATE is not accepted by row-effect policy")

            if isinstance(message, Insert):
                rel = message.relation
                if rel is None or rel.namespace != self.schema:
                    raise SourceObserverError("pgoutput INSERT escaped pinned schema")
                if rel.name == "ghostcap_call_context":
                    contexts.append(_decode_context(message.new, rel))
                elif rel.name == "orders":
                    rid, after = _decode_order(message.new, rel, "INSERT after")
                    effects.append(self._effect(xid, lsn_text, effect_index, "insert", rid, None, after))
                    effect_index += 1
                else:
                    raise SourceObserverError(
                        f"pgoutput INSERT touched unapproved table {rel.namespace}.{rel.name}"
                    )
                continue

            if isinstance(message, Update):
                rel = message.relation
                if rel is None or rel.namespace != self.schema or rel.name != "orders":
                    raise SourceObserverError("pgoutput UPDATE touched an unapproved relation")
                if message.old is None or message.old_kind != "O":
                    raise SourceObserverError("pgoutput UPDATE lacks full old row image")
                old_id, before = _decode_order(message.old, rel, "UPDATE before")
                new_id, after = _decode_order(message.new, rel, "UPDATE after")
                if old_id != new_id:
                    raise SourceObserverError("pgoutput UPDATE changed immutable order ID")
                effects.append(self._effect(xid, lsn_text, effect_index, "update", new_id, before, after))
                effect_index += 1
                continue

            if isinstance(message, Delete):
                rel = message.relation
                if rel is None or rel.namespace != self.schema or rel.name != "orders":
                    raise SourceObserverError("pgoutput DELETE touched an unapproved relation")
                if message.old_kind != "O":
                    raise SourceObserverError("pgoutput DELETE lacks full old row image")
                resource_id, before = _decode_order(message.old, rel, "DELETE before")
                effects.append(self._effect(xid, lsn_text, effect_index, "delete", resource_id, before, None))
                effect_index += 1
                continue

            raise SourceObserverError(f"unsupported pgoutput message: {type(message).__name__}")

        if len(contexts) != 1:
            raise SourceObserverError("pgoutput transaction needs exactly one call-context INSERT")
        call_id, context = contexts[0]
        if call_id != dispatch["call_id"] or context.get("dispatch") != dispatch:
            raise SourceObserverError("pgoutput call-context dispatch/call identity mismatch")
        if context.get("dispatch_sha256") != source_dispatch_sha256(dispatch):
            raise SourceObserverError("pgoutput call-context dispatch digest mismatch")
        if context.get("tool_result") != tool_result:
            raise SourceObserverError("provided tool result differs from committed pgoutput context")
        if context.get("tool_result_sha256") != canonical_sha256(tool_result):
            raise SourceObserverError("pgoutput call-context result digest mismatch")
        consumed_rows = [
            (str(lsn_text), str(xid_text), bytes(payload))
            for lsn_text, xid_text, payload in rows[:len(decoded)]
        ]
        return effects, xid, format_lsn(commit.end_lsn), begin.final_lsn, consumed_rows

    def issue_receipt(self, signing_key, dispatch, tool_result):
        if self.connection is None:
            raise SourceObserverError("pgoutput observation is not open")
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

        self._verify_publication()
        watermark = str(self.connection.execute(
            "SELECT pg_current_wal_lsn()::text"
        ).fetchone()[0])
        rows = self._read_binary_changes(watermark)
        effects, xid, commit_lsn, begin_lsn, consumed_rows = self._decode_transaction(
            rows,
            dispatch,
            tool_result,
            first_transaction_only=self.persistent,
        )
        inventory_after = self._verify_publication()
        if inventory_after != self.expected_inventory:
            raise SourceObserverError("publication inventory changed during observation")

        slot_lsn = parse_lsn(self.source_cursor_before)
        commit_end = parse_lsn(commit_lsn)
        window_watermark_lsn = parse_lsn(watermark)
        if begin_lsn < slot_lsn:
            raise SourceObserverError("source transaction begins before slot cursor")
        if not slot_lsn < commit_end <= window_watermark_lsn:
            raise SourceObserverError("commit is outside the closed WAL observation window")

        # A persistent-slot receipt is bounded to this transaction's commit,
        # not the broader pg_current_wal_lsn() peek limit. That prevents a
        # later queued XID from becoming an implicitly trusted cursor ceiling.
        receipt_watermark = commit_lsn if self.persistent else watermark

        payload = {
            "schema_version": "1.0.0",
            "receipt_id": "postgres-pgoutput-receipt-" + uuid.uuid4().hex,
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
            "scope_manifest_sha256": postgres_scope_manifest_sha256(
                self.schema, self.database_name
            ),
            "coverage_status": "complete",
            "source_cursor_before": f"pg-lsn:{self.source_cursor_before}",
            "source_cursor_after": f"pg-lsn:{commit_lsn}",
            "source_transaction_id": f"postgres-xid:{xid}",
            "source_watermark": f"pg-lsn:{receipt_watermark}",
            "observation_closed": True,
            "observation_started_utc": self.observation_started_utc,
            "observation_ended_utc": utc_now(),
            "effects": effects,
        }
        try:
            receipt = sign_source_effect_receipt(payload, signing_key)
        except (TypeError, ValueError) as exc:
            raise SourceObserverError(f"unable to sign pgoutput receipt: {exc}") from exc
        if self.persistent:
            self._pending_ack_rows = consumed_rows
        return receipt

    def close(self):
        connection = self.connection
        self.connection = None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False


def run_streaming_observer(observer_dsn, schema, publication_name, key_file, input_stream, output_stream):
    first = input_stream.readline()
    if not first:
        raise SourceObserverError("missing dispatch input")
    try:
        dispatch = json.loads(first)
    except (json.JSONDecodeError, TypeError) as exc:
        raise SourceObserverError("first input line must be dispatch JSON") from exc
    if not isinstance(dispatch, dict):
        raise SourceObserverError("dispatch must be a JSON object")

    key = _load_signing_key(key_file)
    with PostgresPgoutputObservation(observer_dsn, schema, publication_name) as observation:
        output_stream.write(json.dumps({
            "ready": True,
            "source_cursor_before": observation.source_cursor_before,
            "source_boundary": SOURCE_BOUNDARY,
            "publication": publication_name,
        }) + "\n")
        output_stream.flush()
        second = input_stream.readline()
        if not second:
            raise SourceObserverError("stream ended before tool-result line")
        try:
            result = json.loads(second)
        except (json.JSONDecodeError, TypeError) as exc:
            raise SourceObserverError("second input line must be tool-result JSON") from exc
        receipt = observation.issue_receipt(key, dispatch, result)
        output_stream.write(json.dumps(receipt, sort_keys=True) + "\n")
        output_stream.flush()


def main():
    parser = argparse.ArgumentParser(description="PostgreSQL pgoutput WAL observer.")
    parser.add_argument("--schema", required=True)
    parser.add_argument("--publication", required=True)
    parser.add_argument("--signing-key-file", required=True)
    parser.add_argument("--dsn-env-var", default="GHOSTCAP_SOURCE_OBSERVER_DSN")
    parser.add_argument("--stream-input", action="store_true")
    args = parser.parse_args()
    dsn = os.environ.get(args.dsn_env_var)
    if not dsn:
        raise SystemExit(f"missing environment variable {args.dsn_env_var}")
    if not args.stream_input:
        raise SystemExit("--stream-input is required")
    try:
        run_streaming_observer(
            dsn, args.schema, args.publication, args.signing_key_file, sys.stdin, sys.stdout
        )
    except SourceObserverError as exc:
        print(f"source observer rejected receipt: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
