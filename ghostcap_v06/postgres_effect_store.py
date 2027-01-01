"""Transactional PostgreSQL effect recording for GHOSTCAP.

The business mutation, idempotency row, observed before/after state and signed
receipt are committed in one PostgreSQL transaction. This only gives atomic
idempotency for effects performed in that same database transaction; it does
not make arbitrary network calls or other systems transactional.

For operational independence, deploy this module inside a separately operated
system-of-record service/process. Keep its database credentials and Ed25519
private key outside the agent runtime. This library cannot attest that the
process, host, credentials or network path are actually separate.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .context_attestation import canonical_json


POSTGRES_EFFECT_RECEIPT_SCHEMA = "ghostcap-system-of-record-effect-ed25519-v1"
_IDENTITY_LIMIT = 256
_MAX_JSON_BYTES = 131072
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_SIGNATURE = re.compile(r"^[A-Za-z0-9_-]{80,100}$")

# Run this as an operator-controlled migration using a dedicated schema owner.
# Runtime roles should receive only the minimum required privileges.
POSTGRES_EFFECT_IDEMPOTENCY_DDL = """
CREATE TABLE IF NOT EXISTS public.ghostcap_effect_idempotency (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    call_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    idempotency_key_sha256 CHAR(64) NOT NULL,
    arguments_sha256 CHAR(64) NOT NULL,
    authorization_decision_sha256 CHAR(64) NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'COMMITTED')),
    result_json JSONB,
    effects_json JSONB,
    receipt_json JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    recorded_at TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, run_id, call_id),
    UNIQUE (tenant_id, tool, idempotency_key_sha256),
    CHECK (
        (status = 'PENDING' AND result_json IS NULL AND effects_json IS NULL
         AND receipt_json IS NULL AND recorded_at IS NULL)
        OR
        (status = 'COMMITTED' AND result_json IS NOT NULL AND effects_json IS NOT NULL
         AND receipt_json IS NOT NULL AND recorded_at IS NOT NULL)
    )
)
"""


class PostgresEffectStoreError(RuntimeError):
    """The system-of-record effect cannot be safely observed or committed."""


class PostgresEffectIdempotencyConflict(PostgresEffectStoreError):
    """A stable idempotency key was reused for a different action."""


@dataclass(frozen=True)
class PostgresEffectIdentity:
    """Identity resolved by the authenticated host, never by model arguments."""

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
class PostgresEffectExecution:
    result: dict[str, Any]
    effects: list[dict[str, Any]]
    receipt: dict[str, Any]
    replayed: bool


AuthorizationVerifier = Callable[[dict[str, Any]], bool]
Executor = Callable[[Any, PostgresEffectIdentity, str, dict[str, Any]], dict[str, Any]]
StateSnapshot = Callable[[Any, PostgresEffectIdentity, str, dict[str, Any]], dict[str, Any] | None]
EffectObserver = Callable[
    [Any, PostgresEffectIdentity, str, dict[str, Any],
     dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]],
    list[dict[str, Any]],
]


def _json_value(value: Any, label: str) -> Any:
    try:
        encoded = canonical_json(value)
        if len(encoded) > _MAX_JSON_BYTES:
            raise ValueError(f"{label} exceeds the 128 KiB limit")
        detached = json.loads(encoded.decode("utf-8"))
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError(f"{label} must be bounded JSON data") from exc
    return detached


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
            "PostgreSQL effect receipts require cryptography; "
            "install ghostcap-eval[postgres-context-issuer]"
        ) from exc
    return serialization, Ed25519PrivateKey, Ed25519PublicKey


def _private_key(value: str | bytes):
    serialization, Ed25519PrivateKey, _ = _key_primitives()
    raw = value.encode("utf-8") if isinstance(value, str) else value
    key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("system-of-record signing key must be Ed25519")
    return key


def _row_dict(cursor: Any, row: Any) -> dict[str, Any]:
    if isinstance(row, Mapping):
        return dict(row)
    names = []
    for item in cursor.description or ():
        name = getattr(item, "name", None)
        if name is None:
            name = item[0]
        names.append(name)
    if not names or len(names) != len(row):
        raise PostgresEffectStoreError("PostgreSQL returned an unexpected idempotency row")
    return dict(zip(names, row))


def _decision_payload(
    decision: Any,
    *,
    identity: PostgresEffectIdentity,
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
    witness_receipt = decision.get("witness_receipt")
    decision_id = decision.get("decision_id")
    if type(witness_receipt) is not dict or not witness_receipt:
        raise PermissionError("a non-empty independent witness receipt is required")
    if type(decision_id) is not str or not decision_id or len(decision_id) > 256:
        raise PermissionError("authorization decision ID is invalid")
    return _json_object(decision, "authorization decision")


def _receipt_body(
    *,
    issuer_id: str,
    key_id: str,
    identity: PostgresEffectIdentity,
    call_id: str,
    tool: str,
    arguments_sha256: str,
    idempotency_key_sha256: str,
    authorization_decision_sha256: str,
    database_name: str,
    transaction_id: str,
    result: dict[str, Any],
    effects: list[dict[str, Any]],
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    recorded_at: int,
) -> dict[str, Any]:
    return {
        "issuer_id": issuer_id,
        "key_id": key_id,
        "run_id": identity.run_id,
        "principal_id": identity.principal_id,
        "tenant_id": identity.tenant_id,
        "call_id": call_id,
        "tool": tool,
        "arguments_sha256": arguments_sha256,
        "idempotency_key_sha256": idempotency_key_sha256,
        "authorization_decision_sha256": authorization_decision_sha256,
        "database_name": database_name,
        "postgres_transaction_id": transaction_id,
        "result_sha256": _digest(result),
        "effects_sha256": _digest(effects),
        "state_before_sha256": None if before is None else _digest(before),
        "state_after_sha256": None if after is None else _digest(after),
        "recorded_at": recorded_at,
    }


def verify_postgres_effect_receipt(
    receipt: Any,
    *,
    trusted_effect_issuers: Mapping[str, Mapping[str, str | bytes]],
    result: dict[str, Any],
    effects: list[dict[str, Any]],
    expected_scope: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Verify a pinned system-of-record signature and exact result/effect digests.

    Pin issuer public keys out of band. This proves that the pinned signer made
    the claim; operational trust still depends on the signer reading the real
    authoritative system of record.
    """
    if type(receipt) is not dict or set(receipt) != {"schema", "issuer_id", "key_id", "body", "signature"}:
        raise ValueError("effect receipt has missing or unsupported fields")
    if receipt.get("schema") != POSTGRES_EFFECT_RECEIPT_SCHEMA:
        raise ValueError("unsupported system-of-record receipt schema")
    issuer_id, key_id = receipt.get("issuer_id"), receipt.get("key_id")
    if type(issuer_id) is not str or type(key_id) is not str:
        raise ValueError("effect receipt issuer or key ID is invalid")
    issuer_keys = trusted_effect_issuers.get(issuer_id)
    if not isinstance(issuer_keys, Mapping) or key_id not in issuer_keys:
        raise ValueError("effect receipt issuer/key is not pinned")
    body = receipt.get("body")
    required_fields = {
        "issuer_id", "key_id", "run_id", "principal_id", "tenant_id", "call_id",
        "tool", "arguments_sha256", "idempotency_key_sha256", "authorization_decision_sha256",
        "database_name", "postgres_transaction_id", "result_sha256",
        "effects_sha256", "state_before_sha256", "state_after_sha256", "recorded_at",
    }
    if type(body) is not dict or set(body) != required_fields:
        raise ValueError("effect receipt body has missing or unsupported fields")
    if body.get("issuer_id") != issuer_id or body.get("key_id") != key_id:
        raise ValueError("effect receipt key binding mismatch")
    for field in ("arguments_sha256", "idempotency_key_sha256", "authorization_decision_sha256", "result_sha256", "effects_sha256"):
        if type(body.get(field)) is not str or not _DIGEST.fullmatch(body[field]):
            raise ValueError(f"effect receipt {field} is malformed")
    for field in ("state_before_sha256", "state_after_sha256"):
        value = body.get(field)
        if value is not None and (type(value) is not str or not _DIGEST.fullmatch(value)):
            raise ValueError(f"effect receipt {field} is malformed")
    if type(body.get("recorded_at")) is not int or body["recorded_at"] <= 0:
        raise ValueError("effect receipt recorded_at is invalid")
    result_obj = _json_object(result, "result")
    effects_obj = _json_value(effects, "effects")
    if type(effects_obj) is not list:
        raise ValueError("effects must be a list")
    if body["result_sha256"] != _digest(result_obj) or body["effects_sha256"] != _digest(effects_obj):
        raise ValueError("effect receipt result/effects digest mismatch")
    for field, expected in (expected_scope or {}).items():
        if field not in required_fields or body.get(field) != expected:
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


