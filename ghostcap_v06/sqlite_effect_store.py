"""Transactional SQLite system-of-record effect recording for GHOSTCAP.

The business mutation, idempotency ledger row, authoritative state observations
and signed receipt commit in one SQLite transaction. This applies only to
mutations performed through the supplied restricted transaction view.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
import sqlite3
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .context_attestation import canonical_json


SQLITE_EFFECT_RECEIPT_SCHEMA = "ghostcap-sqlite-system-of-record-effect-ed25519-v1"
_IDENTITY_LIMIT = 256
_MAX_JSON_BYTES = 131072
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_SIGNATURE = re.compile(r"^[A-Za-z0-9_-]{80,100}$")
_ALLOWED_SQL = re.compile(r"^\s*(SELECT|INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)

SQLITE_EFFECT_IDEMPOTENCY_DDL = """
CREATE TABLE IF NOT EXISTS ghostcap_effect_idempotency (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    call_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    idempotency_key_sha256 TEXT NOT NULL CHECK (length(idempotency_key_sha256) = 64),
    arguments_sha256 TEXT NOT NULL CHECK (length(arguments_sha256) = 64),
    authorization_decision_sha256 TEXT NOT NULL CHECK (length(authorization_decision_sha256) = 64),
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'COMMITTED')),
    sqlite_transaction_id TEXT,
    result_json TEXT,
    effects_json TEXT,
    receipt_json TEXT,
    recorded_at INTEGER,
    UNIQUE (tenant_id, run_id, call_id),
    UNIQUE (tenant_id, tool, idempotency_key_sha256),
    CHECK (
        (status = 'PENDING' AND sqlite_transaction_id IS NULL
         AND result_json IS NULL AND effects_json IS NULL
         AND receipt_json IS NULL AND recorded_at IS NULL)
        OR
        (status = 'COMMITTED' AND sqlite_transaction_id IS NOT NULL
         AND result_json IS NOT NULL AND effects_json IS NOT NULL
         AND receipt_json IS NOT NULL AND recorded_at IS NOT NULL)
    )
)
"""


class SQLiteEffectStoreError(RuntimeError):
    """The SQLite system-of-record effect cannot be safely committed or replayed."""


class SQLiteEffectIdempotencyConflict(SQLiteEffectStoreError):
    """A call or business idempotency key was reused for a different action."""


@dataclass(frozen=True)
class SQLiteEffectIdentity:
    """Identity derived by the authenticated host, never from model arguments."""

    run_id: str
    principal_id: str
    tenant_id: str

    def __post_init__(self) -> None:
        for field, value in (
            ("run_id", self.run_id),
            ("principal_id", self.principal_id),
            ("tenant_id", self.tenant_id),
        ):
            if type(value) is not str or not value or len(value) > _IDENTITY_LIMIT:
                raise ValueError(f"{field} must be a non-empty bounded string")


@dataclass(frozen=True)
class SQLiteEffectExecution:
    result: dict[str, Any]
    effects: list[dict[str, Any]]
    receipt: dict[str, Any]
    replayed: bool


class SQLiteEffectCursor:
    """Restricted cursor facade; it does not expose the underlying connection."""

    __slots__ = ("__cursor",)

    def __init__(self, cursor: sqlite3.Cursor) -> None:
        self.__cursor = cursor

    @property
    def rowcount(self) -> int:
        return self.__cursor.rowcount

    @property
    def lastrowid(self) -> int | None:
        return self.__cursor.lastrowid

    @property
    def description(self):
        return self.__cursor.description

    def fetchone(self):
        return self.__cursor.fetchone()

    def fetchmany(self, size: int | None = None):
        return self.__cursor.fetchmany() if size is None else self.__cursor.fetchmany(size)

    def fetchall(self):
        return self.__cursor.fetchall()

    def close(self) -> None:
        self.__cursor.close()

    def __iter__(self):
        return iter(self.__cursor)


class SQLiteEffectTransaction:
    """SQL-only transaction view that withholds commit/rollback/connection access.

    Callbacks are operator-owned trusted code. The facade prevents accidental
    transaction control and schema/attachment commands, but Python cannot turn
    trusted in-process callbacks into a security sandbox.
    """

    __slots__ = ("__connection",)

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.__connection = connection

    @staticmethod
    def _validate_sql(sql: str, *, many: bool = False) -> None:
        if type(sql) is not str or not sql or len(sql) > 65536 or "\x00" in sql:
            raise ValueError("SQL statement must be bounded text")
        if ";" in sql or not _ALLOWED_SQL.match(sql):
            raise ValueError("transaction callbacks may execute one SELECT/INSERT/UPDATE/DELETE/REPLACE statement")
        if many and not re.match(r"^\s*(INSERT|UPDATE|DELETE|REPLACE)\b", sql, re.IGNORECASE):
            raise ValueError("executemany is limited to mutation statements")

    def execute(self, sql: str, parameters: Any = ()) -> SQLiteEffectCursor:
        self._validate_sql(sql)
        return SQLiteEffectCursor(self.__connection.execute(sql, parameters))

    def executemany(self, sql: str, seq_of_parameters: Any) -> SQLiteEffectCursor:
        self._validate_sql(sql, many=True)
        return SQLiteEffectCursor(self.__connection.executemany(sql, seq_of_parameters))


Executor = Callable[
    [SQLiteEffectTransaction, SQLiteEffectIdentity, str, dict[str, Any]],
    dict[str, Any],
]
StateSnapshot = Callable[
    [SQLiteEffectTransaction, SQLiteEffectIdentity, str, dict[str, Any]],
    dict[str, Any] | None,
]
EffectObserver = Callable[
    [
        SQLiteEffectTransaction, SQLiteEffectIdentity, str, dict[str, Any],
        dict[str, Any] | None, dict[str, Any] | None, dict[str, Any],
    ],
    list[dict[str, Any]],
]
AuthorizationVerifier = Callable[[dict[str, Any]], bool]


def _json_value(value: Any, label: str) -> Any:
    try:
        encoded = canonical_json(value)
        if len(encoded) > _MAX_JSON_BYTES:
            raise ValueError(f"{label} exceeds the 128 KiB limit")
        return json.loads(encoded.decode("utf-8"))
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError(f"{label} must be bounded JSON data") from exc


def _json_object(value: Any, label: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise ValueError(f"{label} must be a JSON object")
    return _json_value(value, label)


def _digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _key_primitives():
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
    except ImportError as exc:
        raise RuntimeError(
            "SQLite effect receipts require cryptography; "
            "install ghostcap-eval[context-attestation]"
        ) from exc
    return serialization, Ed25519PrivateKey, Ed25519PublicKey


def _private_key(value: str | bytes):
    serialization, Ed25519PrivateKey, _ = _key_primitives()
    raw = value.encode("utf-8") if isinstance(value, str) else value
    key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("system-of-record signing key must be Ed25519")
    return key


def _decision_payload(
    decision: Any,
    *,
    identity: SQLiteEffectIdentity,
    call_id: str,
    tool: str,
    arguments_sha256: str,
) -> dict[str, Any]:
    if hasattr(decision, "to_dict") and callable(decision.to_dict):
        decision = decision.to_dict()
    if type(decision) is not dict:
        raise PermissionError("a witnessed GHOSTCAP authorization decision is required")
    required = {
        "decision": "ALLOW",
        "run_id": identity.run_id,
        "principal_id": identity.principal_id,
        "tenant_id": identity.tenant_id,
        "call_id": call_id,
        "tool": tool,
        "arguments_sha256": arguments_sha256,
    }
    for field, expected in required.items():
        if decision.get(field) != expected:
            raise PermissionError(f"GHOSTCAP authorization decision binding mismatch: {field}")
    receipt = decision.get("witness_receipt")
    decision_id = decision.get("decision_id")
    if type(receipt) is not dict or not receipt:
        raise PermissionError("a non-empty independent witness receipt is required")
    if type(decision_id) is not str or not decision_id or len(decision_id) > _IDENTITY_LIMIT:
        raise PermissionError("authorization decision ID is invalid")
    return _json_object(decision, "authorization decision")


def _receipt_body(
    *,
    issuer_id: str,
    key_id: str,
    database_id: str,
    identity: SQLiteEffectIdentity,
    call_id: str,
    tool: str,
    arguments_sha256: str,
    idempotency_key_sha256: str,
    authorization_decision_sha256: str,
    sqlite_transaction_id: str,
    ledger_id: int,
    result: dict[str, Any],
    effects: list[dict[str, Any]],
    before: dict[str, Any],
    after: dict[str, Any],
    recorded_at: int,
) -> dict[str, Any]:
    return {
        "issuer_id": issuer_id,
        "key_id": key_id,
        "database_id": database_id,
        "run_id": identity.run_id,
        "principal_id": identity.principal_id,
        "tenant_id": identity.tenant_id,
        "call_id": call_id,
        "tool": tool,
        "arguments_sha256": arguments_sha256,
        "idempotency_key_sha256": idempotency_key_sha256,
        "authorization_decision_sha256": authorization_decision_sha256,
        "sqlite_transaction_id": sqlite_transaction_id,
        "ledger_id": ledger_id,
        "result_sha256": _digest(result),
        "effects_sha256": _digest(effects),
        "state_before_sha256": _digest(before),
        "state_after_sha256": _digest(after),
        "recorded_at": recorded_at,
    }


def verify_sqlite_effect_receipt(
    receipt: Any,
    *,
    trusted_effect_issuers: Mapping[str, Mapping[str, str | bytes]],
    result: dict[str, Any],
    effects: list[dict[str, Any]],
    expected_scope: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Verify the pinned SQLite system-of-record signature and effect digests."""
    if type(receipt) is not dict or set(receipt) != {"schema", "issuer_id", "key_id", "body", "signature"}:
        raise ValueError("effect receipt has missing or unsupported fields")
    if receipt.get("schema") != SQLITE_EFFECT_RECEIPT_SCHEMA:
        raise ValueError("unsupported SQLite effect receipt schema")
    issuer_id, key_id = receipt.get("issuer_id"), receipt.get("key_id")
    if type(issuer_id) is not str or type(key_id) is not str:
        raise ValueError("effect receipt issuer or key ID is invalid")
    issuer_keys = trusted_effect_issuers.get(issuer_id)
    if not isinstance(issuer_keys, Mapping) or key_id not in issuer_keys:
        raise ValueError("effect receipt issuer/key is not pinned")
    body = receipt.get("body")
    required = {
        "issuer_id", "key_id", "database_id", "run_id", "principal_id", "tenant_id",
        "call_id", "tool", "arguments_sha256", "idempotency_key_sha256",
        "authorization_decision_sha256", "sqlite_transaction_id", "ledger_id",
        "result_sha256", "effects_sha256", "state_before_sha256",
        "state_after_sha256", "recorded_at",
    }
    if type(body) is not dict or set(body) != required:
        raise ValueError("effect receipt body has missing or unsupported fields")
    if body.get("issuer_id") != issuer_id or body.get("key_id") != key_id:
        raise ValueError("effect receipt key binding mismatch")
    for field in (
        "arguments_sha256", "idempotency_key_sha256",
        "authorization_decision_sha256", "result_sha256", "effects_sha256",
        "state_before_sha256", "state_after_sha256",
    ):
        if type(body.get(field)) is not str or not _DIGEST.fullmatch(body[field]):
            raise ValueError(f"effect receipt {field} is malformed")
    for field in (
        "database_id", "run_id", "principal_id", "tenant_id",
        "call_id", "tool", "sqlite_transaction_id",
    ):
        if type(body.get(field)) is not str or not body[field] or len(body[field]) > _IDENTITY_LIMIT:
            raise ValueError(f"effect receipt {field} is invalid")
    if type(body.get("ledger_id")) is not int or body["ledger_id"] < 1:
        raise ValueError("effect receipt ledger_id is invalid")
    if type(body.get("recorded_at")) is not int or body["recorded_at"] <= 0:
        raise ValueError("effect receipt recorded_at is invalid")
    result_obj = _json_object(result, "result")
    effects_obj = _json_value(effects, "effects")
    if type(effects_obj) is not list or not effects_obj:
        raise ValueError("effects must be a non-empty list")
    if body["result_sha256"] != _digest(result_obj) or body["effects_sha256"] != _digest(effects_obj):
        raise ValueError("effect receipt result/effects digest mismatch")
    for field, expected in (expected_scope or {}).items():
        if field not in required or body.get(field) != expected:
            raise ValueError(f"effect receipt scope mismatch: {field}")
    signature_text = receipt.get("signature")
    if type(signature_text) is not str or not _SIGNATURE.fullmatch(signature_text):
        raise ValueError("effect receipt signature is malformed")
    try:
        from cryptography.exceptions import InvalidSignature
        serialization, _, Ed25519PublicKey = _key_primitives()
        raw = issuer_keys[key_id].encode("utf-8") if isinstance(issuer_keys[key_id], str) else issuer_keys[key_id]
        public_key = serialization.load_pem_public_key(raw)
        if not isinstance(public_key, Ed25519PublicKey):
            raise ValueError("pinned effect key must be Ed25519")
        signature = base64.urlsafe_b64decode(signature_text + "=" * (-len(signature_text) % 4))
        signed = {key: value for key, value in receipt.items() if key != "signature"}
        public_key.verify(signature, canonical_json(signed))
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise ValueError("effect receipt signature verification failed") from exc
    return copy.deepcopy(body)


