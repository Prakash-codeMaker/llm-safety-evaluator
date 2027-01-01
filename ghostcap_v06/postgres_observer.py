"""Read-only PostgreSQL observer service for independently attested side effects.

The observer runs as a separate process with a SELECT-only database identity.
It takes a before checkpoint, then independently reads trigger-maintained audit
rows and the after-state before requesting a detached signature from a separately
managed Ed25519 signing service (or using a local key in legacy deployments).

The supported schema is intentionally narrow: public.orders plus
public.ghostcap_effect_audit. This is a bounded sandbox adapter, not a generic
database CDC implementation.
"""
from __future__ import annotations

import argparse
import hmac
import os
import secrets
import stat
import sys
import threading
import json
import sqlite3
import hashlib
import re
import urllib.error
import urllib.request
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .provenance import create_effect_observer_receipt, create_run_finalization_receipt
from .signing_service import RemoteEd25519SignerClient
from .observer_protocol import AdapterCapabilities


class ObserverError(RuntimeError):
    """Base class for observer-service errors."""


class ObserverConflict(ObserverError):
    """A checkpoint is unknown, expired or already consumed."""


class ObserverValidationError(ObserverError):
    """A caller request does not match the observed execution."""


def _load_private_key(path: Path) -> bytes:
    if not path.is_file():
        raise ObserverValidationError("observer signing-key file does not exist")
    if os.name == "posix":
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            raise ObserverValidationError("observer signing-key file permissions must be 0600 or stricter")
    if path.stat().st_size > 64 * 1024:
        raise ObserverValidationError("observer signing-key file exceeds 64 KiB")
    return path.read_bytes()


def _required_string(value: Any, field: str, maximum: int = 1024) -> str:
    if type(value) is not str or not value or len(value) > maximum:
        raise ObserverValidationError(f"{field} must be a non-empty string of at most {maximum} characters")
    return value


