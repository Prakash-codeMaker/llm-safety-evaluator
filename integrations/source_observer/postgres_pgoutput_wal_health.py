"""Read-only health inspection for a durable PostgreSQL pgoutput slot."""
from __future__ import annotations

import re
from typing import Any, Mapping

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,47}$")


class WalHealthError(RuntimeError):
    """The read-only WAL health check could not be completed safely."""


def parse_lsn(value: str) -> int:
    if not isinstance(value, str) or value.count("/") != 1:
        raise ValueError("PostgreSQL WAL LSN text is invalid")
    high, low = value.split("/", 1)
    if not high or not low or len(high) > 8 or len(low) > 8:
        raise ValueError("PostgreSQL WAL LSN text is invalid")
    try:
        result = (int(high, 16) << 32) | int(low, 16)
    except ValueError as exc:
        raise ValueError("PostgreSQL WAL LSN text is invalid") from exc
    if not 0 <= result < 1 << 64:
        raise ValueError("PostgreSQL WAL LSN is outside uint64 range")
    return result


def evaluate_slot_health(
    snapshot: Mapping[str, Any],
    *,
    expected_slot_name: str,
    expected_database_name: str,
    expected_source_system_id: str,
    acknowledged_lsn: str,
    watermark_lsn: str,
    min_safe_wal_bytes: int | None = None,
) -> dict[str, Any]:
    """Evaluate a database snapshot without I/O; exported for deterministic tests."""
    if not isinstance(snapshot, Mapping):
        raise TypeError("snapshot must be a mapping")
    if min_safe_wal_bytes is not None and (
        isinstance(min_safe_wal_bytes, bool)
        or not isinstance(min_safe_wal_bytes, int)
        or min_safe_wal_bytes < 0
    ):
        raise ValueError("min_safe_wal_bytes must be a non-negative integer")

    failures: list[str] = []
    critical: list[str] = []
    warnings: list[str] = []
    slot = snapshot.get("slot")
    if slot is None:
        failures.append("slot_missing")
        slot = {}
    elif not isinstance(slot, Mapping):
        failures.append("slot_snapshot_invalid")
        slot = {}

    if snapshot.get("database_name") != expected_database_name:
        failures.append("database_identity_mismatch")
    if snapshot.get("source_system_id") != expected_source_system_id:
        failures.append("source_system_identity_mismatch")
    if slot.get("slot_name") != expected_slot_name:
        failures.append("slot_name_mismatch")
    if slot.get("plugin") != "pgoutput":
        failures.append("slot_plugin_mismatch")
    if slot.get("slot_type") != "logical":
        failures.append("slot_type_mismatch")
    if slot.get("database") != expected_database_name:
        failures.append("slot_database_mismatch")
    if slot.get("temporary") is not False:
        failures.append("slot_is_temporary_or_unknown")
    if slot.get("active") is True:
        failures.append("slot_has_unexpected_active_consumer")
    elif slot.get("active") is not False:
        failures.append("slot_activity_state_unknown")

    if not snapshot.get("wal_status_supported", False):
        failures.append("wal_status_unsupported")
    wal_status = slot.get("wal_status")
    if wal_status == "lost":
        failures.append("wal_status_lost")
    elif wal_status == "unreserved":
        critical.append("wal_status_unreserved")
    elif wal_status == "extended":
        warnings.append("wal_status_extended")
    elif wal_status != "reserved":
        failures.append("wal_status_unknown")

    current_lsn = snapshot.get("current_wal_lsn")
    restart_lsn = slot.get("restart_lsn")
    confirmed_lsn = slot.get("confirmed_flush_lsn")
    retained_wal_bytes = None
    try:
        current_value = parse_lsn(current_lsn)
        restart_value = parse_lsn(restart_lsn)
        confirmed_value = parse_lsn(confirmed_lsn)
        ack_value = parse_lsn(acknowledged_lsn)
        watermark_value = parse_lsn(watermark_lsn)
        if current_value < confirmed_value or current_value < restart_value:
            failures.append("slot_cursor_ahead_of_current_wal")
        retained_wal_bytes = current_value - restart_value
        if confirmed_value > watermark_value:
            failures.append("slot_cursor_ahead_of_signed_watermark")
        elif confirmed_value < ack_value:
            warnings.append("slot_behind_durable_checkpoint_recovery_required")
        if ack_value > watermark_value:
            failures.append("checkpoint_acknowledgement_ahead_of_watermark")
    except (TypeError, ValueError):
        failures.append("wal_lsn_missing_or_invalid")

    safe_wal_size = slot.get("safe_wal_size")
    safe_wal_size_supported = bool(snapshot.get("safe_wal_size_supported", False))
    if safe_wal_size_supported and safe_wal_size is not None:
        if isinstance(safe_wal_size, bool) or not isinstance(safe_wal_size, int):
            failures.append("safe_wal_size_invalid")
        elif safe_wal_size == 0:
            critical.append("safe_wal_size_exhausted")
        elif min_safe_wal_bytes is not None and safe_wal_size <= min_safe_wal_bytes:
            critical.append("safe_wal_size_below_operator_threshold")
    elif safe_wal_size_supported and safe_wal_size is None:
        max_keep = snapshot.get("max_slot_wal_keep_size")
        if isinstance(max_keep, str) and max_keep.strip() not in {"-1", "-1B"}:
            warnings.append("safe_wal_size_unavailable_despite_finite_limit")

    issues = failures + critical + warnings
    status = "failed" if failures else "critical" if critical else "warning" if warnings else "healthy"
    return {
        "status": status,
        "ok": status in {"healthy", "warning"},
        "slot_name": expected_slot_name,
        "database_name": snapshot.get("database_name"),
        "source_system_id": snapshot.get("source_system_id"),
        "server_version_num": snapshot.get("server_version_num"),
        "current_wal_lsn": current_lsn,
        "restart_lsn": restart_lsn,
        "confirmed_flush_lsn": confirmed_lsn,
        "checkpoint_acknowledged_lsn": acknowledged_lsn,
        "checkpoint_watermark_lsn": watermark_lsn,
        "wal_status": wal_status,
        "safe_wal_size_bytes": safe_wal_size if safe_wal_size_supported else None,
        "safe_wal_size_supported": safe_wal_size_supported,
        "max_slot_wal_keep_size": snapshot.get("max_slot_wal_keep_size"),
        "retained_wal_bytes": retained_wal_bytes,
        "issues": issues,
        "read_only": True,
    }


