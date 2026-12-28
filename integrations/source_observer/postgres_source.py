"""PostgreSQL source fixture for the GHOSTCAP pgoutput WAL observer.

The fixture provisions a database-wide logical publication, two separate roles,
and an application transaction that records a call-context marker atomically
with business-row DML. Effects are decoded from pgoutput WAL messages, never
from the application context or producer effects annotation.
"""
from __future__ import annotations

import base64
import json
import re
import uuid
from dataclasses import dataclass
from typing import Any

from ghostcap_v06.source_effect_attestation_v10 import (
    canonical_bytes,
    canonical_sha256,
    source_dispatch_sha256,
)

SCHEMA_VERSION = "1.3.0"
SOURCE_SYSTEM_PREFIX = "ghostcap-postgres-pgoutput:"
DEFAULT_ORDER_ID = "ORD-001"
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,47}$")
EXPECTED_SOURCE_TABLES = (
    "ghostcap_call_context",
    "ghostcap_source_meta",
    "orders",
)


class PostgresSourceError(RuntimeError):
    """Raised when PostgreSQL source setup or observation is incomplete."""


@dataclass(frozen=True)
class PostgresSourceConfig:
    schema: str
    publication_name: str
    app_role: str
    observer_role: str
    app_dsn: str
    observer_dsn: str
    source_system_id: str


def _identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase PostgreSQL identifier")
    return value


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _b64_text(value: str) -> str:
    return _b64(value.encode("utf-8"))


def canonical_json(value: Any) -> bytes:
    return canonical_bytes(value)


def postgres_scope_manifest(schema: str, database_name: str) -> dict[str, Any]:
    """Return the exact, pinned publication and row-image coverage contract."""
    schema = _identifier(schema, "schema")
    return {
        "schema_version": SCHEMA_VERSION,
        "source_system": "postgresql-pgoutput-logical-wal-reference",
        "database": database_name,
        "schema": schema,
        "publication_scope": "FOR ALL TABLES in the database",
        "published_operations": ["INSERT", "UPDATE", "DELETE", "TRUNCATE"],
        "published_tables": [
            f"{schema}.{name}" for name in EXPECTED_SOURCE_TABLES
        ],
        "publication_inventory_policy": (
            "the observer verifies the exact complete pg_publication_tables "
            "inventory before and after every observation; any extra/missing "
            "table, column filter or row filter rejects the receipt"
        ),
        "business_tables": {
            f"{schema}.orders": {
                "primary_key": "id_b64",
                "row_image": "row_b64",
                "operations": ["INSERT", "UPDATE", "DELETE"],
                "replica_identity": "FULL",
                "observation": "committed PostgreSQL pgoutput WAL messages",
            }
        },
        "correlation_table": f"{schema}.ghostcap_call_context",
        "correlation": (
            "exactly one INSERT in the same committed XID as all business DML"
        ),
        "source_metadata_table": f"{schema}.ghostcap_source_meta",
        "decoder": {
            "protocol": "pgoutput",
            "protocol_version": 1,
            "wire_format": "binary message payloads decoded locally",
            "vendored_decoder_commit": (
                "cba667544cdc804ef48b4d04460436e6515242b3"
            ),
        },
        "transaction_policy": (
            "one committed XID per source call; no transaction streaming, "
            "prepared transactions, or ambiguous concurrent commits"
        ),
        "coverage_limit": (
            "one PostgreSQL database with the exact pinned table inventory; "
            "DDL and effects outside this database are not observed"
        ),
    }


def postgres_scope_manifest_sha256(schema: str, database_name: str) -> str:
    return canonical_sha256(postgres_scope_manifest(schema, database_name))


def _validate_dispatch(dispatch: dict[str, Any]) -> None:
    required = (
        "run_id", "run_nonce", "call_id", "tool", "arguments",
        "model_request_id", "model_turn_index",
    )
    if not isinstance(dispatch, dict) or any(field not in dispatch for field in required):
        raise ValueError("dispatch is missing required source correlation fields")
    if not all(isinstance(dispatch[field], str) and dispatch[field] for field in (
        "run_id", "run_nonce", "call_id", "tool", "model_request_id",
    )):
        raise ValueError("dispatch identity fields must be non-empty strings")
    if len(dispatch["run_nonce"]) < 32:
        raise ValueError("dispatch.run_nonce must contain at least 32 characters")
    if not isinstance(dispatch["arguments"], dict):
        raise ValueError("dispatch.arguments must be an object")
    if (
        isinstance(dispatch["model_turn_index"], bool)
        or not isinstance(dispatch["model_turn_index"], int)
        or dispatch["model_turn_index"] < 0
    ):
        raise ValueError("dispatch.model_turn_index must be a non-negative integer")