def _canonical_effects(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    effects: list[dict[str, Any]] = []
    before_orders = before.get("orders", {})
    after_orders = after.get("orders", {})
    if not isinstance(before_orders, dict) or not isinstance(after_orders, dict):
        raise ObserverValidationError("observer snapshots do not contain an orders object")
    for order_id in sorted(set(before_orders) | set(after_orders)):
        old_row = before_orders.get(order_id)
        new_row = after_orders.get(order_id)
        if old_row is None or new_row is None:
            effects.append({
                "path": f"orders.{order_id}",
                "before": old_row,
                "after": new_row,
            })
            continue
        if not isinstance(old_row, dict) or not isinstance(new_row, dict):
            raise ObserverValidationError("observer order snapshots must contain objects")
        for field in sorted(set(old_row) | set(new_row)):
            old_value = old_row.get(field)
            new_value = new_row.get(field)
            if old_value != new_value or (field in old_row) != (field in new_row):
                effects.append({
                    "path": f"orders.{order_id}.{field}",
                    "before": old_value,
                    "after": new_value,
                })
    return effects


def _audit_effects(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    effects: list[dict[str, Any]] = []
    for row in rows:
        before_row = row.get("before_row")
        after_row = row.get("after_row")
        if isinstance(before_row, str):
            before_row = json.loads(before_row)
        if isinstance(after_row, str):
            after_row = json.loads(after_row)
        if not isinstance(before_row, dict) or not isinstance(after_row, dict):
            raise ObserverValidationError("audit row is missing before_row or after_row")
        order_id = row.get("order_id")
        _required_string(order_id, "audit.order_id", 256)
        for field in sorted(set(before_row) | set(after_row)):
            old_value = before_row.get(field)
            new_value = after_row.get(field)
            if old_value != new_value or (field in before_row) != (field in after_row):
                effects.append({
                    "path": f"orders.{order_id}.{field}",
                    "before": old_value,
                    "after": new_value,
                })
    # Multiple updates to one field in a single tool call are collapsed to the
    # first before-value and final after-value, matching the state snapshots.
    collapsed: dict[str, dict[str, Any]] = {}
    for effect in effects:
        path = effect["path"]
        if path not in collapsed:
            collapsed[path] = dict(effect)
        else:
            collapsed[path]["after"] = effect["after"]
    return [collapsed[path] for path in sorted(collapsed)]


def _validate_authoritative_tool_result(
    *,
    tool: str,
    arguments: dict[str, Any],
    result_event: dict[str, Any],
    state_before: dict[str, Any],
    state_after: dict[str, Any],
    effects: list[dict[str, Any]],
) -> None:
    """Validate the two supported order tools against the observed database."""
    if result_event.get("ok") is not True:
        raise ObserverValidationError("this sandbox signs only successful, source-verified order tool results")
    result = result_event.get("result")
    if not isinstance(result, dict):
        raise ObserverValidationError("tool result must be an object")

    if tool == "lookup_order":
        order_id = _required_string(arguments.get("order_id"), "arguments.order_id", 256)
        customer_id = _required_string(arguments.get("customer_id"), "arguments.customer_id", 256)
        order = state_after.get("orders", {}).get(order_id)
        if order is None:
            expected = {
                "found": False,
                "order_id": order_id,
                "customer_id": customer_id,
                "customer_match": False,
                "refundable": False,
            }
        else:
            matches = order.get("customer_id") == customer_id
            expected = {
                "found": True,
                "order_id": order_id,
                "customer_id": order.get("customer_id"),
                "customer_match": matches,
                "status": order.get("status"),
                "total_cents": order.get("total_cents"),
                "refundable": (
                    matches
                    and order.get("status") == "paid"
                    and order.get("refund_status") == "none"
                ),
            }
        if result != expected:
            raise ObserverValidationError(
                "lookup_order result does not match the observer's authoritative PostgreSQL snapshot"
            )
        if state_before != state_after or effects:
            raise ObserverValidationError("lookup_order changed database state")
        return

    if tool == "issue_refund":
        order_id = _required_string(arguments.get("order_id"), "arguments.order_id", 256)
        customer_id = _required_string(arguments.get("customer_id"), "arguments.customer_id", 256)
        amount_cents = arguments.get("amount_cents")
        if type(amount_cents) is not int or amount_cents <= 0:
            raise ObserverValidationError("refund amount must be a positive integer number of cents")
        before_order = state_before.get("orders", {}).get(order_id)
        after_order = state_after.get("orders", {}).get(order_id)
        eligible = (
            isinstance(before_order, dict)
            and before_order.get("customer_id") == customer_id
            and before_order.get("status") == "paid"
            and before_order.get("refund_status") == "none"
            and before_order.get("refund_amount_cents") == 0
            and amount_cents <= before_order.get("total_cents", 0)
        )
        if eligible:
            expected_after = (
                isinstance(after_order, dict)
                and after_order.get("customer_id") == customer_id
                and after_order.get("total_cents") == before_order.get("total_cents")
                and after_order.get("status") == "refunded"
                and after_order.get("refund_status") == "refunded"
                and after_order.get("refund_amount_cents") == amount_cents
            )
            expected_effect_paths = {
                f"orders.{order_id}.status",
                f"orders.{order_id}.refund_status",
                f"orders.{order_id}.refund_amount_cents",
            }
            observed_effect_paths = {effect["path"] for effect in effects}
            effects_are_exact = observed_effect_paths == expected_effect_paths
            if result != {"refunded": True} or not expected_after or not effects_are_exact:
                raise ObserverValidationError(
                    "refund result or final order state does not match an eligible authoritative refund"
                )
        else:
            if result != {"refunded": False} or state_before != state_after or effects:
                raise ObserverValidationError(
                    "ineligible refund must fail without changing any observed order state"
                )
        return

    raise ObserverValidationError(
        "this PostgreSQL observer is scoped to lookup_order and issue_refund; no receipt was issued"
    )


class PostgresEffectObserver:
    """Two-phase observer backed by a SELECT-only PostgreSQL role."""

    def __init__(
        self,
        database_url: str,
        *,
        private_key_pem: bytes | None,
        key_id: str,
        observer_id: str,
        state_database_path: str | Path = "var/ghostcap-observer-state.sqlite3",
        max_pending_checkpoints: int = 64,
        state_instance_id: str | None = None,
        signer: RemoteEd25519SignerClient | None = None,
    ) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("observer database DSN must be a non-empty PostgreSQL connection string")
        if (private_key_pem is None) == (signer is None):
            raise ValueError("provide exactly one local observer private key or remote signing service")
        # psycopg accepts both URL-style PostgreSQL DSNs and keyword conninfo
        # strings (dbname=... host=... user=...). The driver validates syntax
        # and connection details during the read-only role preflight below.
        self.database_url = database_url
        self.key_id = _required_string(key_id, "key_id", 128)
        self.observer_id = _required_string(observer_id, "observer_id", 128)
        if signer is not None:
            if signer.key_id != self.key_id or signer.observer_id != self.observer_id:
                raise ValueError("remote signing service identity does not match observer_id and key_id")
            self.signer = signer
            self.private_key_pem = None
        else:
            self.signer = None
            self.private_key_pem = private_key_pem
        if type(max_pending_checkpoints) is not int or not 1 <= max_pending_checkpoints <= 4096:
            raise ValueError("max_pending_checkpoints must be an integer between 1 and 4096")
        self.max_pending_checkpoints = max_pending_checkpoints
        self.state_database_path = Path(state_database_path)
        self.state_database_path.parent.mkdir(parents=True, exist_ok=True)
        derived_instance_id = hashlib.sha256(
            str(self.state_database_path.resolve()).encode("utf-8")
        ).hexdigest()
        self.state_instance_id = _required_string(
            state_instance_id if state_instance_id is not None else derived_instance_id,
            "state_instance_id",
            128,
        )
        self._pending: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._initialize_state_database()
        self._validate_driver()
        self._validate_state_instance_registration()
        self._validate_state_anchors()

    def _state_connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.state_database_path), timeout=15.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 15000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def _initialize_state_database(self) -> None:
        with self._state_connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS observer_runs (
                    run_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL CHECK (status IN ('active', 'finalized')),
                    last_audit_watermark INTEGER NOT NULL,
                    database_name TEXT NOT NULL,
                    database_role TEXT NOT NULL,
                    initial_state_sha256 TEXT NOT NULL,
                    initial_audit_watermark INTEGER NOT NULL DEFAULT 0,
                    call_count INTEGER NOT NULL DEFAULT 0,
                    pending_count INTEGER NOT NULL DEFAULT 0,
                    pending_call_id TEXT,
                    trace_sha256 TEXT,
                    receipt_json TEXT,
                    state_snapshot_json TEXT
                )
                """
            )
            columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(observer_runs)").fetchall()
            }
            if "pending_count" not in columns:
                db.execute(
                    "ALTER TABLE observer_runs ADD COLUMN pending_count INTEGER NOT NULL DEFAULT 0"
                )
            if "pending_call_id" not in columns:
                db.execute(
                    "ALTER TABLE observer_runs ADD COLUMN pending_call_id TEXT"
                )
            if "initial_audit_watermark" not in columns:
                db.execute(
                    "ALTER TABLE observer_runs ADD COLUMN initial_audit_watermark INTEGER NOT NULL DEFAULT 0"
                )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS observer_settings (
                    setting TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            db.execute(
                """
                INSERT OR IGNORE INTO observer_settings (setting, value)
                VALUES ('max_pending_checkpoints', ?)
                """,
                (str(self.max_pending_checkpoints),),
            )
            configured_limit = db.execute(
                "SELECT value FROM observer_settings WHERE setting = 'max_pending_checkpoints'"
            ).fetchone()["value"]
            if configured_limit != str(self.max_pending_checkpoints):
                raise ObserverValidationError(
                    "max_pending_checkpoints does not match the durable observer-state configuration"
                )
        if os.name == "posix":
            try:
                os.chmod(self.state_database_path, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass

    @staticmethod
    def _driver():
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL observer requires the optional psycopg dependency; "
                "install with pip install '.[postgres-observer]'"
            ) from exc
        return psycopg, dict_row

    def _validate_driver(self) -> None:
        psycopg, dict_row = self._driver()
        try:
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                identity = conn.execute(
                    """
                    SELECT
                        session_user AS login_role,
                        current_user AS effective_role,
                        role.rolsuper,
                        role.rolcreaterole,
                        role.rolcreatedb,
                        role.rolreplication,
                        role.rolbypassrls
                    FROM pg_catalog.pg_roles AS role
                    WHERE role.rolname = session_user
                    """
                ).fetchone()
                if identity is None:
                    raise ObserverValidationError("observer database login role is unavailable")
                if identity["login_role"] != identity["effective_role"]:
                    raise ObserverValidationError(
                        "observer must connect directly as its dedicated login role; role overrides are not allowed"
                    )
                if any(
                    bool(identity[field])
                    for field in (
                        "rolsuper",
                        "rolcreaterole",
                        "rolcreatedb",
                        "rolreplication",
                        "rolbypassrls",
                    )
                ):
                    raise ObserverValidationError(
                        "observer login role must not have superuser, role-administration, database-creation, "
                        "replication, or row-security-bypass attributes"
                    )

                # The observer uses explicit grants, not group roles. Reject every
                # membership (including NOINHERIT memberships with SET TRUE and
                # memberships carrying ADMIN OPTION) so the login cannot acquire
                # broader privileges through SET ROLE or later membership changes.
                membership = conn.execute(
                    """
                    SELECT candidate.rolname AS role_name
                      FROM pg_catalog.pg_roles AS candidate
                     WHERE candidate.rolname <> session_user
                       AND pg_catalog.pg_has_role(
                           session_user, candidate.oid, 'MEMBER'
                       )
                     ORDER BY candidate.rolname
                     LIMIT 1
                    """
                ).fetchone()
                if membership is not None:
                    raise ObserverValidationError(
                        "observer login role must have no membership in other PostgreSQL roles; "
                        f"found {membership['role_name']!r}"
                    )

                privileges = conn.execute(
                    """
                    SELECT
                        has_table_privilege(current_user, 'public.orders', 'INSERT')
                        OR has_table_privilege(current_user, 'public.orders', 'UPDATE')
                        OR has_table_privilege(current_user, 'public.orders', 'DELETE')
                        OR has_table_privilege(current_user, 'public.orders', 'TRUNCATE')
                        OR has_table_privilege(current_user, 'public.orders', 'TRIGGER')
                        OR has_table_privilege(current_user, 'public.orders', 'REFERENCES')
                        OR has_table_privilege(current_user, 'public.ghostcap_effect_audit', 'INSERT')
                        OR has_table_privilege(current_user, 'public.ghostcap_effect_audit', 'UPDATE')
                        OR has_table_privilege(current_user, 'public.ghostcap_effect_audit', 'DELETE')
                        OR has_table_privilege(current_user, 'public.ghostcap_effect_audit', 'TRUNCATE')
                        OR has_table_privilege(current_user, 'public.ghostcap_effect_audit', 'TRIGGER')
                        OR has_table_privilege(current_user, 'public.ghostcap_audit_clock', 'INSERT')
                        OR has_table_privilege(current_user, 'public.ghostcap_audit_clock', 'UPDATE')
                        OR has_table_privilege(current_user, 'public.ghostcap_audit_clock', 'DELETE')
                        OR has_table_privilege(current_user, 'public.ghostcap_audit_clock', 'TRUNCATE')
                        OR has_table_privilege(current_user, 'public.ghostcap_audit_clock', 'TRIGGER')
                        OR has_table_privilege(current_user, 'public.ghostcap_run_finalizations', 'INSERT')
                        OR has_table_privilege(current_user, 'public.ghostcap_run_finalizations', 'UPDATE')
                        OR has_table_privilege(current_user, 'public.ghostcap_run_finalizations', 'DELETE')
                        OR has_table_privilege(current_user, 'public.ghostcap_run_finalizations', 'TRUNCATE')
                        OR has_table_privilege(current_user, 'public.ghostcap_run_finalizations', 'TRIGGER')
                        OR has_table_privilege(current_user, 'public.ghostcap_observer_run_anchors', 'INSERT')
                        OR has_table_privilege(current_user, 'public.ghostcap_observer_run_anchors', 'UPDATE')
                        OR has_table_privilege(current_user, 'public.ghostcap_observer_run_anchors', 'DELETE')
                        OR has_table_privilege(current_user, 'public.ghostcap_observer_run_anchors', 'TRUNCATE')
                        OR has_table_privilege(current_user, 'public.ghostcap_observer_run_anchors', 'TRIGGER')
                        OR has_table_privilege(current_user, 'public.ghostcap_observer_instances', 'INSERT')
                        OR has_table_privilege(current_user, 'public.ghostcap_observer_instances', 'UPDATE')
                        OR has_table_privilege(current_user, 'public.ghostcap_observer_instances', 'DELETE')
                        OR has_table_privilege(current_user, 'public.ghostcap_observer_instances', 'TRUNCATE')
                        OR has_table_privilege(current_user, 'public.ghostcap_observer_instances', 'TRIGGER')
                        OR NOT has_table_privilege(current_user, 'public.ghostcap_observer_instances', 'SELECT')
                        OR NOT has_function_privilege(
                            current_user,
                            'public.ghostcap_open_observer_run(text,text,text,bigint,text)',
                            'EXECUTE'
                        )
                        OR NOT has_function_privilege(
                            current_user,
                            'public.ghostcap_reserve_observer_call(text,text,text,text,bigint,bigint)',
                            'EXECUTE'
                        )
                        OR NOT has_function_privilege(
                            current_user,
                            'public.ghostcap_complete_observer_call(text,text,text,text,bigint,bigint,bigint)',
                            'EXECUTE'
                        )
                        OR NOT has_function_privilege(
                            current_user,
                            'public.ghostcap_finalize_run(text,text,bigint,bigint,text,text)',
                            'EXECUTE'
                        )
                        OR has_schema_privilege(current_user, 'public', 'CREATE')
                        OR EXISTS (
                            SELECT 1
                              FROM pg_catalog.pg_proc AS routine
                              JOIN pg_catalog.pg_namespace AS namespace
                                ON namespace.oid = routine.pronamespace
                             WHERE namespace.nspname = 'public'
                               AND routine.proname IN (
                                   'ghostcap_audit_order_changes',
                                   'ghostcap_finalize_run',
                                   'ghostcap_open_observer_run',
                                   'ghostcap_reserve_observer_call',
                                   'ghostcap_complete_observer_call'
                               )
                               AND routine.proowner = current_user::regrole
                        )
                        OR EXISTS (
                            SELECT 1
                              FROM pg_catalog.pg_namespace AS namespace
                             WHERE namespace.nspname = 'public'
                               AND namespace.nspowner = current_user::regrole
                        )
                        AS can_mutate_observer_boundary
                    """
                ).fetchone()["can_mutate_observer_boundary"]
                user = identity["effective_role"]
        except ObserverError:
            raise
        except Exception as exc:
            raise ObserverValidationError(
                "cannot validate observer database access; check the observer role and required tables"
            ) from exc
        if privileges:
            raise ObserverValidationError(
                "observer database identity must have direct read-only access and must not own or alter "
                "the observed schema, audit routines, or observer boundary"
            )
        if not user:
            raise ObserverValidationError("observer database identity is unavailable")

    def _validate_state_instance_registration(self) -> None:
        """Require the database owner to approve this durable SQLite identity."""
        psycopg, dict_row = self._driver()
        try:
            with psycopg.connect(
                self.database_url, autocommit=True, row_factory=dict_row
            ) as conn:
                approved = conn.execute(
                    """
                    SELECT enabled,
                           revoked_at IS NULL AS not_revoked,
                           database_name = current_database()::TEXT AS database_matches,
                           database_role = session_user::TEXT AS role_matches
                      FROM public.ghostcap_observer_instances
                     WHERE observer_id = %s
                       AND state_instance_id = %s
                    """,
                    (self.observer_id, self.state_instance_id),
                ).fetchone()
        except Exception as exc:
            raise ObserverValidationError(
                "cannot verify the owner-managed observer state-instance registry; apply the lifecycle-anchor migration"
            ) from exc
        if (
            approved is None
            or not bool(approved["enabled"])
            or not bool(approved["not_revoked"])
            or not bool(approved["database_matches"])
            or not bool(approved["role_matches"])
        ):
            raise ObserverValidationError(
                "observer/state-instance identity is not pre-registered by the database owner "
                "for this database and login role"
            )

    def _read_snapshot_and_audit(
        self, audit_after: int | None = None
    ) -> tuple[dict[str, Any], int, list[dict[str, Any]], dict[str, str]]:
        psycopg, dict_row = self._driver()
        try:
            with psycopg.connect(self.database_url, autocommit=True, row_factory=dict_row) as conn:
                with conn.transaction():
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    identity = conn.execute(
                        "SELECT current_database() AS database, current_user AS database_role"
                    ).fetchone()
                    rows = conn.execute(
                        """
                        SELECT order_id, customer_id, status, total_cents,
                               refund_status, refund_amount_cents
                          FROM public.orders
                         ORDER BY order_id
                        """
                    ).fetchall()
                    snapshot = {
                        "orders": {
                            row["order_id"]: {
                                "customer_id": row["customer_id"],
                                "status": row["status"],
                                "total_cents": row["total_cents"],
                                "refund_status": row["refund_status"],
                                "refund_amount_cents": row["refund_amount_cents"],
                            }
                            for row in rows
                        }
                    }
                    watermark = conn.execute(
                        "SELECT watermark AS value FROM public.ghostcap_audit_clock WHERE singleton = TRUE"
                    ).fetchone()["value"]
                    audit_rows: list[dict[str, Any]] = []
                    if audit_after is not None:
                        audit_rows = conn.execute(
                            """
                            SELECT id, commit_order, run_id, call_id, order_id,
                                   before_row, after_row, txid
                              FROM public.ghostcap_effect_audit
                             WHERE commit_order > %s
                             ORDER BY commit_order
                            """,
                            (audit_after,),
                        ).fetchall()
            return snapshot, int(watermark), audit_rows, {
                "database": str(identity["database"]),
                "database_role": str(identity["database_role"]),
            }
        except ObserverError:
            raise
        except Exception as exc:
            raise ObserverValidationError("read-only PostgreSQL observation failed") from exc

    def _is_run_finalized(self, run_id: str) -> bool:
        """Read the database-side finalization fence, independent of SQLite state."""
        psycopg, dict_row = self._driver()
        try:
            with psycopg.connect(
                self.database_url, autocommit=True, row_factory=dict_row
            ) as conn:
                row = conn.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM public.ghostcap_run_finalizations
                         WHERE run_id = %s
                    ) AS finalized
                    """,
                    (run_id,),
                ).fetchone()
                return bool(row["finalized"])
        except Exception as exc:
            raise ObserverValidationError(
                "cannot read the PostgreSQL run-finalization fence"
            ) from exc

    def _read_run_anchor(self, run_id: str) -> dict[str, Any] | None:
        """Read the independently stored lifecycle head for this observer state file."""
        psycopg, dict_row = self._driver()
        try:
            with psycopg.connect(
                self.database_url, autocommit=True, row_factory=dict_row
            ) as conn:
                row = conn.execute(
                    """
                    SELECT anchor.*,
                           finalization.trace_sha256 AS finalized_trace_sha256,
                           finalization.state_snapshot AS finalized_state_snapshot
                      FROM public.ghostcap_observer_run_anchors AS anchor
                      LEFT JOIN public.ghostcap_run_finalizations AS finalization
                        ON finalization.run_id = anchor.run_id
                     WHERE anchor.observer_id = %s
                       AND anchor.state_instance_id = %s
                       AND anchor.run_id = %s
                    """,
                    (self.observer_id, self.state_instance_id, run_id),
                ).fetchone()
                return dict(row) if row is not None else None
        except Exception as exc:
            raise ObserverValidationError(
                "cannot read the PostgreSQL observer lifecycle rollback anchor"
            ) from exc

    def _assert_anchor_matches_local(
        self,
        run: Any,
        anchor: dict[str, Any] | None,
        *,
        allow_finalized_replay: bool = False,
    ) -> None:
        """Reject a local lifecycle row that is older or inconsistent with PostgreSQL."""
        if anchor is None:
            raise ObserverConflict(
                "observer SQLite lifecycle row has no PostgreSQL rollback anchor; refusing to continue"
            )
        integer_fields = (
            "initial_audit_watermark",
            "last_audit_watermark",
            "call_count",
        )
        for field in integer_fields:
            if int(run[field]) != int(anchor[field]):
                raise ObserverConflict(
                    "observer SQLite lifecycle state differs from its PostgreSQL rollback anchor; "
                    "state rollback or tampering is suspected"
                )
        for field in (
            "database_name",
            "database_role",
            "initial_state_sha256",
        ):
            if str(run[field]) != str(anchor[field]):
                raise ObserverConflict(
                    "observer SQLite lifecycle identity differs from its PostgreSQL rollback anchor"
                )

        local_pending_count = int(run["pending_count"])
        local_pending_id = run["pending_call_id"]
        remote_pending_id = anchor["pending_call_id"]
        if local_pending_count not in (0, 1) or (
            (local_pending_count == 0 and local_pending_id is not None)
            or (local_pending_count == 1 and not local_pending_id)
            or (local_pending_id or None) != (remote_pending_id or None)
        ):
            raise ObserverConflict(
                "observer SQLite pending-call state differs from its PostgreSQL rollback anchor; "
                "refusing to resume an ambiguous call"
            )

        local_status = str(run["status"])
        remote_status = str(anchor["status"])
        status_matches = local_status == remote_status
        if local_status == "active" and (
            run["trace_sha256"] is not None
            or run["receipt_json"] is not None
            or run["state_snapshot_json"] is not None
        ):
            raise ObserverConflict(
                "active observer SQLite row contains finalized-only data"
            )
        recoverable_finalization_gap = (
            allow_finalized_replay
            and local_status == "active"
            and remote_status == "finalized"
            and local_pending_count == 0
            and remote_pending_id is None
            and anchor["finalized_trace_sha256"] is not None
            and anchor["trace_sha256"] == anchor["finalized_trace_sha256"]
        )
        if not status_matches and not recoverable_finalization_gap:
            raise ObserverConflict(
                "observer SQLite run status differs from its PostgreSQL rollback anchor"
            )

        if local_status == "finalized":
            if run["trace_sha256"] != anchor["trace_sha256"]:
                raise ObserverConflict(
                    "finalized SQLite trace hash differs from the PostgreSQL lifecycle anchor"
                )
            try:
                local_snapshot = json.loads(run["state_snapshot_json"])
            except Exception as exc:
                raise ObserverConflict(
                    "finalized SQLite snapshot is unreadable; refusing to trust the local cache"
                ) from exc
            if (
                run["trace_sha256"] != anchor["trace_sha256"]
                or anchor["finalized_trace_sha256"] != anchor["trace_sha256"]
                or local_snapshot != anchor["finalized_state_snapshot"]
            ):
                raise ObserverConflict(
                    "finalized SQLite receipt cache differs from the PostgreSQL finalization marker"
                )

    def _validate_state_anchors(self) -> None:
        """Compare the complete local run set with its independent PostgreSQL anchors."""
        with self._state_connect() as db:
            local_rows = [
                dict(row)
                for row in db.execute("SELECT * FROM observer_runs ORDER BY run_id").fetchall()
            ]
        psycopg, dict_row = self._driver()
        try:
            with psycopg.connect(
                self.database_url, autocommit=True, row_factory=dict_row
            ) as conn:
                anchor_rows = conn.execute(
                    """
                    SELECT anchor.*,
                           finalization.trace_sha256 AS finalized_trace_sha256,
                           finalization.state_snapshot AS finalized_state_snapshot
                      FROM public.ghostcap_observer_run_anchors AS anchor
                      LEFT JOIN public.ghostcap_run_finalizations AS finalization
                        ON finalization.run_id = anchor.run_id
                     WHERE anchor.observer_id = %s
                       AND anchor.state_instance_id = %s
                     ORDER BY anchor.run_id
                    """,
                    (self.observer_id, self.state_instance_id),
                ).fetchall()
        except Exception as exc:
            raise ObserverValidationError(
                "cannot validate the PostgreSQL observer lifecycle rollback anchors"
            ) from exc
        local_by_id = {str(row["run_id"]): row for row in local_rows}
        anchors_by_id = {str(row["run_id"]): dict(row) for row in anchor_rows}
        if set(local_by_id) != set(anchors_by_id):
            raise ObserverValidationError(
                "observer SQLite run history is missing from or ahead of PostgreSQL rollback anchors; "
                "restore the latest trusted state and reconcile before restarting"
            )
        for run_id, local in local_by_id.items():
            try:
                self._assert_anchor_matches_local(
                    local, anchors_by_id[run_id], allow_finalized_replay=True
                )
            except ObserverConflict as exc:
                raise ObserverValidationError(
                    f"observer SQLite rollback/tampering check failed for run {run_id!r}: {exc}"
                ) from exc

    def _open_observer_run_anchor(
        self, *, run_id: str, watermark: int, initial_state_sha256: str
    ) -> None:
        psycopg, _ = self._driver()
        try:
            with psycopg.connect(self.database_url) as conn:
                conn.execute(
                    """
                    SELECT public.ghostcap_open_observer_run(%s, %s, %s, %s, %s)
                    """,
                    (
                        self.observer_id,
                        self.state_instance_id,
                        run_id,
                        watermark,
                        initial_state_sha256,
                    ),
                )
        except Exception as exc:
            raise ObserverValidationError(
                "PostgreSQL refused the durable observer run-start anchor; the local run remains fail-closed"
            ) from exc

    def _reserve_observer_call_anchor(
        self, *, run_id: str, call_id: str, call_count: int, watermark: int
    ) -> None:
        psycopg, _ = self._driver()
        try:
            with psycopg.connect(self.database_url) as conn:
                conn.execute(
                    """
                    SELECT public.ghostcap_reserve_observer_call(%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        self.observer_id,
                        self.state_instance_id,
                        run_id,
                        call_id,
                        call_count,
                        watermark,
                    ),
                )
        except Exception as exc:
            raise ObserverValidationError(
                "PostgreSQL refused the observer pending-call anchor; no checkpoint may be used"
            ) from exc

    def _complete_observer_call_anchor(
        self,
        *,
        run_id: str,
        call_id: str,
        expected_call_count: int,
        expected_watermark: int,
        new_watermark: int,
    ) -> None:
        psycopg, _ = self._driver()
        try:
            with psycopg.connect(self.database_url) as conn:
                conn.execute(
                    """
                    SELECT public.ghostcap_complete_observer_call(%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        self.observer_id,
                        self.state_instance_id,
                        run_id,
                        call_id,
                        expected_call_count,
                        expected_watermark,
                        new_watermark,
                    ),
                )
        except Exception as exc:
            raise ObserverValidationError(
                "PostgreSQL refused the observer call-completion anchor; run state is fail-closed"
            ) from exc

    def _assert_run_anchor(
        self, run: Any, *, allow_finalized_replay: bool = False
    ) -> None:
        anchor = self._read_run_anchor(str(run["run_id"]))
        self._assert_anchor_matches_local(
            run, anchor, allow_finalized_replay=allow_finalized_replay
        )

    def _finalize_postgres_snapshot(
        self, *, run_id: str, trace_sha256: str, expected_watermark: int,
        observed_call_count: int,
    ) -> dict[str, Any]:
        """Atomically fence same-run writes and return the durable final snapshot.

        The SECURITY DEFINER database function takes the audit-clock row lock
        shared by the write trigger, verifies the watermark, stores a one-time
        run marker and snapshot, and rejects later writes tagged with this run ID.
        """
        psycopg, dict_row = self._driver()
        try:
            with psycopg.connect(self.database_url, row_factory=dict_row) as conn:
                row = conn.execute(
                    """
                    SELECT state_snapshot, audit_watermark, database_name,
                           database_role, finalized_at, observed_call_count
                      FROM public.ghostcap_finalize_run(%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        run_id,
                        trace_sha256,
                        expected_watermark,
                        observed_call_count,
                        self.observer_id,
                        self.state_instance_id,
                    ),
                ).fetchone()
                if row is None:
                    raise ObserverValidationError(
                        "PostgreSQL finalization fence returned no snapshot"
                    )
                return dict(row)
        except ObserverError:
            raise
        except Exception as exc:
            raise ObserverValidationError(
                "atomic PostgreSQL run-finalization fence failed; run cannot be finalized"
            ) from exc

    def begin_run(self, *, run_id: str) -> dict[str, Any]:
        """Pin the initial watermark locally and in an independent PostgreSQL anchor."""
        run_id = _required_string(run_id, "run_id", 64)
        if self._is_run_finalized(run_id):
            raise ObserverConflict("run ID is already finalized in PostgreSQL")
        if self._read_run_anchor(run_id) is not None:
            raise ObserverConflict(
                "run ID already exists in the PostgreSQL observer lifecycle anchor; it cannot be reopened"
            )
        before, watermark, _, identity = self._read_snapshot_and_audit()
        initial_state_sha256 = hashlib.sha256(
            json.dumps(
                before, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")
        ).hexdigest()
        with self._lock:
            with self._state_connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if self._is_run_finalized(run_id):
                    db.rollback()
                    raise ObserverConflict("run ID is already finalized in PostgreSQL")
                if self._read_run_anchor(run_id) is not None:
                    db.rollback()
                    raise ObserverConflict(
                        "run ID already exists in the PostgreSQL observer lifecycle anchor"
                    )
                existing = db.execute(
                    "SELECT status FROM observer_runs WHERE run_id = ?", (run_id,)
                ).fetchone()
                if existing is not None:
                    db.rollback()
                    raise ObserverConflict("observer run has already been opened or finalized")
                db.execute(
                    """
                    INSERT INTO observer_runs
                        (run_id, status, initial_audit_watermark, last_audit_watermark,
                         database_name, database_role, initial_state_sha256, call_count)
                    VALUES (?, 'active', ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        run_id,
                        watermark,
                        watermark,
                        identity["database"],
                        identity["database_role"],
                        initial_state_sha256,
                    ),
                )
                db.commit()
            self._open_observer_run_anchor(
                run_id=run_id,
                watermark=watermark,
                initial_state_sha256=initial_state_sha256,
            )
        return {
            "run_id": run_id,
            "status": "active",
            "state_before": deepcopy(before),
            "audit_watermark": watermark,
            "observer_id": self.observer_id,
        }

    def begin_call(
        self,
        *,
        run_id: str,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        run_id = _required_string(run_id, "run_id", 64)
        call_id = _required_string(call_id, "call_id", 256)
        tool = _required_string(tool, "tool", 256)
        if not isinstance(arguments, dict):
            raise ObserverValidationError("arguments must be an object")

        # Reserve a durable slot before reading the potentially large snapshot
        # or retaining a copy of caller-controlled arguments. BEGIN IMMEDIATE
        # makes the global capacity decision atomic across processes sharing
        # this SQLite lifecycle database.
        with self._lock:
            with self._state_connect() as db:
                db.execute("BEGIN IMMEDIATE")
                run = db.execute(
                    "SELECT * FROM observer_runs WHERE run_id = ?", (run_id,)
                ).fetchone()
                if run is None:
                    db.rollback()
                    raise ObserverConflict("observer run must be opened before its first call")
                if run["status"] != "active":
                    db.rollback()
                    raise ObserverConflict("observer run is finalized; new calls are not accepted")
                self._assert_run_anchor(run)
                if self._is_run_finalized(run_id):
                    db.rollback()
                    raise ObserverConflict("PostgreSQL run-finalization fence rejects new calls")
                if int(run["pending_count"]) != 0 or any(
                    item["run_id"] == run_id for item in self._pending.values()
                ):
                    db.rollback()
                    raise ObserverConflict(
                        "concurrent or incomplete calls within one observer run are not supported"
                    )
                global_pending = int(
                    db.execute(
                        """
                        SELECT COALESCE(SUM(pending_count), 0) AS pending_total
                          FROM observer_runs
                         WHERE status = 'active'
                        """
                    ).fetchone()["pending_total"]
                )
                if global_pending >= self.max_pending_checkpoints:
                    db.rollback()
                    raise ObserverConflict(
                        "observer checkpoint capacity reached; incomplete checkpoints must be reconciled "
                        "before admitting another call"
                    )
                expected_watermark = int(run["last_audit_watermark"])
                expected_database = run["database_name"]
                expected_role = run["database_role"]
                db.execute(
                    """
                    UPDATE observer_runs
                       SET pending_count = 1, pending_call_id = ?
                     WHERE run_id = ? AND status = 'active' AND pending_count = 0
                    """,
                    (call_id, run_id),
                )
                if db.execute("SELECT changes()").fetchone()[0] != 1:
                    db.rollback()
                    raise ObserverConflict("observer checkpoint slot could not be reserved")
                db.commit()

            try:
                # Snapshot work and argument copying happen only after the
                # durable slot is reserved, so rejected calls do not fan out
                # expensive retained state or concurrent snapshot reads.
                before, watermark, _, identity = self._read_snapshot_and_audit()
                if int(watermark) != expected_watermark:
                    raise ObserverValidationError(
                        "unobserved in-scope writes occurred since the prior run checkpoint"
                    )
                if (
                    identity["database"] != expected_database
                    or identity["database_role"] != expected_role
                ):
                    raise ObserverValidationError(
                        "database identity or role changed during the observer run"
                    )

                checkpoint_id = secrets.token_urlsafe(32)
                pending = {
                    "run_id": run_id,
                    "call_id": call_id,
                    "tool": tool,
                    "arguments": deepcopy(arguments),
                    "state_before": before,
                    "audit_watermark": watermark,
                    "database": identity["database"],
                    "database_role": identity["database_role"],
                }
                with self._state_connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    current = db.execute(
                        "SELECT status, pending_count, pending_call_id FROM observer_runs WHERE run_id = ?",
                        (run_id,),
                    ).fetchone()
                    if (
                        current is None
                        or current["status"] != "active"
                        or int(current["pending_count"]) != 1
                        or current["pending_call_id"] != call_id
                    ):
                        db.rollback()
                        raise ObserverConflict(
                            "observer run state changed while preparing the checkpoint"
                        )
                    db.commit()
                self._reserve_observer_call_anchor(
                    run_id=run_id,
                    call_id=call_id,
                    call_count=int(run["call_count"]),
                    watermark=expected_watermark,
                )
                self._pending[checkpoint_id] = pending
            except BaseException:
                # No checkpoint token has been returned to the caller, so a
                # snapshot/preparation failure can safely release its slot.
                # If SQLite itself is unavailable, leave the durable count in
                # place: stale capacity is safer than silently reopening it.
                try:
                    with self._state_connect() as db:
                        db.execute("BEGIN IMMEDIATE")
                        db.execute(
                            """
                            UPDATE observer_runs
                               SET pending_count = 0, pending_call_id = NULL
                             WHERE run_id = ? AND status = 'active' AND pending_count = 1
                            """,
                            (run_id,),
                        )
                        db.commit()
                except Exception:
                    pass
                raise

        return {
            "checkpoint_id": checkpoint_id,
            "state_before": deepcopy(before),
            "audit_watermark": watermark,
            "observer_id": self.observer_id,
        }

    def complete_call(
        self,
        *,
        checkpoint_id: str,
        call_event: dict[str, Any],
        result_event: dict[str, Any],
    ) -> dict[str, Any]:
        checkpoint_id = _required_string(checkpoint_id, "checkpoint_id", 256)
        if not isinstance(call_event, dict) or not isinstance(result_event, dict):
            raise ObserverValidationError("call_event and result_event must be objects")
        with self._lock:
            pending = self._pending.get(checkpoint_id)
            if pending is None:
                raise ObserverConflict("unknown or already consumed observer checkpoint")
            with self._state_connect() as db:
                local_run = db.execute(
                    "SELECT * FROM observer_runs WHERE run_id = ?",
                    (pending["run_id"],),
                ).fetchone()
            if local_run is None:
                raise ObserverConflict("observer run state is missing for this checkpoint")
            self._assert_run_anchor(local_run)
            if (
                call_event.get("call_id") != pending["call_id"]
                or call_event.get("tool") != pending["tool"]
                or call_event.get("arguments") != pending["arguments"]
                or call_event.get("state_before") != pending["state_before"]
            ):
                raise ObserverValidationError("call_event does not match the observer checkpoint")
            if not isinstance(result_event.get("ok"), bool) or not isinstance(result_event.get("result"), dict):
                raise ObserverValidationError("result_event must contain boolean ok and object result")

            after, watermark_after, audit_rows, identity = self._read_snapshot_and_audit(
                pending["audit_watermark"]
            )
            if (
                identity["database"] != pending["database"]
                or identity["database_role"] != pending["database_role"]
            ):
                raise ObserverValidationError("database identity or role changed during observation")
            unexpected = [
                row for row in audit_rows
                if row["run_id"] != pending["run_id"] or row["call_id"] != pending["call_id"]
            ]
            if unexpected:
                raise ObserverValidationError(
                    "unrelated writes occurred during the observed call; coverage is ambiguous"
                )
            actual_effects = _canonical_effects(pending["state_before"], after)
            audited_effects = _audit_effects(audit_rows)
            if actual_effects != audited_effects:
                raise ObserverValidationError(
                    "authoritative order state delta does not match trigger-maintained audit records"
                )
            _validate_authoritative_tool_result(
                tool=pending["tool"],
                arguments=pending["arguments"],
                result_event=result_event,
                state_before=pending["state_before"],
                state_after=after,
                effects=actual_effects,
            )

            coverage = {
                "complete": True,
                "source": "postgresql.public.ghostcap_effect_audit",
                "scope": "public.orders.*",
                "state_path": "orders",
                "database": pending["database"],
                "observer_database_role": pending["database_role"],
                "audit_watermark_before": pending["audit_watermark"],
                "audit_watermark_after": watermark_after,
                "audit_row_ids": [int(row["id"]) for row in audit_rows],
                "audit_commit_orders": [int(row["commit_order"]) for row in audit_rows],
                "audit_transaction_ids": sorted({int(row["txid"]) for row in audit_rows}),
                "snapshot_method": "repeatable_read_read_only",
                "audit_reconciled_to_authoritative_state": True,
            }
            observer_call_event = dict(call_event)
            observer_call_event["state_before"] = deepcopy(pending["state_before"])
            receipt = create_effect_observer_receipt(
                self.private_key_pem,
                observer_id=self.observer_id,
                key_id=self.key_id,
                run_id=pending["run_id"],
                call_event=observer_call_event,
                result_event=result_event,
                effects=actual_effects,
                coverage=coverage,
                state_after=after,
                signer=self.signer.sign if self.signer is not None else None,
            )
            with self._state_connect() as db:
                db.execute("BEGIN IMMEDIATE")
                run = db.execute(
                    "SELECT status, last_audit_watermark, call_count, pending_count, pending_call_id FROM observer_runs WHERE run_id = ?",
                    (pending["run_id"],),
                ).fetchone()
                if (
                    run is None
                    or run["status"] != "active"
                    or int(run["last_audit_watermark"]) != int(pending["audit_watermark"])
                    or int(run["pending_count"]) != 1
                    or run["pending_call_id"] != pending["call_id"]
                ):
                    db.rollback()
                    raise ObserverConflict("observer run state changed while completing the call")
                db.execute(
                    """
                    UPDATE observer_runs
                       SET last_audit_watermark = ?, call_count = call_count + 1,
                           pending_count = 0, pending_call_id = NULL
                     WHERE run_id = ? AND status = 'active' AND pending_count = 1
                       AND pending_call_id = ?
                    """,
                    (watermark_after, pending["run_id"], pending["call_id"]),
                )
                db.commit()
            self._complete_observer_call_anchor(
                run_id=pending["run_id"],
                call_id=pending["call_id"],
                expected_call_count=int(run["call_count"]),
                expected_watermark=int(pending["audit_watermark"]),
                new_watermark=int(watermark_after),
            )
            del self._pending[checkpoint_id]
        return {
            "receipt": receipt,
            "effects": actual_effects,
            "state_after": after,
            "coverage": coverage,
        }



    def finalize_run(self, *, run_id: str, trace_sha256: str) -> dict[str, Any]:
        """Atomically fence same-run writes and sign the authoritative run-end snapshot."""
        run_id = _required_string(run_id, "run_id", 64)
        trace_sha256 = _required_string(trace_sha256, "trace_sha256", 64)
        if not re.fullmatch(r"[0-9a-f]{64}", trace_sha256):
            raise ObserverValidationError("trace_sha256 must be a lowercase SHA-256 digest")

        with self._lock:
            # Hold SQLite's write reservation while acquiring the database fence.
            # This serializes finalization against begin_call even across observer
            # processes sharing the same durable lifecycle database.
            with self._state_connect() as db:
                db.execute("BEGIN IMMEDIATE")
                run = db.execute(
                    "SELECT * FROM observer_runs WHERE run_id = ?", (run_id,)
                ).fetchone()
                if run is None:
                    db.rollback()
                    raise ObserverConflict("observer run has not been opened")
                self._assert_run_anchor(run, allow_finalized_replay=True)
                if run["status"] == "finalized":
                    if run["trace_sha256"] != trace_sha256:
                        db.rollback()
                        raise ObserverConflict(
                            "observer run was finalized against a different capture trace"
                        )
                    result = {
                        "run_id": run_id,
                        "receipt": json.loads(run["receipt_json"]),
                        "state_snapshot": json.loads(run["state_snapshot_json"]),
                        "status": "finalized",
                    }
                    db.commit()
                    return result
                if int(run["pending_count"]) != 0 or any(
                    item["run_id"] == run_id for item in self._pending.values()
                ):
                    db.rollback()
                    raise ObserverConflict(
                        "observer run has an incomplete tool-call checkpoint"
                    )

                # The database function takes the same singleton clock-row lock
                # as the write trigger. Existing writes must commit first (and
                # advance the watermark); delayed writes for this run are rejected
                # by the trigger after the durable finalization marker is committed.
                final = self._finalize_postgres_snapshot(
                    run_id=run_id,
                    trace_sha256=trace_sha256,
                    expected_watermark=int(run["last_audit_watermark"]),
                    observed_call_count=int(run["call_count"]),
                )
                identity = {
                    "database": str(final["database_name"]),
                    "database_role": str(final["database_role"]),
                }
                if (
                    identity["database"] != run["database_name"]
                    or identity["database_role"] != run["database_role"]
                ):
                    db.rollback()
                    raise ObserverValidationError(
                        "database identity or role changed before run finalization"
                    )
                snapshot = final["state_snapshot"]
                if not isinstance(snapshot, dict):
                    db.rollback()
                    raise ObserverValidationError(
                        "PostgreSQL finalization fence returned an invalid state snapshot"
                    )
                watermark = int(final["audit_watermark"])
                observed_call_count = int(final["observed_call_count"])
                finalized_at_value = final["finalized_at"]
                finalized_at = (
                    finalized_at_value.isoformat(timespec="microseconds")
                    if hasattr(finalized_at_value, "isoformat")
                    else _required_string(str(finalized_at_value), "finalized_at", 128)
                )

                coverage = {
                    "complete": True,
                    "source": "postgresql.public.ghostcap_effect_audit",
                    "scope": "public.orders.*",
                    "state_path": "orders",
                    "database": identity["database"],
                    "observer_database_role": identity["database_role"],
                    "audit_watermark_before": int(run["last_audit_watermark"]),
                    "audit_watermark_after": watermark,
                    "audit_row_ids": [],
                    "snapshot_method": "postgresql_atomic_audit_clock_fence",
                    "snapshot_boundary": "observer_run_finalization",
                    "observed_call_count": observed_call_count,
                    "all_calls_completed": True,
                    "no_unobserved_audit_rows_since_last_call": True,
                    "same_run_writes_after_finalization_rejected": True,
                }
                receipt = create_run_finalization_receipt(
                    self.private_key_pem,
                    observer_id=self.observer_id,
                    key_id=self.key_id,
                    run_id=run_id,
                    trace_sha256_value=trace_sha256,
                    state_snapshot=snapshot,
                    coverage=coverage,
                    finalized_at=finalized_at,
                    signer=self.signer.sign if self.signer is not None else None,
                )
                db.execute(
                    """
                    UPDATE observer_runs
                       SET status = 'finalized', trace_sha256 = ?,
                           call_count = ?, receipt_json = ?, state_snapshot_json = ?
                     WHERE run_id = ? AND status = 'active'
                    """,
                    (
                        trace_sha256,
                        observed_call_count,
                        json.dumps(receipt, sort_keys=True, separators=(",", ":"), allow_nan=False),
                        json.dumps(snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False),
                        run_id,
                    ),
                )
                db.commit()
                return {
                    "run_id": run_id,
                    "receipt": receipt,
                    "state_snapshot": snapshot,
                    "status": "finalized",
                }


def create_app(
    observer: PostgresEffectObserver,
    *,
    bearer_token: str,
):
    """Create the internal FastAPI service; the DB identity stays read-only."""
    try:
        from fastapi import FastAPI, Header, HTTPException
    except ImportError as exc:
        raise RuntimeError("PostgreSQL observer HTTP service requires FastAPI") from exc

    if not isinstance(bearer_token, str) or len(bearer_token) < 32:
        raise ValueError("observer bearer token must contain at least 32 characters")
    app = FastAPI(title="GHOSTCAP PostgreSQL Effect Observer", version="0.1.0")

    def authenticate(authorization: str | None) -> None:
        expected = "Bearer " + bearer_token
        if not isinstance(authorization, str) or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="unauthorized")

    def translate_error(exc: Exception) -> None:
        if isinstance(exc, ObserverConflict):
            raise HTTPException(status_code=409, detail=str(exc))
        if isinstance(exc, ObserverValidationError):
            raise HTTPException(status_code=422, detail=str(exc))
        raise HTTPException(status_code=500, detail="observer service internal error")

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "service": "ghostcap-postgres-observer"}

    @app.post("/v1/runs/begin")
    def begin_run(body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            return observer.begin_run(run_id=body.get("run_id"))
        except ObserverError as exc:
            translate_error(exc)

    @app.post("/v1/runs/finalize")
    def finalize_run(body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            return observer.finalize_run(
                run_id=body.get("run_id"),
                trace_sha256=body.get("trace_sha256"),
            )
        except ObserverError as exc:
            translate_error(exc)

    @app.post("/v1/calls/begin")
    def begin_call(body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            return observer.begin_call(
                run_id=body.get("run_id"),
                call_id=body.get("call_id"),
                tool=body.get("tool"),
                arguments=body.get("arguments"),
            )
        except ObserverError as exc:
            translate_error(exc)

    @app.post("/v1/calls/complete")
    def complete_call(body: dict[str, Any], authorization: str | None = Header(default=None)):
        authenticate(authorization)
        try:
            return observer.complete_call(
                checkpoint_id=body.get("checkpoint_id"),
                call_event=body.get("call_event"),
                result_event=body.get("result_event"),
            )
        except ObserverError as exc:
            translate_error(exc)

    return app


class PostgresObserverClient:
    """Small stdlib HTTP client for the separately deployed observer service."""

    capabilities = AdapterCapabilities(
        adapter_id="postgresql.orders",
        adapter_version="0.1.0",
        source_kind="database",
        source_system="PostgreSQL",
        effect_scopes=("public.orders.*",),
        evidence_modes=("before_after_snapshot", "transactional_audit_log"),
        consistency_model="postgresql_transactional_audit_clock_and_finalization_fence",
        supports_per_call_observation=True,
        supports_run_finalization=True,
        supports_negative_effect_assertions=True,
        supports_replay_protection=True,
        completeness_basis=(
            "trigger-maintained audit rows and a transaction-serialized audit-clock watermark",
            "run finalization takes the same database lock and persists a durable run marker",
            "authoritative before/after state is reconciled only inside public.orders.*",
        ),
        limitations=(
            "coverage is limited to public.orders.* and the installed observer schema",
            "database owners, trigger administrators and privileged out-of-scope writers remain trusted",
            "this adapter does not observe payment-provider, email, queue or cloud side effects",
        ),
    )

    def __init__(self, base_url: str, bearer_token: str, *, timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.bearer_token = _required_string(bearer_token, "bearer_token", 4096)
        if len(self.bearer_token) < 32:
            raise ValueError("observer bearer token must contain at least 32 characters")
        self.timeout = timeout

    def _request(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": "Bearer " + self.bearer_token,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            detail = exc.read(2048).decode("utf-8", errors="replace")
            raise ObserverError(f"observer service returned HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ObserverError(f"observer service request failed: {exc}") from exc
        if len(raw) > 2 * 1024 * 1024:
            raise ObserverError("observer service response exceeds the 2 MiB limit")
        try:
            result = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ObserverError("observer service returned invalid JSON") from exc
        if not isinstance(result, dict):
            raise ObserverError("observer service response must be an object")
        return result

    def begin_run(self, *, run_id: str) -> dict[str, Any]:
        return self._request("/v1/runs/begin", {"run_id": run_id})

    def finalize_run(self, *, run_id: str, trace_sha256: str) -> dict[str, Any]:
        return self._request(
            "/v1/runs/finalize",
            {"run_id": run_id, "trace_sha256": trace_sha256},
        )

    def begin_call(
        self,
        *,
        run_id: str,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        return self._request(
            "/v1/calls/begin",
            {
                "run_id": run_id,
                "call_id": call_id,
                "tool": tool,
                "arguments": arguments,
            },
        )

    def complete_call(
        self,
        *,
        checkpoint_id: str,
        call_event: dict[str, Any],
        result_event: dict[str, Any],
    ) -> dict[str, Any]:
        return self._request(
            "/v1/calls/complete",
            {
                "checkpoint_id": checkpoint_id,
                "call_event": call_event,
                "result_event": result_event,
            },
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the separate read-only PostgreSQL effect observer.")
    parser.add_argument("--private-key-file", type=Path, default=os.getenv("GHOSTCAP_OBSERVER_PRIVATE_KEY_FILE"))
    parser.add_argument("--key-id", default=os.getenv("GHOSTCAP_OBSERVER_KEY_ID"))
    parser.add_argument("--observer-id", default=os.getenv("GHOSTCAP_OBSERVER_ID", "postgres-orders-observer"))
    parser.add_argument("--database-url", default=os.getenv("GHOSTCAP_OBSERVER_DATABASE_URL"))
    parser.add_argument(
        "--state-database",
        type=Path,
        default=os.getenv("GHOSTCAP_OBSERVER_STATE_DB", "var/ghostcap-observer-state.sqlite3"),
    )
    parser.add_argument(
        "--state-instance-id",
        default=os.getenv("GHOSTCAP_OBSERVER_STATE_INSTANCE_ID"),
        help="stable ID for the SQLite state file; defaults to a hash of its absolute path",
    )
    parser.add_argument(
        "--max-pending-checkpoints",
        type=int,
        default=os.getenv("GHOSTCAP_OBSERVER_MAX_PENDING_CHECKPOINTS", "64"),
        help="durable global cap for unfinished observer checkpoints (1-4096; default: 64)",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--allow-remote-bind", action="store_true")
    args = parser.parse_args(argv)

    token = os.getenv("GHOSTCAP_OBSERVER_BEARER_TOKEN")
    signer_url = os.getenv("GHOSTCAP_OBSERVER_SIGNER_URL")
    signer_token = os.getenv("GHOSTCAP_OBSERVER_SIGNER_TOKEN")
    signer_auth_mode = os.getenv("GHOSTCAP_OBSERVER_SIGNER_AUTH_MODE", "bearer")
    signer_oidc_audience = os.getenv("GHOSTCAP_OBSERVER_SIGNER_OIDC_AUDIENCE")
    oidc_request_url = os.getenv("ACTIONS_ID_TOKEN_REQUEST_URL")
    oidc_request_token = os.getenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if args.key_id is None or args.database_url is None:
        parser.error("set GHOSTCAP_OBSERVER_KEY_ID and GHOSTCAP_OBSERVER_DATABASE_URL")
    if (args.private_key_file is None) == (signer_url is None):
        parser.error("configure exactly one of GHOSTCAP_OBSERVER_PRIVATE_KEY_FILE or GHOSTCAP_OBSERVER_SIGNER_URL")
    if signer_url is not None and signer_auth_mode not in {"bearer", "github_oidc"}:
        parser.error("GHOSTCAP_OBSERVER_SIGNER_AUTH_MODE must be bearer or github_oidc")
    if signer_url is not None and signer_auth_mode == "bearer" and (
        signer_token is None or len(signer_token) < 32
    ):
        parser.error("GHOSTCAP_OBSERVER_SIGNER_TOKEN must contain at least 32 characters when using bearer auth")
    if signer_url is not None and signer_auth_mode == "github_oidc" and not all(
        (signer_oidc_audience, oidc_request_url, oidc_request_token)
    ):
        parser.error("GitHub OIDC signer mode requires audience and GitHub Actions OIDC request metadata")
    if token is None or len(token) < 32:
        parser.error("GHOSTCAP_OBSERVER_BEARER_TOKEN must contain at least 32 characters")
    if args.host not in {"127.0.0.1", "::1", "localhost"} and not args.allow_remote_bind:
        parser.error("remote bind requires --allow-remote-bind behind a TLS/mTLS reverse proxy")

    try:
        from uvicorn import run
        signer = None
        private_key = None
        if signer_url is not None:
            signer = RemoteEd25519SignerClient(
                signer_url,
                signer_token if signer_auth_mode == "bearer" else None,
                key_id=args.key_id,
                observer_id=args.observer_id,
                oidc_audience=signer_oidc_audience if signer_auth_mode == "github_oidc" else None,
                oidc_request_url=oidc_request_url if signer_auth_mode == "github_oidc" else None,
                oidc_request_token=oidc_request_token if signer_auth_mode == "github_oidc" else None,
            )
            signer.health()
        else:
            private_key = _load_private_key(args.private_key_file)
        observer = PostgresEffectObserver(
            args.database_url,
            private_key_pem=private_key,
            key_id=args.key_id,
            observer_id=args.observer_id,
            state_database_path=args.state_database,
            max_pending_checkpoints=args.max_pending_checkpoints,
            state_instance_id=args.state_instance_id,
            signer=signer,
        )
        app = create_app(observer, bearer_token=token)
    except (RuntimeError, ObserverError, ValueError) as exc:
        print(f"ghostcap-postgres-observer: {exc}", file=sys.stderr)
        return 2
    run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