def inspect_postgres_pgoutput_wal_health(
    observer_dsn: str,
    *,
    schema: str,
    slot_name: str,
    expected_database_name: str,
    expected_source_system_id: str,
    acknowledged_lsn: str,
    watermark_lsn: str,
    min_safe_wal_bytes: int | None = None,
) -> dict[str, Any]:
    """Inspect the live slot using SELECTs only; never mutate or recreate it."""
    if not isinstance(schema, str) or not _IDENTIFIER.fullmatch(schema):
        raise ValueError("schema must be a lowercase PostgreSQL identifier")
    if not isinstance(slot_name, str) or not _IDENTIFIER.fullmatch(slot_name):
        raise ValueError("slot_name must be a lowercase PostgreSQL identifier")
    try:
        import psycopg
        from psycopg import sql
    except ImportError as exc:  # pragma: no cover - environment-specific
        raise WalHealthError("install the PostgreSQL observer requirements first") from exc

    connection = None
    try:
        connection = psycopg.connect(observer_dsn, autocommit=True)
        observer_role = connection.execute(
            "SELECT rolsuper, rolreplication, rolcreatedb, rolcreaterole "
            "FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        if observer_role is None or tuple(observer_role) != (False, True, False, False):
            raise WalHealthError(
                "observer must be a non-superuser REPLICATION role without role/database creation"
            )
        direct_access = connection.execute(
            "SELECT has_table_privilege(current_user, %s, 'SELECT') OR "
            "has_table_privilege(current_user, %s, 'INSERT') OR "
            "has_table_privilege(current_user, %s, 'UPDATE') OR "
            "has_table_privilege(current_user, %s, 'DELETE')",
            (f"{schema}.orders",) * 4,
        ).fetchone()[0]
        if direct_access:
            raise WalHealthError("observer has direct business-table privileges")
        context_write = connection.execute(
            "SELECT has_table_privilege(current_user, %s, 'UPDATE') OR "
            "has_table_privilege(current_user, %s, 'DELETE')",
            (f"{schema}.ghostcap_call_context",) * 2,
        ).fetchone()[0]
        if context_write:
            raise WalHealthError("observer has context-table mutation privileges")
        server_version_num = int(connection.execute("SHOW server_version_num").fetchone()[0])
        database_name = str(connection.execute("SELECT current_database()").fetchone()[0])
        meta_rows = connection.execute(
            sql.SQL("SELECT key, value FROM {}.ghostcap_source_meta").format(
                sql.Identifier(schema)
            )
        ).fetchall()
        source_system_id = dict(meta_rows).get("source_system_id")

        columns = {
            str(row[0])
            for row in connection.execute(
                "SELECT attname FROM pg_catalog.pg_attribute "
                "WHERE attrelid = 'pg_catalog.pg_replication_slots'::regclass "
                "AND attnum > 0 AND NOT attisdropped"
            ).fetchall()
        }
        required = {
            "slot_name", "plugin", "slot_type", "database", "temporary",
            "active", "restart_lsn", "confirmed_flush_lsn",
        }
        missing = required - columns
        if missing:
            raise WalHealthError(
                "pg_replication_slots is missing required columns: " + ", ".join(sorted(missing))
            )

        wal_status_supported = "wal_status" in columns
        safe_wal_size_supported = "safe_wal_size" in columns
        selected = [
            "slot_name", "plugin", "slot_type", "database", "temporary", "active",
            "restart_lsn::text AS restart_lsn",
            "confirmed_flush_lsn::text AS confirmed_flush_lsn",
        ]
        if wal_status_supported:
            selected.append("wal_status")
        if safe_wal_size_supported:
            selected.append("safe_wal_size")
        slot_row = connection.execute(
            sql.SQL("SELECT {} FROM pg_catalog.pg_replication_slots WHERE slot_name = %s").format(
                sql.SQL(", ").join(sql.SQL(item) for item in selected)
            ),
            (slot_name,),
        ).fetchone()
        slot_names = [
            item.split(" AS ")[-1].split("::")[0] for item in selected
        ]
        slot = dict(zip(slot_names, slot_row)) if slot_row is not None else None
        current_wal_lsn = str(
            connection.execute("SELECT pg_current_wal_lsn()::text").fetchone()[0]
        )
        max_slot_wal_keep_size = connection.execute(
            "SELECT current_setting('max_slot_wal_keep_size', true)"
        ).fetchone()[0]
        return evaluate_slot_health(
            {
                "server_version_num": server_version_num,
                "database_name": database_name,
                "source_system_id": source_system_id,
                "current_wal_lsn": current_wal_lsn,
                "max_slot_wal_keep_size": max_slot_wal_keep_size,
                "wal_status_supported": wal_status_supported,
                "safe_wal_size_supported": safe_wal_size_supported,
                "slot": slot,
            },
            expected_slot_name=slot_name,
            expected_database_name=expected_database_name,
            expected_source_system_id=expected_source_system_id,
            acknowledged_lsn=acknowledged_lsn,
            watermark_lsn=watermark_lsn,
            min_safe_wal_bytes=min_safe_wal_bytes,
        )
    except WalHealthError:
        raise
    except Exception as exc:
        raise WalHealthError(
            f"unable to inspect PostgreSQL WAL health: {type(exc).__name__}: {exc}"
        ) from exc
    finally:
        if connection is not None:
            connection.close()
