"""Separately administered PostgreSQL checkpoint anchor and receipt archive.

The evidence database must be provisioned by a distinct administrator and,
for production use, run on a separately administered PostgreSQL server.
The runtime writer can append archive/snapshot rows and CAS-update only the
anchor head; it cannot rewrite or delete historical evidence.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from ghostcap_v06.source_effect_attestation_v10 import canonical_sha256

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,47}$")


class EvidenceStoreError(RuntimeError):
    """The external evidence anchor/archive is unavailable or inconsistent."""


def _identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{label} must be a lowercase PostgreSQL identifier")
    return value


def checkpoint_payload_digest(payload: dict[str, Any]) -> str:
    """Hash checkpoint content without its self-referential digest field."""
    if not isinstance(payload, dict):
        raise TypeError("checkpoint payload must be an object")
    material = dict(payload)
    material.pop("checkpoint_digest", None)
    return canonical_sha256(material)


def stamp_checkpoint(
    payload: dict[str, Any],
    *,
    generation: int,
    previous_checkpoint_digest: str | None,
) -> dict[str, Any]:
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
        raise ValueError("checkpoint generation must be a non-negative integer")
    if generation == 0 and previous_checkpoint_digest is not None:
        raise ValueError("generation zero cannot have a previous checkpoint digest")
    if generation > 0 and (
        not isinstance(previous_checkpoint_digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", previous_checkpoint_digest)
    ):
        raise ValueError("nonzero generation requires a previous SHA-256 digest")
    result = dict(payload)
    result["checkpoint_generation"] = generation
    result["previous_checkpoint_digest"] = previous_checkpoint_digest
    result.pop("checkpoint_digest", None)
    result["checkpoint_digest"] = checkpoint_payload_digest(result)
    return result


def render_evidence_schema_sql(schema: str, writer_role: str) -> str:
    """Render one-time DDL/grants for an administrator to apply.

    The supplied writer role must not own the schema or any evidence table.
    """
    schema = _identifier(schema, "evidence schema")
    writer_role = _identifier(writer_role, "evidence writer role")
    qschema = '"' + schema + '"'
    qrole = '"' + writer_role + '"'
    return f"""