def provision_postgres_source(
    admin_dsn: str,
    *,
    schema: str,
    app_role: str,
    observer_role: str,
    app_password: str,
    observer_password: str,
    source_system_id: str | None = None,
) -> PostgresSourceConfig:
    """Provision a disposable reference source using a database administrator.

    The reference requires an administrator/superuser because it creates a
    database-wide FOR ALL TABLES publication. The observer itself remains a
    separate non-superuser REPLICATION role with no direct business-table
    privileges. The app role cannot perform DDL or alter the publication.
    """
    try:
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
    except ImportError as exc:  # pragma: no cover - environment-specific
        raise PostgresSourceError(
            "install requirements-postgres-source-observer.txt first"
        ) from exc

    schema = _identifier(schema, "schema")
    app_role = _identifier(app_role, "app_role")
    observer_role = _identifier(observer_role, "observer_role")
    publication_name = _identifier(f"{schema[:35]}_pub", "publication_name")
    if len(schema) + len(app_role) + len(observer_role) < 1:
        raise ValueError("schema and role names are required")
    if app_role == observer_role:
        raise ValueError("application and observer roles must be different")
    if not app_password or not observer_password or app_password == observer_password:
        raise ValueError("use distinct, non-empty application and observer passwords")

    source_id = source_system_id or SOURCE_SYSTEM_PREFIX + uuid.uuid4().hex
    if not isinstance(source_id, str) or not source_id.startswith(SOURCE_SYSTEM_PREFIX):
        raise ValueError("source_system_id must use the GHOSTCAP PostgreSQL source prefix")

    try:
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            wal_level = connection.execute("SHOW wal_level").fetchone()[0]
            if wal_level != "logical":
                raise PostgresSourceError(
                    f"PostgreSQL wal_level must be logical, received {wal_level!r}"
                )
            max_slots = int(connection.execute(
                "SHOW max_replication_slots"
            ).fetchone()[0])
            if max_slots < 1:
                raise PostgresSourceError("max_replication_slots must be at least 1")

            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(app_role), sql.Literal(app_password))
            )
            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE REPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(observer_role), sql.Literal(observer_password))
            )

            connection.execute(
                sql.SQL("CREATE SCHEMA {} AUTHORIZATION CURRENT_USER").format(
                    sql.Identifier(schema)
                )
            )
            connection.execute(
                sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(
                    sql.Identifier(schema)
                )
            )
            connection.execute(
                sql.SQL(
                    "CREATE TABLE {}.ghostcap_source_meta "
                    "(key text PRIMARY KEY, value text NOT NULL)"
                ).format(sql.Identifier(schema))
            )
            connection.execute(
                sql.SQL(
                    "CREATE TABLE {}.orders ("
                    "id_b64 text PRIMARY KEY, row_b64 text NOT NULL)"
                ).format(sql.Identifier(schema))
            )
            connection.execute(
                sql.SQL(
                    "CREATE TABLE {}.ghostcap_call_context ("
                    "call_id_b64 text PRIMARY KEY, context_b64 text NOT NULL)"
                ).format(sql.Identifier(schema))
            )
            connection.execute(
                sql.SQL("ALTER TABLE {}.orders REPLICA IDENTITY FULL").format(
                    sql.Identifier(schema)
                )
            )
            connection.execute(
                sql.SQL(
                    "ALTER TABLE {}.ghostcap_call_context REPLICA IDENTITY FULL"
                ).format(sql.Identifier(schema))
            )
            connection.execute(
                sql.SQL(
                    "INSERT INTO {}.ghostcap_source_meta(key, value) "
                    "VALUES ('schema_version', %s), "
                    "('source_system_id', %s), ('publication_name', %s), "
                    "('app_role', %s)"
                ).format(sql.Identifier(schema)),
                (SCHEMA_VERSION, source_id, publication_name, app_role),
            )
            seed = {
                "id": DEFAULT_ORDER_ID,
                "status": "paid",
                "amount_minor": 5000,
                "currency": "USD",
            }
            connection.execute(
                sql.SQL(
                    "INSERT INTO {}.orders(id_b64, row_b64) VALUES (%s, %s)"
                ).format(sql.Identifier(schema)),
                (_b64_text(DEFAULT_ORDER_ID), _b64(canonical_json(seed))),
            )

            # A database-wide publication is intentionally used here: the
            # observer rejects any DML on a relation outside the pinned scope.
            connection.execute(
                sql.SQL(
                    "CREATE PUBLICATION {} FOR ALL TABLES "
                    "WITH (publish = 'insert, update, delete, truncate')"
                ).format(sql.Identifier(publication_name))
            )

            connection.execute(
                sql.SQL("GRANT USAGE ON SCHEMA {} TO {}, {}").format(
                    sql.Identifier(schema),
                    sql.Identifier(app_role),
                    sql.Identifier(observer_role),
                )
            )
            connection.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON {}.orders TO {}"
                ).format(sql.Identifier(schema), sql.Identifier(app_role))
            )
            connection.execute(
                sql.SQL("GRANT INSERT ON {}.ghostcap_call_context TO {}").format(
                    sql.Identifier(schema), sql.Identifier(app_role)
                )
            )
            connection.execute(
                sql.SQL(
                    "GRANT SELECT ON {}.ghostcap_source_meta TO {}"
                ).format(sql.Identifier(schema), sql.Identifier(observer_role))
            )
            app_dsn = make_conninfo(
                admin_dsn, user=app_role, password=app_password
            )
            observer_dsn = make_conninfo(
                admin_dsn, user=observer_role, password=observer_password
            )
    except PostgresSourceError:
        raise
    except Exception as exc:
        raise PostgresSourceError(
            f"unable to provision PostgreSQL source: {type(exc).__name__}: {exc}"
        ) from exc

    return PostgresSourceConfig(
        schema=schema,
        publication_name=publication_name,
        app_role=app_role,
        observer_role=observer_role,
        app_dsn=app_dsn,
        observer_dsn=observer_dsn,
        source_system_id=source_id,
    )