class PostgresTransactionalEffectStore:
    """Commit one database-native effect, idempotency record and receipt atomically.

    The execute callback MUST perform only mutations in the same PostgreSQL
    transaction passed to it. It must not call external APIs, publish messages,
    or commit independently. Use the target system's own idempotency contract
    for effects that cannot participate in this transaction.
    """

    def __init__(
        self,
        *,
        dsn: str,
        issuer_id: str,
        key_id: str,
        private_key_pem: str | bytes,
        authorization_verifier: AuthorizationVerifier,
        connect_factory: Callable[[str], Any] | None = None,
    ) -> None:
        if type(dsn) is not str or not dsn or len(dsn) > 4096:
            raise ValueError("PostgreSQL DSN is invalid")
        for name, value in (("issuer_id", issuer_id), ("key_id", key_id)):
            if type(value) is not str or not value or len(value) > 128:
                raise ValueError(f"{name} is invalid")
        if not isinstance(private_key_pem, (str, bytes)):
            raise TypeError("private_key_pem must be PEM text or bytes")
        if not callable(authorization_verifier):
            raise TypeError("authorization_verifier is mandatory and must verify the separate witness receipt")
        self.dsn = dsn
        self.issuer_id = issuer_id
        self.key_id = key_id
        self._private_key = _private_key(private_key_pem)
        self.authorization_verifier = authorization_verifier
        self.connect_factory = connect_factory

    def public_key_pem(self) -> bytes:
        serialization, _, _ = _key_primitives()
        return self._private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )

    def _connect(self):
        if self.connect_factory is not None:
            return self.connect_factory(self.dsn)
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                "install ghostcap-eval[postgres-context-issuer] for PostgreSQL effect storage"
            ) from exc
        return psycopg.connect(self.dsn, autocommit=True)

    @staticmethod
    def install_schema(connection: Any) -> None:
        """Install the idempotency table; invoke only from an operator migration."""
        connection.execute(POSTGRES_EFFECT_IDEMPOTENCY_DDL)

    def execute_once(
        self,
        *,
        identity: PostgresEffectIdentity,
        call_id: str,
        tool: str,
        idempotency_key: str,
        arguments: dict[str, Any],
        authorization_decision: Any,
        execute: Executor,
        state_snapshot: StateSnapshot,
        effect_observer: EffectObserver,
    ) -> PostgresEffectExecution:
        if not isinstance(identity, PostgresEffectIdentity):
            raise TypeError("identity must be a host-authenticated PostgresEffectIdentity")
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
            witness_verified = self.authorization_verifier(copy.deepcopy(decision))
        except Exception:
            raise PermissionError("independent authorization witness verification failed") from None
        if witness_verified is not True:
            raise PermissionError("independent authorization witness rejected the decision")
        authorization_decision_sha256 = _digest(decision)

        connection = self._connect()
        cursor = None
        try:
            with connection.transaction():
                cursor = connection.cursor()
                cursor.execute(
                    """
                    INSERT INTO public.ghostcap_effect_idempotency
                    (tenant_id, run_id, call_id, principal_id, tool, idempotency_key_sha256,
                     arguments_sha256, authorization_decision_sha256, status)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'PENDING')
                    ON CONFLICT DO NOTHING
                    RETURNING call_id
                    """,
                    (
                        identity.tenant_id, identity.run_id, call_id,
                        identity.principal_id, tool, idempotency_key_sha256,
                        arguments_sha256, authorization_decision_sha256,
                    ),
                )
                inserted = cursor.fetchone() is not None
                if not inserted:
                    cursor.execute(
                        """
                        SELECT tenant_id, run_id, call_id, principal_id, tool,
                               idempotency_key_sha256, arguments_sha256,
                               authorization_decision_sha256, status,
                               result_json, effects_json, receipt_json
                        FROM public.ghostcap_effect_idempotency
                        WHERE tenant_id = %s
                          AND ((run_id = %s AND call_id = %s)
                               OR (tool = %s AND idempotency_key_sha256 = %s))
                        FOR UPDATE
                        """,
                        (
                            identity.tenant_id, identity.run_id, call_id,
                            tool, idempotency_key_sha256,
                        ),
                    )
                    rows = cursor.fetchall()
                    if not rows:
                        raise PostgresEffectStoreError("idempotency row disappeared after conflict")
                    if len(rows) != 1:
                        raise PostgresEffectIdempotencyConflict(
                            "call ID and business idempotency key resolve to different actions"
                        )
                    existing = _row_dict(cursor, rows[0])
                    same_call = (
                        existing["run_id"] == identity.run_id
                        and existing["call_id"] == call_id
                    )
                    expected_action = (
                        identity.principal_id, tool, idempotency_key_sha256, arguments_sha256,
                    )
                    actual_action = (
                        existing["principal_id"], existing["tool"],
                        existing["idempotency_key_sha256"], existing["arguments_sha256"],
                    )
                    if actual_action != expected_action:
                        raise PostgresEffectIdempotencyConflict(
                            "idempotency key is already bound to a different action"
                        )
                    if same_call and existing["authorization_decision_sha256"] != authorization_decision_sha256:
                        raise PostgresEffectIdempotencyConflict(
                            "a repeated call ID has a different authorization decision"
                        )
                    if existing["status"] != "COMMITTED":
                        raise PostgresEffectStoreError("an incomplete idempotency row requires operator review")
                    replay_result = _json_object(existing["result_json"], "stored result")
                    replay_effects = _json_value(existing["effects_json"], "stored effects")
                    replay_receipt = _json_object(existing["receipt_json"], "stored receipt")
                    verify_postgres_effect_receipt(
                        replay_receipt,
                        trusted_effect_issuers={self.issuer_id: {self.key_id: self.public_key_pem()}},
                        result=replay_result,
                        effects=replay_effects,
                        expected_scope={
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
                    return PostgresEffectExecution(
                        result=replay_result,
                        effects=replay_effects,
                        receipt=replay_receipt,
                        replayed=True,
                    )

                cursor.execute("SELECT current_database(), txid_current()::text")
                database_name, transaction_id = cursor.fetchone()
                before_raw = state_snapshot(connection, identity, tool, copy.deepcopy(arguments_obj))
                before = None if before_raw is None else _json_object(before_raw, "before-state snapshot")

                result = _json_object(
                    execute(connection, identity, tool, copy.deepcopy(arguments_obj)),
                    "effect result",
                )
                after_raw = state_snapshot(connection, identity, tool, copy.deepcopy(arguments_obj))
                after = None if after_raw is None else _json_object(after_raw, "after-state snapshot")
                if before is None or after is None:
                    raise PostgresEffectStoreError("authoritative before/after state snapshots are required")
                observed = effect_observer(
                    connection,
                    identity,
                    tool,
                    copy.deepcopy(arguments_obj),
                    copy.deepcopy(before),
                    copy.deepcopy(after),
                    copy.deepcopy(result),
                )
                effects_value = _json_value(observed, "effect observations")
                if type(effects_value) is not list or not effects_value or any(
                    type(item) is not dict
                    or type(item.get("path")) is not str
                    or not item["path"]
                    for item in effects_value
                ):
                    raise ValueError("effect_observer must return at least one effect object with a non-empty path")
                cursor.execute("SELECT floor(extract(epoch FROM clock_timestamp()))::bigint")
                recorded_at = int(cursor.fetchone()[0])
                body = _receipt_body(
                    issuer_id=self.issuer_id,
                    key_id=self.key_id,
                    identity=identity,
                    call_id=call_id,
                    tool=tool,
                    arguments_sha256=arguments_sha256,
                    idempotency_key_sha256=idempotency_key_sha256,
                    authorization_decision_sha256=authorization_decision_sha256,
                    database_name=str(database_name),
                    transaction_id=str(transaction_id),
                    result=result,
                    effects=effects_value,
                    before=before,
                    after=after,
                    recorded_at=recorded_at,
                )
                envelope = {
                    "schema": POSTGRES_EFFECT_RECEIPT_SCHEMA,
                    "issuer_id": self.issuer_id,
                    "key_id": self.key_id,
                    "body": body,
                }
                signature = self._private_key.sign(canonical_json(envelope))
                receipt = {
                    **envelope,
                    "signature": base64.urlsafe_b64encode(signature).decode("ascii").rstrip("="),
                }
                cursor.execute(
                    """
                    UPDATE public.ghostcap_effect_idempotency
                    SET status = 'COMMITTED',
                        result_json = %s::jsonb,
                        effects_json = %s::jsonb,
                        receipt_json = %s::jsonb,
                        recorded_at = to_timestamp(%s)
                    WHERE tenant_id = %s AND run_id = %s AND call_id = %s
                      AND status = 'PENDING'
                    """,
                    (
                        canonical_json(result).decode("utf-8"),
                        canonical_json(effects_value).decode("utf-8"),
                        canonical_json(receipt).decode("utf-8"),
                        recorded_at,
                        identity.tenant_id, identity.run_id, call_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise PostgresEffectStoreError("idempotency commit marker was not updated")
            return PostgresEffectExecution(
                result=copy.deepcopy(result),
                effects=copy.deepcopy(effects_value),
                receipt=copy.deepcopy(receipt),
                replayed=False,
            )
        finally:
            if cursor is not None:
                try:
                    cursor.close()
                except Exception:
                    pass
            try:
                connection.close()
            except Exception:
                pass