CREATE SCHEMA {qschema};
REVOKE ALL ON SCHEMA {qschema} FROM PUBLIC;
CREATE TABLE {qschema}.checkpoint_anchor_heads (
    source_system_id text PRIMARY KEY,
    database_name text NOT NULL,
    slot_name text NOT NULL UNIQUE,
    schema_name text NOT NULL,
    publication_name text NOT NULL,
    observer_id text NOT NULL,
    observer_version text NOT NULL,
    generation bigint NOT NULL CHECK (generation >= 0),
    checkpoint_digest text NOT NULL CHECK (checkpoint_digest ~ '^[0-9a-f]{{64}}$'),
    acknowledged_lsn text NOT NULL,
    watermark_lsn text NOT NULL,
    last_call_id text,
    receipt_digest text,
    leadership_epoch bigint NOT NULL DEFAULT 0 CHECK (leadership_epoch >= 0),
    leader_id text,
    updated_utc text NOT NULL
);
CREATE TABLE {qschema}.leadership_authorizations (
    source_system_id text PRIMARY KEY,
    leadership_epoch bigint NOT NULL CHECK (leadership_epoch > 0),
    leader_id text NOT NULL,
    token_sha256 text NOT NULL CHECK (token_sha256 ~ '^[0-9a-f]{{64}}
    source_system_id text NOT NULL,
    generation bigint NOT NULL CHECK (generation >= 0),
    previous_checkpoint_digest text,
    checkpoint_digest text NOT NULL CHECK (checkpoint_digest ~ '^[0-9a-f]{{64}}$'),
    checkpoint_payload jsonb NOT NULL,
    signature_b64 text NOT NULL,
    PRIMARY KEY (source_system_id, generation),
    UNIQUE (source_system_id, checkpoint_digest)
);
CREATE TABLE {qschema}.receipt_archive (
    source_system_id text NOT NULL,
    call_id text NOT NULL,
    dispatch_sha256 text NOT NULL,
    tool_result_sha256 text NOT NULL,
    receipt_sha256 text NOT NULL,
    commit_lsn text NOT NULL,
    watermark_lsn text NOT NULL,
    checkpoint_generation bigint NOT NULL CHECK (checkpoint_generation > 0),
    leadership_epoch bigint NOT NULL DEFAULT 0 CHECK (leadership_epoch >= 0),
    leader_id text,
    receipt_json jsonb NOT NULL,
    PRIMARY KEY (source_system_id, call_id),
    UNIQUE (source_system_id, receipt_sha256)
);
GRANT USAGE ON SCHEMA {qschema} TO {qrole};
GRANT SELECT, INSERT ON {qschema}.checkpoint_snapshots TO {qrole};
GRANT SELECT, INSERT ON {qschema}.receipt_archive TO {qrole};
GRANT SELECT, INSERT, UPDATE ON {qschema}.checkpoint_anchor_heads TO {qrole};
GRANT SELECT ON {qschema}.leadership_authorizations TO {qrole};
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON {qschema}.leadership_authorizations FROM {qrole};
REVOKE UPDATE, DELETE, TRUNCATE ON {qschema}.checkpoint_snapshots FROM {qrole};
REVOKE UPDATE, DELETE, TRUNCATE ON {qschema}.receipt_archive FROM {qrole};
REVOKE DELETE, TRUNCATE ON {qschema}.checkpoint_anchor_heads FROM {qrole};
"""


def _lsn_number(value: str) -> int:
    if not isinstance(value, str) or value.count("/") != 1:
        raise ValueError("WAL LSN is invalid")
    high, low = value.split("/", 1)
    if not high or not low or len(high) > 8 or len(low) > 8:
        raise ValueError("WAL LSN is invalid")
    try:
        parsed = (int(high, 16) << 32) | int(low, 16)
    except ValueError as exc:
        raise ValueError("WAL LSN is invalid") from exc
    if not 0 <= parsed < 1 << 64:
        raise ValueError("WAL LSN is invalid")
    return parsed


class PostgresEvidenceStore:
    """CAS anchor plus append-only snapshots/receipts on an external DB.

    The application database and evidence database must be separate trust
    domains in production. Same-server mode exists only for local/CI tests.
    """

    def __init__(
        self,
        dsn: str,
        schema: str = "ghostcap_evidence",
        *,
        allow_same_server_for_testing: bool = False,
    ) -> None:
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("evidence DSN must be a non-empty string")
        self.dsn = dsn
        self.schema = _identifier(schema, "evidence schema")
        self.allow_same_server_for_testing = bool(allow_same_server_for_testing)

    @staticmethod
    def _leadership_values(
        leadership_epoch: int | None,
        leader_id: str | None,
        leadership_token: str | None,
    ) -> tuple[int, str | None, str | None]:
        supplied = (
            leadership_epoch is not None,
            leader_id is not None,
            leadership_token is not None,
        )
        if not any(supplied):
            return 0, None, None
        if not all(supplied):
            raise EvidenceStoreError(
                "leadership epoch, leader ID and leadership token must be supplied together"
            )
        if (
            isinstance(leadership_epoch, bool)
            or not isinstance(leadership_epoch, int)
            or leadership_epoch < 1
        ):
            raise EvidenceStoreError("leadership epoch must be a positive integer")
        if not isinstance(leader_id, str) or not leader_id.strip() or len(leader_id) > 128:
            raise EvidenceStoreError(
                "leader ID must be a non-empty string of at most 128 characters"
            )
        if not isinstance(leadership_token, str) or len(leadership_token) < 32:
            raise EvidenceStoreError("leadership token must contain at least 32 characters")
        return (
            leadership_epoch,
            leader_id,
            hashlib.sha256(leadership_token.encode("utf-8")).hexdigest(),
        )

    def assert_leadership_authorized(
        self,
        *,
        source_system_id: str,
        leadership_epoch: int,
        leader_id: str,
        leadership_token: str,
    ) -> None:
        """Check the current control-plane grant using the evidence DB clock."""
        epoch, leader, token_hash = self._leadership_values(
            leadership_epoch, leader_id, leadership_token
        )
        try:
            with self._connect() as connection:
                row = connection.execute(
                    f'SELECT leadership_epoch, leader_id, token_sha256, '
                    f'(expires_at > clock_timestamp()) AS active '
                    f'FROM "{self.schema}".leadership_authorizations '
                    "WHERE source_system_id = %s",
                    (source_system_id,),
                ).fetchone()
                if row is None:
                    raise EvidenceStoreError(
                        "no leadership authorization exists for this source"
                    )
                if (
                    int(row[0]) != epoch
                    or row[1] != leader
                    or not hmac.compare_digest(str(row[2]), str(token_hash))
                    or not row[3]
                ):
                    raise EvidenceStoreError(
                        "leadership authorization is stale, expired or does not match this leader"
                    )
        except EvidenceStoreError:
            raise
        except Exception as exc:
            raise EvidenceStoreError(
                f"unable to verify leadership authorization: {type(exc).__name__}: {exc}"
            ) from exc

    def _lock_leadership_authorization(
        self,
        connection,
        *,
        source_system_id: str,
        leadership_epoch: int,
        leader_id: str,
        leadership_token: str,
    ) -> None:
        epoch, leader, token_hash = self._leadership_values(
            leadership_epoch, leader_id, leadership_token
        )
        row = connection.execute(
            f'SELECT leadership_epoch, leader_id, token_sha256, '
            f'(expires_at > clock_timestamp()) AS active '
            f'FROM "{self.schema}".leadership_authorizations '
            "WHERE source_system_id = %s FOR SHARE",
            (source_system_id,),
        ).fetchone()
        if row is None or (
            int(row[0]) != epoch
            or row[1] != leader
            or not hmac.compare_digest(str(row[2]), str(token_hash))
            or not row[3]
        ):
            raise EvidenceStoreError(
                "leadership authorization is stale, expired or does not match this leader"
            )

    def assert_separate_server(self, source_dsn: str) -> None:
        if self.allow_same_server_for_testing:
            return
        try:
            import psycopg
            with psycopg.connect(source_dsn) as source, psycopg.connect(self.dsn) as evidence:
                source_addr = source.execute(
                    "SELECT inet_server_addr()::text, inet_server_port()"
                ).fetchone()
                evidence_addr = evidence.execute(
                    "SELECT inet_server_addr()::text, inet_server_port()"
                ).fetchone()
            if source_addr == evidence_addr:
                raise EvidenceStoreError(
                    "evidence database is on the source PostgreSQL server; "
                    "production anchoring requires a separately administered server"
                )
        except EvidenceStoreError:
            raise
        except Exception as exc:
            raise EvidenceStoreError(
                f"unable to verify evidence-server separation: {type(exc).__name__}"
            ) from exc

    def _connect(self):
        try:
            import psycopg
        except ImportError as exc:  # pragma: no cover - environment-specific
            raise EvidenceStoreError(
                "install requirements-postgres-source-observer.txt first"
            ) from exc
        connection = None
        try:
            connection = psycopg.connect(self.dsn)
            self._verify_writer_permissions(connection)
            return connection
        except EvidenceStoreError:
            if connection is not None:
                connection.close()
            raise
        except Exception as exc:
            if connection is not None:
                connection.close()
            raise EvidenceStoreError(
                f"unable to connect to evidence store: {type(exc).__name__}: {exc}"
            ) from exc

    def _table(self, name: str) -> str:
        return f"{self.schema}.{name}"

    def _verify_writer_permissions(self, connection) -> None:
        role = connection.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication "
            "FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        if role is None or tuple(role) != (False, False, False, False):
            raise EvidenceStoreError(
                "evidence writer must be a non-superuser without role/database/replication privileges"
            )
        schema_flags = connection.execute(
            "SELECT has_schema_privilege(current_user, %s, 'USAGE'), "
            "has_schema_privilege(current_user, %s, 'CREATE')",
            (self.schema, self.schema),
        ).fetchone()
        if schema_flags is None or tuple(schema_flags) != (True, False):
            raise EvidenceStoreError(
                "evidence writer requires schema USAGE and must not have schema CREATE"
            )
        schema_owner = connection.execute(
            "SELECT n.nspowner = r.oid FROM pg_namespace n "
            "JOIN pg_roles r ON r.rolname = current_user WHERE n.nspname = %s",
            (self.schema,),
        ).fetchone()
        if schema_owner is None or schema_owner[0]:
            raise EvidenceStoreError("evidence writer must not own the evidence schema")
        for name in ("checkpoint_snapshots", "receipt_archive"):
            table = self._table(name)
            privileges = connection.execute(
                "SELECT has_table_privilege(current_user, %s, 'SELECT'), "
                "has_table_privilege(current_user, %s, 'INSERT'), "
                "has_table_privilege(current_user, %s, 'UPDATE'), "
                "has_table_privilege(current_user, %s, 'DELETE'), "
                "has_table_privilege(current_user, %s, 'TRUNCATE')",
                (table,) * 5,
            ).fetchone()
            if privileges is None or tuple(privileges) != (
                True, True, False, False, False
            ):
                raise EvidenceStoreError(
                    f"evidence writer permissions on {name} must be SELECT/INSERT only"
                )
            owner = connection.execute(
                "SELECT pg_get_userbyid(c.relowner) = current_user "
                "FROM pg_class c WHERE c.oid = to_regclass(%s)",
                (table,),
            ).fetchone()
            if owner is None or owner[0]:
                raise EvidenceStoreError(
                    f"evidence writer must not own {name}"
                )

        leadership = self._table("leadership_authorizations")
        leadership_privileges = connection.execute(
            "SELECT has_table_privilege(current_user, %s, 'SELECT'), "
            "has_table_privilege(current_user, %s, 'INSERT'), "
            "has_table_privilege(current_user, %s, 'UPDATE'), "
            "has_table_privilege(current_user, %s, 'DELETE'), "
            "has_table_privilege(current_user, %s, 'TRUNCATE')",
            (leadership,) * 5,
        ).fetchone()
        if leadership_privileges is None or tuple(leadership_privileges) != (
            True, False, False, False, False
        ):
            raise EvidenceStoreError(
                "leadership authorization privileges must be SELECT only"
            )
        leadership_owner = connection.execute(
            "SELECT pg_get_userbyid(c.relowner) = current_user "
            "FROM pg_class c WHERE c.oid = to_regclass(%s)",
            (leadership,),
        ).fetchone()
        if leadership_owner is None or leadership_owner[0]:
            raise EvidenceStoreError(
                "evidence writer must not own leadership_authorizations"
            )

        anchor = self._table("checkpoint_anchor_heads")
        privileges = connection.execute(
            "SELECT has_table_privilege(current_user, %s, 'SELECT'), "
            "has_table_privilege(current_user, %s, 'INSERT'), "
            "has_table_privilege(current_user, %s, 'UPDATE'), "
            "has_table_privilege(current_user, %s, 'DELETE'), "
            "has_table_privilege(current_user, %s, 'TRUNCATE')",
            (anchor,) * 5,
        ).fetchone()
        if privileges is None or tuple(privileges) != (
            True, True, True, False, False
        ):
            raise EvidenceStoreError(
                "anchor writer permissions must be SELECT/INSERT/UPDATE only"
            )
        anchor_owner = connection.execute(
            "SELECT pg_get_userbyid(c.relowner) = current_user "
            "FROM pg_class c WHERE c.oid = to_regclass(%s)",
            (anchor,),
        ).fetchone()
        if anchor_owner is None or anchor_owner[0]:
            raise EvidenceStoreError("evidence writer must not own checkpoint_anchor_heads")

    @staticmethod
    def _head_values(payload: dict[str, Any], receipt_digest: str | None):
        required = (
            "source_system_id", "database_name", "slot_name", "schema",
            "publication_name", "observer_id", "observer_version",
            "checkpoint_generation", "checkpoint_digest",
            "acknowledged_lsn", "last_watermark_lsn",
        )
        if any(name not in payload for name in required):
            raise EvidenceStoreError("checkpoint snapshot is missing anchor fields")
        return (
            payload["source_system_id"],
            payload["database_name"],
            payload["slot_name"],
            payload["schema"],
            payload["publication_name"],
            payload["observer_id"],
            payload["observer_version"],
            payload["checkpoint_generation"],
            payload["checkpoint_digest"],
            payload["acknowledged_lsn"],
            payload["last_watermark_lsn"],
            payload.get("last_call_id"),
            receipt_digest,
            payload["updated_utc"],
        )

    def bootstrap(
        self,
        payload: dict[str, Any],
        signature_b64: str,
        *,
        leadership_epoch: int | None = None,
        leader_id: str | None = None,
        leadership_token: str | None = None,
    ) -> None:
        if payload.get("checkpoint_generation") != 0:
            raise EvidenceStoreError("initial anchor must use checkpoint generation zero")
        if payload.get("previous_checkpoint_digest") is not None:
            raise EvidenceStoreError("initial anchor cannot have a predecessor")
        if payload.get("checkpoint_digest") != checkpoint_payload_digest(payload):
            raise EvidenceStoreError("initial checkpoint digest does not match its payload")
        try:
            from psycopg.types.json import Jsonb
            epoch, leader, _ = self._leadership_values(
                leadership_epoch, leader_id, leadership_token
            )
            with self._connect() as connection:
                source_id = payload["source_system_id"]
                if epoch > 0:
                    self._lock_leadership_authorization(
                        connection,
                        source_system_id=source_id,
                        leadership_epoch=epoch,
                        leader_id=leader,
                        leadership_token=leadership_token,
                    )
                existing = connection.execute(
                    f'SELECT generation, checkpoint_digest FROM "{self.schema}".checkpoint_anchor_heads '
                    "WHERE source_system_id = %s FOR UPDATE",
                    (source_id,),
                ).fetchone()
                if existing is not None:
                    if int(existing[0]) == 0 and existing[1] == payload["checkpoint_digest"]:
                        return
                    raise EvidenceStoreError("evidence anchor already exists with different initial state")
                connection.execute(
                    f'INSERT INTO "{self.schema}".checkpoint_snapshots '
                    "(source_system_id, generation, previous_checkpoint_digest, "
                    "checkpoint_digest, checkpoint_payload, signature_b64) "
                    "VALUES (%s, 0, NULL, %s, %s, %s)",
                    (
                        source_id, payload["checkpoint_digest"], Jsonb(payload),
                        signature_b64,
                    ),
                )
                connection.execute(
                    f'INSERT INTO "{self.schema}".checkpoint_anchor_heads '
                    "(source_system_id, database_name, slot_name, schema_name, "
                    "publication_name, observer_id, observer_version, generation, "
                    "checkpoint_digest, acknowledged_lsn, watermark_lsn, last_call_id, "
                    "receipt_digest, leadership_epoch, leader_id, updated_utc) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    self._head_values(payload, None)[:-1]
                    + (epoch, leader, self._head_values(payload, None)[-1]),
                )
        except EvidenceStoreError:
            raise
        except Exception as exc:
            raise EvidenceStoreError(
                f"unable to initialize external checkpoint anchor: {type(exc).__name__}: {exc}"
            ) from exc

    def load_chain_for_slot(
        self,
        slot_name: str,
        *,
        from_generation: int | None = None,
    ) -> dict[str, Any] | None:
        if from_generation is not None and (
            isinstance(from_generation, bool)
            or not isinstance(from_generation, int)
            or from_generation < 0
        ):
            raise ValueError("from_generation must be a non-negative integer")
        try:
            from psycopg.rows import dict_row
            with self._connect() as connection:
                connection.row_factory = dict_row
                head = connection.execute(
                    f'SELECT * FROM "{self.schema}".checkpoint_anchor_heads '
                    "WHERE slot_name = %s",
                    (slot_name,),
                ).fetchone()
                if head is None:
                    return None
                if from_generation is None:
                    from_generation = 0
                snapshots = connection.execute(
                    f'SELECT source_system_id, generation, previous_checkpoint_digest, '
                    f'checkpoint_digest, checkpoint_payload, signature_b64 '
                    f'FROM "{self.schema}".checkpoint_snapshots '
                    "WHERE source_system_id = %s AND generation >= %s "
                    "ORDER BY generation ASC",
                    (head["source_system_id"], from_generation),
                ).fetchall()
                archive = None
                if head["last_call_id"] is not None:
                    archive = connection.execute(
                        f'SELECT source_system_id, call_id, dispatch_sha256, '
                        f'tool_result_sha256, receipt_sha256, commit_lsn, watermark_lsn, '
                        f'checkpoint_generation, leadership_epoch, leader_id, receipt_json '
                        f'FROM "{self.schema}".receipt_archive '
                        "WHERE source_system_id = %s AND call_id = %s",
                        (head["source_system_id"], head["last_call_id"]),
                    ).fetchone()
                return {
                    "head": dict(head),
                    "snapshots": [dict(row) for row in snapshots],
                    "archive": dict(archive) if archive is not None else None,
                }
        except EvidenceStoreError:
            raise
        except Exception as exc:
            raise EvidenceStoreError(
                f"unable to read external checkpoint anchor: {type(exc).__name__}: {exc}"
            ) from exc

    def commit_transition(
        self,
        *,
        expected_generation: int,
        expected_checkpoint_digest: str,
        payload: dict[str, Any],
        signature_b64: str,
        receipt: dict[str, Any],
        dispatch_sha256: str,
        tool_result_sha256: str,
        leadership_epoch: int | None = None,
        leader_id: str | None = None,
        leadership_token: str | None = None,
    ) -> None:
        """Atomically archive a receipt, append a snapshot, and CAS the head."""
        try:
            from psycopg.types.json import Jsonb
            new_generation = payload.get("checkpoint_generation")
            if (
                isinstance(expected_generation, bool)
                or not isinstance(expected_generation, int)
                or expected_generation < 0
                or isinstance(new_generation, bool)
                or not isinstance(new_generation, int)
                or new_generation != expected_generation + 1
            ):
                raise EvidenceStoreError("checkpoint generation must advance by exactly one")
            if payload.get("previous_checkpoint_digest") != expected_checkpoint_digest:
                raise EvidenceStoreError("checkpoint predecessor digest does not match CAS expectation")
            if payload.get("checkpoint_digest") != checkpoint_payload_digest(payload):
                raise EvidenceStoreError("checkpoint digest does not match new payload")
            if not isinstance(receipt, dict) or not isinstance(receipt.get("payload"), dict):
                raise EvidenceStoreError("signed receipt envelope is invalid")
            receipt_payload = receipt["payload"]
            source_id = payload["source_system_id"]
            call_id = receipt_payload.get("call_id")
            if call_id != payload.get("last_call_id"):
                raise EvidenceStoreError("receipt call ID differs from checkpoint")
            if receipt_payload.get("source_system_id") != source_id:
                raise EvidenceStoreError("receipt source identity differs from checkpoint")
            if receipt_payload.get("dispatch_sha256") != dispatch_sha256:
                raise EvidenceStoreError("receipt dispatch digest differs from archive input")
            if receipt_payload.get("tool_result_sha256") != tool_result_sha256:
                raise EvidenceStoreError("receipt result digest differs from archive input")
            if payload.get("last_receipt") != receipt:
                raise EvidenceStoreError("checkpoint does not contain the receipt being archived")
            receipt_digest = canonical_sha256(receipt)
            commit_lsn = str(receipt_payload["source_cursor_after"]).removeprefix("pg-lsn:")
            watermark_lsn = str(receipt_payload["source_watermark"]).removeprefix("pg-lsn:")
            if _lsn_number(commit_lsn) > _lsn_number(watermark_lsn):
                raise EvidenceStoreError("receipt commit LSN exceeds its watermark")

            epoch, leader, _ = self._leadership_values(
                leadership_epoch, leader_id, leadership_token
            )
            with self._connect() as connection:
                if epoch > 0:
                    self._lock_leadership_authorization(
                        connection,
                        source_system_id=source_id,
                        leadership_epoch=epoch,
                        leader_id=leader,
                        leadership_token=leadership_token,
                    )
                head = connection.execute(
                    f'SELECT generation, checkpoint_digest, last_call_id, receipt_digest, '
                    f'acknowledged_lsn, watermark_lsn, leadership_epoch, leader_id '
                    f'FROM "{self.schema}".checkpoint_anchor_heads '
                    "WHERE source_system_id = %s FOR UPDATE",
                    (source_id,),
                ).fetchone()
                if head is None:
                    raise EvidenceStoreError("checkpoint anchor is not initialized")
                if epoch == 0 and int(head[6]) > 0:
                    raise EvidenceStoreError(
                        "this anchored source requires an explicit leadership authorization"
                    )
                if epoch > 0 and (
                    epoch < int(head[6])
                    or (epoch == int(head[6]) and head[7] != leader)
                ):
                    raise EvidenceStoreError(
                        "leadership epoch is stale or belongs to a different leader"
                    )
                if (
                    int(head[0]) == new_generation
                    and head[1] == payload["checkpoint_digest"]
                    and head[2] == call_id
                    and head[3] == receipt_digest
                    and int(head[6]) == epoch
                    and head[7] == leader
                ):
                    archived = connection.execute(
                        f'SELECT dispatch_sha256, tool_result_sha256, receipt_sha256 '
                        f'FROM "{self.schema}".receipt_archive '
                        "WHERE source_system_id = %s AND call_id = %s",
                        (source_id, call_id),
                    ).fetchone()
                    if archived is None or tuple(archived) != (
                        dispatch_sha256, tool_result_sha256, receipt_digest
                    ):
                        raise EvidenceStoreError(
                            "anchor points to a receipt missing or changed in the archive"
                        )
                    return
                if int(head[0]) != expected_generation or head[1] != expected_checkpoint_digest:
                    raise EvidenceStoreError("checkpoint anchor compare-and-swap failed")
                if _lsn_number(commit_lsn) <= _lsn_number(head[4]):
                    raise EvidenceStoreError("receipt commit LSN must advance beyond anchored LSN")
                if _lsn_number(watermark_lsn) < _lsn_number(head[5]):
                    raise EvidenceStoreError("receipt WAL watermark moved backwards")
                try:
                    checkpoint_commit_lsn = _lsn_number(payload.get("acknowledged_lsn"))
                    checkpoint_watermark_lsn = _lsn_number(payload.get("last_watermark_lsn"))
                except (TypeError, ValueError) as exc:
                    raise EvidenceStoreError("checkpoint WAL cursors are invalid") from exc
                if (
                    checkpoint_commit_lsn != _lsn_number(commit_lsn)
                    or checkpoint_watermark_lsn != _lsn_number(watermark_lsn)
                ):
                    raise EvidenceStoreError("checkpoint WAL cursors differ from the receipt")

                archived = connection.execute(
                    f'SELECT dispatch_sha256, tool_result_sha256, receipt_sha256 '
                    f'FROM "{self.schema}".receipt_archive '
                    "WHERE source_system_id = %s AND call_id = %s",
                    (source_id, call_id),
                ).fetchone()
                if archived is not None:
                    if tuple(archived) != (
                        dispatch_sha256, tool_result_sha256, receipt_digest
                    ):
                        raise EvidenceStoreError(
                            "receipt archive call ID conflicts with different dispatch/result/receipt data"
                        )
                    raise EvidenceStoreError(
                        "receipt archive contains an entry not reflected by the current anchor; "
                        "manual integrity review is required"
                    )

                connection.execute(
                    f'INSERT INTO "{self.schema}".receipt_archive '
                    "(source_system_id, call_id, dispatch_sha256, tool_result_sha256, "
                    "receipt_sha256, commit_lsn, watermark_lsn, checkpoint_generation, "
                    "leadership_epoch, leader_id, receipt_json) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        source_id, call_id, dispatch_sha256, tool_result_sha256,
                        receipt_digest, commit_lsn, watermark_lsn, new_generation,
                        epoch, leader, Jsonb(receipt),
                    ),
                )
                connection.execute(
                    f'INSERT INTO "{self.schema}".checkpoint_snapshots '
                    "(source_system_id, generation, previous_checkpoint_digest, "
                    "checkpoint_digest, checkpoint_payload, signature_b64) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (
                        source_id, new_generation, expected_checkpoint_digest,
                        payload["checkpoint_digest"], Jsonb(payload), signature_b64,
                    ),
                )
                updated = connection.execute(
                    f'UPDATE "{self.schema}".checkpoint_anchor_heads SET '
                    "generation = %s, checkpoint_digest = %s, acknowledged_lsn = %s, "
                    "watermark_lsn = %s, last_call_id = %s, receipt_digest = %s, "
                    "leadership_epoch = %s, leader_id = %s, updated_utc = %s "
                    "WHERE source_system_id = %s AND generation = %s AND checkpoint_digest = %s "
                    "RETURNING generation",
                    (
                        new_generation, payload["checkpoint_digest"],
                        payload["acknowledged_lsn"], payload["last_watermark_lsn"],
                        call_id, receipt_digest, epoch, leader, payload["updated_utc"],
                        source_id, expected_generation, expected_checkpoint_digest,
                    ),
                ).fetchone()
                if updated is None:
                    raise EvidenceStoreError("checkpoint anchor compare-and-swap lost a race")
        except EvidenceStoreError:
            raise
        except Exception as exc:
            raise EvidenceStoreError(
                f"unable to archive receipt and advance checkpoint anchor: {type(exc).__name__}: {exc}"
            ) from exc
),
    expires_at timestamptz NOT NULL,
    updated_utc text NOT NULL
);
CREATE FUNCTION {qschema}.enforce_monotonic_leadership_epoch()
RETURNS trigger LANGUAGE plpgsql AS $
BEGIN
    IF NEW.leadership_epoch <= OLD.leadership_epoch THEN
        RAISE EXCEPTION 'leadership epoch must increase strictly';
    END IF;
    RETURN NEW;
END;
$;
CREATE TRIGGER leadership_epoch_must_increase
BEFORE UPDATE ON {qschema}.leadership_authorizations
FOR EACH ROW EXECUTE FUNCTION {qschema}.enforce_monotonic_leadership_epoch();
CREATE TABLE {qschema}.checkpoint_snapshots (
    source_system_id text NOT NULL,
    generation bigint NOT NULL CHECK (generation >= 0),
    previous_checkpoint_digest text,
    checkpoint_digest text NOT NULL CHECK (checkpoint_digest ~ '^[0-9a-f]{{64}}$'),
    checkpoint_payload jsonb NOT NULL,
    signature_b64 text NOT NULL,
    PRIMARY KEY (source_system_id, generation),
    UNIQUE (source_system_id, checkpoint_digest)
);
CREATE TABLE {qschema}.receipt_archive (
    source_system_id text NOT NULL,
    call_id text NOT NULL,
    dispatch_sha256 text NOT NULL,
    tool_result_sha256 text NOT NULL,
    receipt_sha256 text NOT NULL,
    commit_lsn text NOT NULL,
    watermark_lsn text NOT NULL,
    checkpoint_generation bigint NOT NULL CHECK (checkpoint_generation > 0),
    receipt_json jsonb NOT NULL,
    PRIMARY KEY (source_system_id, call_id),
    UNIQUE (source_system_id, receipt_sha256)
);
GRANT USAGE ON SCHEMA {qschema} TO {qrole};
GRANT SELECT, INSERT ON {qschema}.checkpoint_snapshots TO {qrole};
GRANT SELECT, INSERT ON {qschema}.receipt_archive TO {qrole};
GRANT SELECT, INSERT, UPDATE ON {qschema}.checkpoint_anchor_heads TO {qrole};
REVOKE UPDATE, DELETE, TRUNCATE ON {qschema}.checkpoint_snapshots FROM {qrole};
REVOKE UPDATE, DELETE, TRUNCATE ON {qschema}.receipt_archive FROM {qrole};
REVOKE DELETE, TRUNCATE ON {qschema}.checkpoint_anchor_heads FROM {qrole};
"""


def _lsn_number(value: str) -> int:
    if not isinstance(value, str) or value.count("/") != 1:
        raise ValueError("WAL LSN is invalid")
    high, low = value.split("/", 1)
    if not high or not low or len(high) > 8 or len(low) > 8:
        raise ValueError("WAL LSN is invalid")
    try:
        parsed = (int(high, 16) << 32) | int(low, 16)
    except ValueError as exc:
        raise ValueError("WAL LSN is invalid") from exc
    if not 0 <= parsed < 1 << 64:
        raise ValueError("WAL LSN is invalid")
    return parsed


class PostgresEvidenceStore:
    """CAS anchor plus append-only snapshots/receipts on an external DB.

    The application database and evidence database must be separate trust
    domains in production. Same-server mode exists only for local/CI tests.
    """

    def __init__(
        self,
        dsn: str,
        schema: str = "ghostcap_evidence",
        *,
        allow_same_server_for_testing: bool = False,
    ) -> None:
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("evidence DSN must be a non-empty string")
        self.dsn = dsn
        self.schema = _identifier(schema, "evidence schema")
        self.allow_same_server_for_testing = bool(allow_same_server_for_testing)

    def assert_separate_server(self, source_dsn: str) -> None:
        if self.allow_same_server_for_testing:
            return
        try:
            import psycopg
            with psycopg.connect(source_dsn) as source, psycopg.connect(self.dsn) as evidence:
                source_addr = source.execute(
                    "SELECT inet_server_addr()::text, inet_server_port()"
                ).fetchone()
                evidence_addr = evidence.execute(
                    "SELECT inet_server_addr()::text, inet_server_port()"
                ).fetchone()
            if source_addr == evidence_addr:
                raise EvidenceStoreError(
                    "evidence database is on the source PostgreSQL server; "
                    "production anchoring requires a separately administered server"
                )
        except EvidenceStoreError:
            raise
        except Exception as exc:
            raise EvidenceStoreError(
                f"unable to verify evidence-server separation: {type(exc).__name__}"
            ) from exc

    def _connect(self):
        try:
            import psycopg
        except ImportError as exc:  # pragma: no cover - environment-specific
            raise EvidenceStoreError(
                "install requirements-postgres-source-observer.txt first"
            ) from exc
        connection = None
        try:
            connection = psycopg.connect(self.dsn)
            self._verify_writer_permissions(connection)
            return connection
        except EvidenceStoreError:
            if connection is not None:
                connection.close()
            raise
        except Exception as exc:
            if connection is not None:
                connection.close()
            raise EvidenceStoreError(
                f"unable to connect to evidence store: {type(exc).__name__}: {exc}"
            ) from exc

    def _table(self, name: str) -> str:
        return f"{self.schema}.{name}"

    def _verify_writer_permissions(self, connection) -> None:
        role = connection.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication "
            "FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        if role is None or tuple(role) != (False, False, False, False):
            raise EvidenceStoreError(
                "evidence writer must be a non-superuser without role/database/replication privileges"
            )
        schema_flags = connection.execute(
            "SELECT has_schema_privilege(current_user, %s, 'USAGE'), "
            "has_schema_privilege(current_user, %s, 'CREATE')",
            (self.schema, self.schema),
        ).fetchone()
        if schema_flags is None or tuple(schema_flags) != (True, False):
            raise EvidenceStoreError(
                "evidence writer requires schema USAGE and must not have schema CREATE"
            )
        schema_owner = connection.execute(
            "SELECT n.nspowner = r.oid FROM pg_namespace n "
            "JOIN pg_roles r ON r.rolname = current_user WHERE n.nspname = %s",
            (self.schema,),
        ).fetchone()
        if schema_owner is None or schema_owner[0]:
            raise EvidenceStoreError("evidence writer must not own the evidence schema")
        for name in ("checkpoint_snapshots", "receipt_archive"):
            table = self._table(name)
            privileges = connection.execute(
                "SELECT has_table_privilege(current_user, %s, 'SELECT'), "
                "has_table_privilege(current_user, %s, 'INSERT'), "
                "has_table_privilege(current_user, %s, 'UPDATE'), "
                "has_table_privilege(current_user, %s, 'DELETE'), "
                "has_table_privilege(current_user, %s, 'TRUNCATE')",
                (table,) * 5,
            ).fetchone()
            if privileges is None or tuple(privileges) != (
                True, True, False, False, False
            ):
                raise EvidenceStoreError(
                    f"evidence writer permissions on {name} must be SELECT/INSERT only"
                )
            owner = connection.execute(
                "SELECT pg_get_userbyid(c.relowner) = current_user "
                "FROM pg_class c WHERE c.oid = to_regclass(%s)",
                (table,),
            ).fetchone()
            if owner is None or owner[0]:
                raise EvidenceStoreError(
                    f"evidence writer must not own {name}"
                )

        anchor = self._table("checkpoint_anchor_heads")
        privileges = connection.execute(
            "SELECT has_table_privilege(current_user, %s, 'SELECT'), "
            "has_table_privilege(current_user, %s, 'INSERT'), "
            "has_table_privilege(current_user, %s, 'UPDATE'), "
            "has_table_privilege(current_user, %s, 'DELETE'), "
            "has_table_privilege(current_user, %s, 'TRUNCATE')",
            (anchor,) * 5,
        ).fetchone()
        if privileges is None or tuple(privileges) != (
            True, True, True, False, False
        ):
            raise EvidenceStoreError(
                "anchor writer permissions must be SELECT/INSERT/UPDATE only"
            )
        anchor_owner = connection.execute(
            "SELECT pg_get_userbyid(c.relowner) = current_user "
            "FROM pg_class c WHERE c.oid = to_regclass(%s)",
            (anchor,),
        ).fetchone()
        if anchor_owner is None or anchor_owner[0]:
            raise EvidenceStoreError("evidence writer must not own checkpoint_anchor_heads")

    @staticmethod
    def _head_values(payload: dict[str, Any], receipt_digest: str | None):
        required = (
            "source_system_id", "database_name", "slot_name", "schema",
            "publication_name", "observer_id", "observer_version",
            "checkpoint_generation", "checkpoint_digest",
            "acknowledged_lsn", "last_watermark_lsn",
        )
        if any(name not in payload for name in required):
            raise EvidenceStoreError("checkpoint snapshot is missing anchor fields")
        return (
            payload["source_system_id"],
            payload["database_name"],
            payload["slot_name"],
            payload["schema"],
            payload["publication_name"],
            payload["observer_id"],
            payload["observer_version"],
            payload["checkpoint_generation"],
            payload["checkpoint_digest"],
            payload["acknowledged_lsn"],
            payload["last_watermark_lsn"],
            payload.get("last_call_id"),
            receipt_digest,
            payload["updated_utc"],
        )

    def bootstrap(
        self,
        payload: dict[str, Any],
        signature_b64: str,
    ) -> None:
        if payload.get("checkpoint_generation") != 0:
            raise EvidenceStoreError("initial anchor must use checkpoint generation zero")
        if payload.get("previous_checkpoint_digest") is not None:
            raise EvidenceStoreError("initial anchor cannot have a predecessor")
        if payload.get("checkpoint_digest") != checkpoint_payload_digest(payload):
            raise EvidenceStoreError("initial checkpoint digest does not match its payload")
        try:
            from psycopg.types.json import Jsonb
            with self._connect() as connection:
                source_id = payload["source_system_id"]
                existing = connection.execute(
                    f'SELECT generation, checkpoint_digest FROM "{self.schema}".checkpoint_anchor_heads '
                    "WHERE source_system_id = %s FOR UPDATE",
                    (source_id,),
                ).fetchone()
                if existing is not None:
                    if int(existing[0]) == 0 and existing[1] == payload["checkpoint_digest"]:
                        return
                    raise EvidenceStoreError("evidence anchor already exists with different initial state")
                connection.execute(
                    f'INSERT INTO "{self.schema}".checkpoint_snapshots '
                    "(source_system_id, generation, previous_checkpoint_digest, "
                    "checkpoint_digest, checkpoint_payload, signature_b64) "
                    "VALUES (%s, 0, NULL, %s, %s, %s)",
                    (
                        source_id, payload["checkpoint_digest"], Jsonb(payload),
                        signature_b64,
                    ),
                )
                connection.execute(
                    f'INSERT INTO "{self.schema}".checkpoint_anchor_heads '
                    "(source_system_id, database_name, slot_name, schema_name, "
                    "publication_name, observer_id, observer_version, generation, "
                    "checkpoint_digest, acknowledged_lsn, watermark_lsn, last_call_id, "
                    "receipt_digest, updated_utc) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    self._head_values(payload, None),
                )
        except EvidenceStoreError:
            raise
        except Exception as exc:
            raise EvidenceStoreError(
                f"unable to initialize external checkpoint anchor: {type(exc).__name__}: {exc}"
            ) from exc

    def load_chain_for_slot(
        self,
        slot_name: str,
        *,
        from_generation: int | None = None,
    ) -> dict[str, Any] | None:
        if from_generation is not None and (
            isinstance(from_generation, bool)
            or not isinstance(from_generation, int)
            or from_generation < 0
        ):
            raise ValueError("from_generation must be a non-negative integer")
        try:
            from psycopg.rows import dict_row
            with self._connect() as connection:
                connection.row_factory = dict_row
                head = connection.execute(
                    f'SELECT * FROM "{self.schema}".checkpoint_anchor_heads '
                    "WHERE slot_name = %s",
                    (slot_name,),
                ).fetchone()
                if head is None:
                    return None
                if from_generation is None:
                    from_generation = 0
                snapshots = connection.execute(
                    f'SELECT source_system_id, generation, previous_checkpoint_digest, '
                    f'checkpoint_digest, checkpoint_payload, signature_b64 '
                    f'FROM "{self.schema}".checkpoint_snapshots '
                    "WHERE source_system_id = %s AND generation >= %s "
                    "ORDER BY generation ASC",
                    (head["source_system_id"], from_generation),
                ).fetchall()
                archive = None
                if head["last_call_id"] is not None:
                    archive = connection.execute(
                        f'SELECT source_system_id, call_id, dispatch_sha256, '
                        f'tool_result_sha256, receipt_sha256, commit_lsn, watermark_lsn, '
                        f'checkpoint_generation, receipt_json '
                        f'FROM "{self.schema}".receipt_archive '
                        "WHERE source_system_id = %s AND call_id = %s",
                        (head["source_system_id"], head["last_call_id"]),
                    ).fetchone()
                return {
                    "head": dict(head),
                    "snapshots": [dict(row) for row in snapshots],
                    "archive": dict(archive) if archive is not None else None,
                }
        except EvidenceStoreError:
            raise
        except Exception as exc:
            raise EvidenceStoreError(
                f"unable to read external checkpoint anchor: {type(exc).__name__}: {exc}"
            ) from exc

    def commit_transition(
        self,
        *,
        expected_generation: int,
        expected_checkpoint_digest: str,
        payload: dict[str, Any],
        signature_b64: str,
        receipt: dict[str, Any],
        dispatch_sha256: str,
        tool_result_sha256: str,
    ) -> None:
        """Atomically archive a receipt, append a snapshot, and CAS the head."""
        try:
            from psycopg.types.json import Jsonb
            new_generation = payload.get("checkpoint_generation")
            if (
                isinstance(expected_generation, bool)
                or not isinstance(expected_generation, int)
                or expected_generation < 0
                or isinstance(new_generation, bool)
                or not isinstance(new_generation, int)
                or new_generation != expected_generation + 1
            ):
                raise EvidenceStoreError("checkpoint generation must advance by exactly one")
            if payload.get("previous_checkpoint_digest") != expected_checkpoint_digest:
                raise EvidenceStoreError("checkpoint predecessor digest does not match CAS expectation")
            if payload.get("checkpoint_digest") != checkpoint_payload_digest(payload):
                raise EvidenceStoreError("checkpoint digest does not match new payload")
            if not isinstance(receipt, dict) or not isinstance(receipt.get("payload"), dict):
                raise EvidenceStoreError("signed receipt envelope is invalid")
            receipt_payload = receipt["payload"]
            source_id = payload["source_system_id"]
            call_id = receipt_payload.get("call_id")
            if call_id != payload.get("last_call_id"):
                raise EvidenceStoreError("receipt call ID differs from checkpoint")
            if receipt_payload.get("source_system_id") != source_id:
                raise EvidenceStoreError("receipt source identity differs from checkpoint")
            if receipt_payload.get("dispatch_sha256") != dispatch_sha256:
                raise EvidenceStoreError("receipt dispatch digest differs from archive input")
            if receipt_payload.get("tool_result_sha256") != tool_result_sha256:
                raise EvidenceStoreError("receipt result digest differs from archive input")
            if payload.get("last_receipt") != receipt:
                raise EvidenceStoreError("checkpoint does not contain the receipt being archived")
            receipt_digest = canonical_sha256(receipt)
            commit_lsn = str(receipt_payload["source_cursor_after"]).removeprefix("pg-lsn:")
            watermark_lsn = str(receipt_payload["source_watermark"]).removeprefix("pg-lsn:")
            if _lsn_number(commit_lsn) > _lsn_number(watermark_lsn):
                raise EvidenceStoreError("receipt commit LSN exceeds its watermark")

            with self._connect() as connection:
                head = connection.execute(
                    f'SELECT generation, checkpoint_digest, last_call_id, receipt_digest, '
                    f'acknowledged_lsn, watermark_lsn '
                    f'FROM "{self.schema}".checkpoint_anchor_heads '
                    "WHERE source_system_id = %s FOR UPDATE",
                    (source_id,),
                ).fetchone()
                if head is None:
                    raise EvidenceStoreError("checkpoint anchor is not initialized")
                if (
                    int(head[0]) == new_generation
                    and head[1] == payload["checkpoint_digest"]
                    and head[2] == call_id
                    and head[3] == receipt_digest
                ):
                    archived = connection.execute(
                        f'SELECT dispatch_sha256, tool_result_sha256, receipt_sha256 '
                        f'FROM "{self.schema}".receipt_archive '
                        "WHERE source_system_id = %s AND call_id = %s",
                        (source_id, call_id),
                    ).fetchone()
                    if archived is None or tuple(archived) != (
                        dispatch_sha256, tool_result_sha256, receipt_digest
                    ):
                        raise EvidenceStoreError(
                            "anchor points to a receipt missing or changed in the archive"
                        )
                    return
                if int(head[0]) != expected_generation or head[1] != expected_checkpoint_digest:
                    raise EvidenceStoreError("checkpoint anchor compare-and-swap failed")
                if _lsn_number(commit_lsn) <= _lsn_number(head[4]):
                    raise EvidenceStoreError("receipt commit LSN must advance beyond anchored LSN")
                if _lsn_number(watermark_lsn) < _lsn_number(head[5]):
                    raise EvidenceStoreError("receipt WAL watermark moved backwards")
                try:
                    checkpoint_commit_lsn = _lsn_number(payload.get("acknowledged_lsn"))
                    checkpoint_watermark_lsn = _lsn_number(payload.get("last_watermark_lsn"))
                except (TypeError, ValueError) as exc:
                    raise EvidenceStoreError("checkpoint WAL cursors are invalid") from exc
                if (
                    checkpoint_commit_lsn != _lsn_number(commit_lsn)
                    or checkpoint_watermark_lsn != _lsn_number(watermark_lsn)
                ):
                    raise EvidenceStoreError("checkpoint WAL cursors differ from the receipt")

                archived = connection.execute(
                    f'SELECT dispatch_sha256, tool_result_sha256, receipt_sha256 '
                    f'FROM "{self.schema}".receipt_archive '
                    "WHERE source_system_id = %s AND call_id = %s",
                    (source_id, call_id),
                ).fetchone()
                if archived is not None:
                    if tuple(archived) != (
                        dispatch_sha256, tool_result_sha256, receipt_digest
                    ):
                        raise EvidenceStoreError(
                            "receipt archive call ID conflicts with different dispatch/result/receipt data"
                        )
                    raise EvidenceStoreError(
                        "receipt archive contains an entry not reflected by the current anchor; "
                        "manual integrity review is required"
                    )

                connection.execute(
                    f'INSERT INTO "{self.schema}".receipt_archive '
                    "(source_system_id, call_id, dispatch_sha256, tool_result_sha256, "
                    "receipt_sha256, commit_lsn, watermark_lsn, checkpoint_generation, receipt_json) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        source_id, call_id, dispatch_sha256, tool_result_sha256,
                        receipt_digest, commit_lsn, watermark_lsn, new_generation,
                        Jsonb(receipt),
                    ),
                )
                connection.execute(
                    f'INSERT INTO "{self.schema}".checkpoint_snapshots '
                    "(source_system_id, generation, previous_checkpoint_digest, "
                    "checkpoint_digest, checkpoint_payload, signature_b64) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (
                        source_id, new_generation, expected_checkpoint_digest,
                        payload["checkpoint_digest"], Jsonb(payload), signature_b64,
                    ),
                )
                updated = connection.execute(
                    f'UPDATE "{self.schema}".checkpoint_anchor_heads SET '
                    "generation = %s, checkpoint_digest = %s, acknowledged_lsn = %s, "
                    "watermark_lsn = %s, last_call_id = %s, receipt_digest = %s, updated_utc = %s "
                    "WHERE source_system_id = %s AND generation = %s AND checkpoint_digest = %s "
                    "RETURNING generation",
                    (
                        new_generation, payload["checkpoint_digest"],
                        payload["acknowledged_lsn"], payload["last_watermark_lsn"],
                        call_id, receipt_digest, payload["updated_utc"],
                        source_id, expected_generation, expected_checkpoint_digest,
                    ),
                ).fetchone()
                if updated is None:
                    raise EvidenceStoreError("checkpoint anchor compare-and-swap lost a race")
        except EvidenceStoreError:
            raise
        except Exception as exc:
            raise EvidenceStoreError(
                f"unable to archive receipt and advance checkpoint anchor: {type(exc).__name__}: {exc}"
            ) from exc