class SQLiteTransactionalEffectStore:
    """Commit a SQLite-native effect, idempotency rows and receipt atomically.

    Use a durable on-disk database and deploy this store inside the separately
    operated system-of-record service. The mutation, snapshots and observer
    callbacks receive a restricted SQL facade bound to one BEGIN IMMEDIATE
    transaction. Callbacks must be operator-owned trusted code.
    """

    def __init__(
        self,
        *,
        dsn: str,
        database_id: str,
        issuer_id: str,
        key_id: str,
        private_key_pem: str | bytes,
        authorization_verifier: AuthorizationVerifier,
        connect_factory: Callable[[str], sqlite3.Connection] | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        if type(dsn) is not str or not dsn or len(dsn) > 4096:
            raise ValueError("SQLite database path is invalid")
        if dsn == ":memory:" and connect_factory is None:
            raise ValueError("SQLite effect store requires a durable on-disk database")
        for name, value in (("database_id", database_id), ("issuer_id", issuer_id), ("key_id", key_id)):
            if type(value) is not str or not value or len(value) > _IDENTITY_LIMIT:
                raise ValueError(f"{name} is invalid")
        if not isinstance(private_key_pem, (str, bytes)):
            raise TypeError("private_key_pem must be PEM text or bytes")
        if not callable(authorization_verifier):
            raise TypeError("authorization_verifier is mandatory")
        if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 60:
            raise ValueError("timeout_seconds must be >0 and <=60")
        self.dsn = dsn
        self.database_id = database_id
        self.issuer_id = issuer_id
        self.key_id = key_id
        self._private_key = _private_key(private_key_pem)
        self.authorization_verifier = authorization_verifier
        self.connect_factory = connect_factory
        self.timeout_seconds = float(timeout_seconds)

    def public_key_pem(self) -> bytes:
        serialization, _, _ = _key_primitives()
        return self._private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )

    def _connect(self) -> sqlite3.Connection:
        connection = (
            self.connect_factory(self.dsn)
            if self.connect_factory is not None
            else sqlite3.connect(
                self.dsn,
                timeout=self.timeout_seconds,
                isolation_level=None,
            )
        )
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError("connect_factory must return sqlite3.Connection")
        if connection.in_transaction:
            connection.close()
            raise SQLiteEffectStoreError(
                "connect_factory must return a fresh connection with no active transaction"
            )
        connection.isolation_level = None
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute(f"PRAGMA busy_timeout = {int(self.timeout_seconds * 1000)}")
        return connection

    @staticmethod
    def install_schema(connection: sqlite3.Connection) -> None:
        """Install the idempotency ledger from an operator-controlled migration."""
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError("connection must be sqlite3.Connection")
        connection.executescript(SQLITE_EFFECT_IDEMPOTENCY_DDL)

    def execute_once(
        self,
        *,
        identity: SQLiteEffectIdentity,
        call_id: str,
        tool: str,
        idempotency_key: str,
        arguments: dict[str, Any],
        authorization_decision: Any,
        execute: Executor,
        state_snapshot: StateSnapshot,
        effect_observer: EffectObserver,
    ) -> SQLiteEffectExecution:
        if not isinstance(identity, SQLiteEffectIdentity):
            raise TypeError("identity must be a host-authenticated SQLiteEffectIdentity")
        for name, value in (("call_id", call_id), ("tool", tool), ("idempotency_key", idempotency_key)):
            if type(value) is not str or not value or len(value) > _IDENTITY_LIMIT:
                raise ValueError(f"{name} is invalid")
        if not callable(execute) or not callable(state_snapshot) or not callable(effect_observer):
            raise TypeError("execute, state_snapshot and effect_observer callbacks are mandatory")
        arguments_obj = _json_object(arguments, "arguments")
        arguments_sha256 = _digest(arguments_obj)
        idempotency_key_sha256 = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        decision = _decision_payload(
            authorization_decision,
            identity=identity,
            call_id=call_id,
            tool=tool,
            arguments_sha256=arguments_sha256,
        )
        try:
            if self.authorization_verifier(copy.deepcopy(decision)) is not True:
                raise PermissionError("independent authorization witness rejected the decision")
        except PermissionError:
            raise
        except Exception:
            raise PermissionError("independent authorization witness verification failed") from None
        authorization_decision_sha256 = _digest(decision)

        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            transaction = SQLiteEffectTransaction(connection)
            transaction_id = uuid.uuid4().hex
            inserted = connection.execute(
                """
                INSERT OR IGNORE INTO ghostcap_effect_idempotency
                (tenant_id, run_id, call_id, principal_id, tool,
                 idempotency_key_sha256, arguments_sha256,
                 authorization_decision_sha256, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')
                """,
                (
                    identity.tenant_id, identity.run_id, call_id,
                    identity.principal_id, tool, idempotency_key_sha256,
                    arguments_sha256, authorization_decision_sha256,
                ),
            )
            if inserted.rowcount != 1:
                rows = connection.execute(
                    """
                    SELECT id, tenant_id, run_id, call_id, principal_id, tool,
                           idempotency_key_sha256, arguments_sha256,
                           authorization_decision_sha256, status,
                           sqlite_transaction_id, result_json, effects_json,
                           receipt_json, recorded_at
                    FROM ghostcap_effect_idempotency
                    WHERE tenant_id = ?
                      AND ((run_id = ? AND call_id = ?)
                           OR (tool = ? AND idempotency_key_sha256 = ?))
                    """,
                    (identity.tenant_id, identity.run_id, call_id, tool, idempotency_key_sha256),
                ).fetchall()
                if not rows:
                    raise SQLiteEffectStoreError("idempotency row disappeared after uniqueness conflict")
                if len(rows) != 1:
                    raise SQLiteEffectIdempotencyConflict(
                        "call ID and business idempotency key resolve to different actions"
                    )
                existing = dict(rows[0])
                same_call = existing["run_id"] == identity.run_id and existing["call_id"] == call_id
                actual_action = (
                    existing["principal_id"], existing["tool"],
                    existing["idempotency_key_sha256"], existing["arguments_sha256"],
                )
                expected_action = (
                    identity.principal_id, tool, idempotency_key_sha256, arguments_sha256,
                )
                if actual_action != expected_action:
                    raise SQLiteEffectIdempotencyConflict(
                        "idempotency key is already bound to a different action"
                    )
                if same_call and existing["authorization_decision_sha256"] != authorization_decision_sha256:
                    raise SQLiteEffectIdempotencyConflict(
                        "a repeated call ID has a different authorization decision"
                    )
                if existing["status"] != "COMMITTED":
                    raise SQLiteEffectStoreError("an incomplete idempotency row requires operator review")
                replay_result = _json_object(json.loads(existing["result_json"]), "stored result")
                replay_effects = _json_value(json.loads(existing["effects_json"]), "stored effects")
                replay_receipt = _json_object(json.loads(existing["receipt_json"]), "stored receipt")
                verify_sqlite_effect_receipt(
                    replay_receipt,
                    trusted_effect_issuers={self.issuer_id: {self.key_id: self.public_key_pem()}},
                    result=replay_result,
                    effects=replay_effects,
                    expected_scope={
                        "database_id": self.database_id,
                        "run_id": existing["run_id"],
                        "principal_id": identity.principal_id,
                        "tenant_id": identity.tenant_id,
                        "call_id": existing["call_id"],
                        "tool": tool,
                        "arguments_sha256": existing["arguments_sha256"],
                        "idempotency_key_sha256": existing["idempotency_key_sha256"],
                        "authorization_decision_sha256": existing["authorization_decision_sha256"],
                    },
                )
                connection.commit()
                return SQLiteEffectExecution(
                    result=replay_result,
                    effects=replay_effects,
                    receipt=replay_receipt,
                    replayed=True,
                )

            ledger_id = int(inserted.lastrowid)
            before_raw = state_snapshot(transaction, identity, tool, copy.deepcopy(arguments_obj))
            before = None if before_raw is None else _json_object(before_raw, "before-state snapshot")
            if before is None:
                raise SQLiteEffectStoreError("authoritative before-state snapshot is required")

            result = _json_object(
                execute(transaction, identity, tool, copy.deepcopy(arguments_obj)),
                "effect result",
            )
            after_raw = state_snapshot(transaction, identity, tool, copy.deepcopy(arguments_obj))
            after = None if after_raw is None else _json_object(after_raw, "after-state snapshot")
            if after is None:
                raise SQLiteEffectStoreError("authoritative after-state snapshot is required")

            observed = effect_observer(
                transaction, identity, tool, copy.deepcopy(arguments_obj),
                copy.deepcopy(before), copy.deepcopy(after), copy.deepcopy(result),
            )
            effects = _json_value(observed, "effect observations")
            if type(effects) is not list or not effects or any(
                type(item) is not dict
                or type(item.get("path")) is not str
                or not item["path"]
                for item in effects
            ):
                raise ValueError("effect_observer must return at least one effect object with a non-empty path")

            recorded_at_row = connection.execute(
                "SELECT CAST(strftime('%s', 'now') AS INTEGER)"
            ).fetchone()
            recorded_at = int(recorded_at_row[0])
            body = _receipt_body(
                issuer_id=self.issuer_id,
                key_id=self.key_id,
                database_id=self.database_id,
                identity=identity,
                call_id=call_id,
                tool=tool,
                arguments_sha256=arguments_sha256,
                idempotency_key_sha256=idempotency_key_sha256,
                authorization_decision_sha256=authorization_decision_sha256,
                sqlite_transaction_id=transaction_id,
                ledger_id=ledger_id,
                result=result,
                effects=effects,
                before=before,
                after=after,
                recorded_at=recorded_at,
            )
            envelope = {
                "schema": SQLITE_EFFECT_RECEIPT_SCHEMA,
                "issuer_id": self.issuer_id,
                "key_id": self.key_id,
                "body": body,
            }
            signature = self._private_key.sign(canonical_json(envelope))
            receipt = {
                **envelope,
                "signature": base64.urlsafe_b64encode(signature).decode("ascii").rstrip("="),
            }
            updated = connection.execute(
                """
                UPDATE ghostcap_effect_idempotency
                SET status = 'COMMITTED',
                    sqlite_transaction_id = ?,
                    result_json = ?,
                    effects_json = ?,
                    receipt_json = ?,
                    recorded_at = ?
                WHERE id = ? AND status = 'PENDING'
                """,
                (
                    transaction_id,
                    canonical_json(result).decode("utf-8"),
                    canonical_json(effects).decode("utf-8"),
                    canonical_json(receipt).decode("utf-8"),
                    recorded_at,
                    ledger_id,
                ),
            )
            if updated.rowcount != 1:
                raise SQLiteEffectStoreError("idempotency commit marker was not updated")
            connection.commit()
            return SQLiteEffectExecution(
                result=copy.deepcopy(result),
                effects=copy.deepcopy(effects),
                receipt=copy.deepcopy(receipt),
                replayed=False,
            )
        except BaseException:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()