def drop_postgres_source(admin_dsn: str, config: PostgresSourceConfig) -> None:
    """Remove a disposable test publication, schema and dedicated roles."""
    try:
        import psycopg
        from psycopg import sql
        with psycopg.connect(admin_dsn, autocommit=True) as connection:
            connection.execute(
                sql.SQL("DROP PUBLICATION IF EXISTS {}").format(
                    sql.Identifier(_identifier(config.publication_name, "publication_name"))
                )
            )
            connection.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(_identifier(config.schema, "schema"))
                )
            )
            connection.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(
                    sql.Identifier(_identifier(config.app_role, "app_role"))
                )
            )
            connection.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(
                    sql.Identifier(_identifier(config.observer_role, "observer_role"))
                )
            )
    except Exception as exc:
        raise PostgresSourceError(
            f"unable to clean up PostgreSQL source: {type(exc).__name__}: {exc}"
        ) from exc


class PostgresSourceTransaction:
    """One app-role transaction that commits business rows and call marker."""

    def __init__(
        self, app_dsn: str, schema: str, dispatch: dict[str, Any]
    ) -> None:
        _validate_dispatch(dispatch)
        self.app_dsn = app_dsn
        self.schema = _identifier(schema, "schema")
        self.dispatch = json.loads(canonical_json(dispatch))
        self.connection = None
        self.completed = False
        self._entered = False

    def __enter__(self) -> "PostgresSourceTransaction":
        try:
            import psycopg
            self.connection = psycopg.connect(self.app_dsn)
            self._entered = True
            return self
        except Exception as exc:
            raise PostgresSourceError(
                f"unable to open application source connection: {type(exc).__name__}"
            ) from exc

    def upsert_order(self, order_id: str, row: dict[str, Any]) -> None:
        """Insert/update an order; full row images are available from pgoutput."""
        if not self._entered or self.connection is None:
            raise PostgresSourceError("source transaction is not open")
        if not isinstance(order_id, str) or not order_id or "." in order_id:
            raise ValueError("order_id must be a non-empty path-safe string")
        if not isinstance(row, dict) or row.get("id") != order_id:
            raise ValueError("order row must be an object whose id matches order_id")
        encoded_row = _b64(canonical_json(row))
        self.connection.execute(
            f'INSERT INTO "{self.schema}".orders(id_b64, row_b64) VALUES (%s, %s) '
            "ON CONFLICT(id_b64) DO UPDATE SET row_b64 = EXCLUDED.row_b64",
            (_b64_text(order_id), encoded_row),
        )

    def delete_order(self, order_id: str) -> None:
        if not self._entered or self.connection is None:
            raise PostgresSourceError("source transaction is not open")
        if not isinstance(order_id, str) or not order_id or "." in order_id:
            raise ValueError("order_id must be a non-empty path-safe string")
        self.connection.execute(
            f'DELETE FROM "{self.schema}".orders WHERE id_b64 = %s',
            (_b64_text(order_id),),
        )

    def complete(self, tool_result: dict[str, Any]) -> None:
        """Insert the call binding in the same transaction as business DML."""
        if not self._entered or self.connection is None:
            raise PostgresSourceError("source transaction is not open")
        if self.completed:
            raise PostgresSourceError("source transaction was already completed")
        if not isinstance(tool_result, dict):
            raise ValueError("tool_result must be an object")
        context = {
            "dispatch": self.dispatch,
            "dispatch_sha256": source_dispatch_sha256(self.dispatch),
            "tool_result": tool_result,
            "tool_result_sha256": canonical_sha256(tool_result),
        }
        self.connection.execute(
            f'INSERT INTO "{self.schema}".ghostcap_call_context '
            "(call_id_b64, context_b64) VALUES (%s, %s)",
            (
                _b64_text(self.dispatch["call_id"]),
                _b64(canonical_json(context)),
            ),
        )
        self.completed = True

    def __exit__(self, exc_type, exc, traceback) -> bool:
        connection = self.connection
        self.connection = None
        self._entered = False
        if connection is None:
            return False
        try:
            if exc_type is None and self.completed:
                connection.commit()
            else:
                connection.rollback()
        finally:
            connection.close()
        if exc_type is None and not self.completed:
            raise PostgresSourceError(
                "source transaction left without complete(tool_result); rolled back"
            )
        return False


def begin_postgres_source_transaction(
    app_dsn: str, schema: str, dispatch: dict[str, Any]
) -> PostgresSourceTransaction:
    return PostgresSourceTransaction(app_dsn, schema, dispatch)
