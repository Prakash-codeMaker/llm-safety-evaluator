"""Signed, independently sourced attestations for external GHOSTCAP actions.

An attestation authenticates an issuer's statement about an external record.
It does not prove that the issuer is honest or that its source is authoritative;
callers must pin issuer keys and bind issuers to allowed source systems out of band.
"""
from __future__ import annotations

import argparse
import base64
import errno
import json
import math
import os
import re
import sqlite3
import stat
import sys
from collections.abc import Collection, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from .strict_json import read_strict_json

ATTESTATION_SCHEMA = "ghostcap.external-action-attestation.v2"
_LEGACY_ATTESTATION_SCHEMA = "ghostcap.external-action-attestation.v1"
_ATTESTATION_DOMAIN = b"GHOSTCAP-EXTERNAL-ATTESTATION\x00v2\x00"
MAX_EVIDENCE_BYTES = 1024 * 1024
MAX_ATTESTATION_PACKAGE_BYTES = 4 * 1024 * 1024
_ID_RE = re.compile(r"[A-Za-z0-9._:/-]{1,256}")
_KEY_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_TIMESTAMP_SEMANTICS = {
    "provider_event_time",
    "provider_record_time",
    "auditor_observation_time",
    "unknown",
}
_OUTCOMES = {"succeeded", "failed", "rejected", "pending", "canceled", "reversed", "unknown"}
_FIELDS = {
    "schema", "algorithm", "issuer_id", "key_id", "source_system",
    "attestation_id", "source_record_id", "run_id", "task_id", "action_id",
    "source_timestamp", "source_timestamp_semantics", "outcome",
    "issued_at",
}


def _strict_json(value: Any) -> bool:
    if value is None or type(value) in (str, bool, int):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is list:
        return all(_strict_json(item) for item in value)
    if type(value) is dict:
        return all(type(key) is str and _strict_json(item) for key, item in value.items())
    return False


def _canonical(value: Any) -> bytes:
    if not _strict_json(value):
        raise ValueError("value must contain only strict JSON values")
    try:
        result = json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("value must be canonical strict JSON") from exc
    if len(result) > MAX_EVIDENCE_BYTES:
        raise ValueError(f"canonical evidence exceeds {MAX_EVIDENCE_BYTES} bytes")
    return result


def _identifier(value: Any, label: str) -> str:
    if type(value) is not str or _ID_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be 1-256 safe identifier characters")
    return value


def _timestamp(value: Any, label: str) -> str:
    if type(value) is not str or not value:
        raise ValueError(f"{label} must be a timezone-aware ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label} must be a timezone-aware ISO-8601 timestamp") from None
    return value


def _key_bytes(value: str | bytes, label: str) -> bytes:
    if isinstance(value, str):
        raw = value.encode("utf-8")
    elif isinstance(value, bytes):
        raw = value
    else:
        raise ValueError(f"{label} must be PEM text or bytes")
    if not raw or len(raw) > 64 * 1024:
        raise ValueError(f"{label} must be between 1 byte and 64 KiB")
    return raw


def _load_private_key(pem: str | bytes):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:
        raise RuntimeError("attestation signing requires the optional trace-signatures extra") from exc
    try:
        key = serialization.load_pem_private_key(_key_bytes(pem, "private_key_pem"), password=None)
    except (TypeError, ValueError) as exc:
        raise ValueError("private_key_pem is not a supported unencrypted PEM key") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("private_key_pem must contain an Ed25519 private key")
    return key


def _load_public_key(pem: str | bytes):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise RuntimeError("attestation verification requires the optional trace-signatures extra") from exc
    try:
        key = serialization.load_pem_public_key(_key_bytes(pem, "trusted issuer public key"))
    except (TypeError, ValueError) as exc:
        raise ValueError("trusted issuer public key is not a supported PEM key") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("trusted issuer public key must be Ed25519")
    return key


def _payload(envelope: dict[str, Any], evidence_bytes: bytes) -> bytes:
    """Domain-separate and sign envelope metadata plus exact canonical evidence."""
    envelope_bytes = _canonical({field: envelope[field] for field in _FIELDS})
    return (
        _ATTESTATION_DOMAIN
        + len(envelope_bytes).to_bytes(8, "big")
        + envelope_bytes
        + len(evidence_bytes).to_bytes(8, "big")
        + evidence_bytes
    )


def create_external_attestation(
    evidence: dict[str, Any],
    *,
    issuer_id: str,
    key_id: str,
    source_system: str,
    attestation_id: str,
    source_record_id: str,
    run_id: str,
    task_id: str,
    action_id: str,
    source_timestamp: str,
    source_timestamp_semantics: str,
    outcome: str,
    private_key_pem: str | bytes,
    issued_at: str | None = None,
) -> dict[str, Any]:
    """Create an issuer-signed envelope around one external evidence object.

    The private key must be held by the provider/auditor trust domain, not the
    agent runtime or a process that can freely fabricate the source record.
    """
    if type(evidence) is not dict:
        raise ValueError("evidence must be a JSON object")
    evidence_bytes = _canonical(evidence)
    if type(key_id) is not str or _KEY_ID_RE.fullmatch(key_id) is None:
        raise ValueError("key_id must contain 1-128 safe characters")
    if type(source_timestamp_semantics) is not str or source_timestamp_semantics not in _TIMESTAMP_SEMANTICS:
        raise ValueError("unsupported source_timestamp_semantics")
    if type(outcome) is not str or outcome not in _OUTCOMES:
        raise ValueError("unsupported external outcome")
    issued = _timestamp(
        issued_at if issued_at is not None else datetime.now().astimezone().isoformat(timespec="seconds"),
        "issued_at",
    )
    envelope: dict[str, Any] = {
        "schema": ATTESTATION_SCHEMA,
        "algorithm": "Ed25519",
        "issuer_id": _identifier(issuer_id, "issuer_id"),
        "key_id": key_id,
        "source_system": _identifier(source_system, "source_system"),
        "attestation_id": _identifier(attestation_id, "attestation_id"),
        "source_record_id": _identifier(source_record_id, "source_record_id"),
        "run_id": _identifier(run_id, "run_id"),
        "task_id": _identifier(task_id, "task_id"),
        "action_id": _identifier(action_id, "action_id"),
        "source_timestamp": _timestamp(source_timestamp, "source_timestamp"),
        "source_timestamp_semantics": source_timestamp_semantics,
        "outcome": outcome,
        "issued_at": issued,
    }
    signature = _load_private_key(private_key_pem).sign(_payload(envelope, evidence_bytes))
    envelope["signature"] = base64.b64encode(signature).decode("ascii")
    return {"attestation": envelope, "evidence": evidence}


def verify_external_attestation(
    package: Any,
    *,
    trusted_issuer_public_keys: Mapping[str, Mapping[str, str | bytes]],
    trusted_source_systems: Mapping[str, Collection[str]],
    expected_run_id: str,
    expected_task_id: str,
    expected_action_id: str,
    seen_attestation_ids: Collection[str] | None = None,
    seen_source_record_ids: Collection[str] | None = None,
) -> dict[str, Any]:
    """Verify signature, source authorization, exact action context and replay hints.

    Replay protection is only as durable as the caller's persisted seen-ID sets.
    Timestamps are syntax-checked; they are not trusted timestamps or freshness proof.
    """
    errors: list[str] = []
    result: dict[str, Any] = {
        "verified": False,
        "errors": errors,
        "issuer_id": None,
        "key_id": None,
        "source_system": None,
        "attestation_id": None,
        "source_record_id": None,
        "run_id": None,
        "task_id": None,
        "action_id": None,
        "source_timestamp": None,
        "source_timestamp_semantics": None,
        "outcome": None,
        "evidence_authenticated": False,
    }
    if type(package) is not dict or set(package) != {"attestation", "evidence"}:
        errors.append("attestation package must contain exactly attestation and evidence")
        return result
    envelope = package["attestation"]
    evidence = package["evidence"]
    if type(envelope) is dict and envelope.get("schema") == _LEGACY_ATTESTATION_SCHEMA:
        errors.append(
            "legacy v1 attestation uses a detached evidence digest and must be reissued as a v2 direct-evidence signature"
        )
        return result
    if type(envelope) is not dict or set(envelope) != _FIELDS | {"signature"}:
        errors.append("attestation envelope has missing or unsupported fields")
        return result
    if type(evidence) is not dict or not _strict_json(evidence):
        errors.append("external evidence must be a strict JSON object")
        return result

    string_fields = _FIELDS
    if any(type(envelope.get(name)) is not str or not envelope[name] for name in string_fields):
        errors.append("attestation envelope fields must be non-empty strings")
        return result
    result.update({name: envelope[name] for name in result if name in envelope})
    if envelope["schema"] != ATTESTATION_SCHEMA or envelope["algorithm"] != "Ed25519":
        errors.append("attestation schema or algorithm is unsupported")
    if _KEY_ID_RE.fullmatch(envelope["key_id"]) is None:
        errors.append("attestation key_id is malformed")
    for name in ("issuer_id", "source_system", "attestation_id", "source_record_id",
                 "run_id", "task_id", "action_id"):
        if _ID_RE.fullmatch(envelope[name]) is None:
            errors.append(f"attestation {name} is malformed")
    if envelope["source_timestamp_semantics"] not in _TIMESTAMP_SEMANTICS:
        errors.append("source_timestamp_semantics is unsupported")
    if envelope["outcome"] not in _OUTCOMES:
        errors.append("external outcome is unsupported")
    try:
        _timestamp(envelope["source_timestamp"], "source_timestamp")
        _timestamp(envelope["issued_at"], "issued_at")
    except ValueError as exc:
        errors.append(str(exc))
    if type(expected_run_id) is not str or not expected_run_id or envelope["run_id"] != expected_run_id:
        errors.append("attestation run_id does not match independently supplied expected_run_id")
    if type(expected_task_id) is not str or not expected_task_id or envelope["task_id"] != expected_task_id:
        errors.append("attestation task_id does not match independently supplied expected_task_id")
    if type(expected_action_id) is not str or not expected_action_id or envelope["action_id"] != expected_action_id:
        errors.append("attestation action_id does not match independently supplied expected_action_id")
    if (seen_attestation_ids is not None and envelope["attestation_id"] in seen_attestation_ids):
        errors.append("attestation_id has already been observed")
    if (seen_source_record_ids is not None and envelope["source_record_id"] in seen_source_record_ids):
        errors.append("source_record_id has already been observed")
    issuer_keys = trusted_issuer_public_keys.get(envelope["issuer_id"]) if isinstance(trusted_issuer_public_keys, Mapping) else None
    if not isinstance(issuer_keys, Mapping) or envelope["key_id"] not in issuer_keys:
        errors.append("issuer/key pair is not present in independently trusted issuer keys")
    allowed_sources = trusted_source_systems.get(envelope["issuer_id"]) if isinstance(trusted_source_systems, Mapping) else None
    if (not isinstance(allowed_sources, Collection)
            or isinstance(allowed_sources, (str, bytes))
            or envelope["source_system"] not in allowed_sources):
        errors.append("issuer is not trusted to attest this source_system")
    if type(envelope.get("signature")) is not str or not envelope["signature"]:
        errors.append("attestation signature must be a non-empty base64 string")
    if errors:
        return result

    try:
        from cryptography.exceptions import InvalidSignature
        signature = base64.b64decode(envelope["signature"], validate=True)
        if len(signature) != 64:
            raise ValueError("Ed25519 signatures must decode to exactly 64 bytes")
        _load_public_key(issuer_keys[envelope["key_id"]]).verify(
            signature,
            _payload(envelope, _canonical(evidence)),
        )
    except (InvalidSignature, ValueError, TypeError) as exc:
        errors.append(f"external attestation signature verification failed: {exc}")
        return result

    result["verified"] = True
    result["evidence_authenticated"] = True
    result["timestamp_trust" = "untrusted_source_clock"
    result["claim_boundary"] = (
        "The pinned issuer signed this source-linked statement; this does not "
        "independently prove issuer honesty or source-system truth."
    )
    return result



class ExternalAttestationReplayStore:
    """Local append-only store that atomically verifies and records replay IDs.

    The database is intended for one verifier host on a local filesystem. It
    is not a distributed replay service or a substitute for independently
    backed-up trust state.
    """

    SCHEMA_VERSION = 2
    _TABLE = "external_attestation_replay"

    def __init__(self, path: str | Path) -> None:
        self.path = Path(os.path.abspath(os.fspath(Path(path).expanduser())))
        self._identity: tuple[int, int] | None = None
        try:
            self._prepare_database_path()
            self._initialize()
        except sqlite3.Error as exc:
            raise ValueError(
                "replay database is corrupt or incompatible; refusing automatic repair"
            ) from exc

    def _prepare_database_path(self) -> None:
        parent = self.path.parent
        try:
            parent_info = parent.stat()
        except OSError as exc:
            raise ValueError("replay database parent directory must already exist") from exc
        if not stat.S_ISDIR(parent_info.st_mode) or parent.is_symlink():
            raise ValueError("replay database parent must be a real directory")
        if os.name == "posix" and stat.S_IMODE(parent_info.st_mode) & 0o022:
            raise ValueError("replay database parent directory must not be group/world writable")

        flags = os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self.path, flags)
        except IsADirectoryError:
            raise ValueError("replay database path must be a regular file") from None
        except FileNotFoundError:
            try:
                fd = os.open(
                    self.path,
                    flags | os.O_CREAT | os.O_EXCL,
                    0o600,
                )
            except FileExistsError:
                fd = os.open(self.path, flags)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError("replay database path must not be a symlink") from None
            raise

        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("replay database path must be a regular file")
            if os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError("replay database file must be mode 0600 or stricter")
            try:
                path_info = self.path.stat(follow_symlinks=False)
            except OSError:
                raise ValueError("replay database path changed while being opened") from None
            if (
                not stat.S_ISREG(path_info.st_mode)
                or (path_info.st_dev, path_info.st_ino) != (info.st_dev, info.st_ino)
            ):
                raise ValueError("replay database path must be a regular non-symlink file")
            self._identity = (info.st_dev, info.st_ino)
        finally:
            os.close(fd)

    def _connect(self) -> sqlite3.Connection:
        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(
                str(self.path),
                timeout=15.0,
                isolation_level=None,
            )
            path_info = self.path.stat(follow_symlinks=False)
            if (
                not stat.S_ISREG(path_info.st_mode)
                or self._identity != (path_info.st_dev, path_info.st_ino)
            ):
                raise ValueError("replay database path identity changed; refusing to continue")
            connection.execute("PRAGMA synchronous = FULL")
            integrity = connection.execute("PRAGMA quick_check").fetchone()
            if integrity is None or integrity[0] != "ok":
                raise ValueError("replay database failed SQLite integrity check; refusing automatic repair")
            return connection
        except sqlite3.Error as exc:
            if connection is not None:
                connection.close()
            raise ValueError(
                "replay database is corrupt or incompatible; refusing automatic repair"
            ) from exc
        except BaseException:
            if connection is not None:
                connection.close()
            raise

    def _initialize(self) -> None:
        connection = self._connect()
        try:
            # Serialize schema creation and migrations across verifier processes.
            connection.execute("BEGIN IMMEDIATE")
            version = connection.execute("PRAGMA user_version").fetchone()[0]

            def create_table() -> None:
                connection.execute(
                    f"""
                    CREATE TABLE {self._TABLE} (
                        issuer_id TEXT NOT NULL,
                        source_system TEXT NOT NULL,
                        attestation_id TEXT NOT NULL,
                        source_record_id TEXT NOT NULL,
                        attestation_signature TEXT
                            CHECK (attestation_signature IS NULL OR length(attestation_signature) = 88),
                        observed_at TEXT NOT NULL,
                        PRIMARY KEY (issuer_id, attestation_id),
                        UNIQUE (source_system, source_record_id)
                    )
                    """
                )

            def create_guards() -> None:
                connection.execute(
                    f"""
                    CREATE TRIGGER external_attestation_replay_no_update
                    BEFORE UPDATE ON {self._TABLE}
                    BEGIN
                        SELECT RAISE(ABORT, 'replay records are append-only');
                    END
                    """
                )
                connection.execute(
                    f"""
                    CREATE TRIGGER external_attestation_replay_no_delete
                    BEFORE DELETE ON {self._TABLE}
                    BEGIN
                        SELECT RAISE(ABORT, 'replay records are append-only');
                    END
                    """
                )

            def validate_guards() -> None:
                triggers = {
                    row[0]: (row[1] or "").upper()
                    for row in connection.execute(
                        "SELECT name, sql FROM sqlite_master WHERE type='trigger'"
                    ).fetchall()
                }
                update_guard = triggers.get("external_attestation_replay_no_update", "")
                delete_guard = triggers.get("external_attestation_replay_no_delete", "")
                if (
                    "BEFORE UPDATE ON EXTERNAL_ATTESTATION_REPLAY" not in update_guard
                    or "RAISE(ABORT" not in update_guard
                    or "BEFORE DELETE ON EXTERNAL_ATTESTATION_REPLAY" not in delete_guard
                    or "RAISE(ABORT" not in delete_guard
                ):
                    raise ValueError("replay database append-only guards are missing")

            def validate_uniqueness() -> None:
                unique_indexes: set[tuple[str, ...]] = set()
                for index_row in connection.execute(
                    f"PRAGMA index_list({self._TABLE})"
                ).fetchall():
                    if index_row[2] == 1:
                        index_name = index_row[1].replace('"', '""')
                        index_columns = tuple(
                            row[2] for row in connection.execute(
                                f'PRAGMA index_info("{index_name}")'
                            ).fetchall()
                        )
                        unique_indexes.add(index_columns)
                if not {
                    ("issuer_id", "attestation_id"),
                    ("source_system", "source_record_id"),
                }.issubset(unique_indexes):
                    raise ValueError("replay database uniqueness constraints are missing")

            if version == 0:
                objects = connection.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table','index','trigger','view') "
                    "AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
                if objects:
                    raise ValueError("replay database has an unknown schema; refusing automatic migration")
                create_table()
                create_guards()
                connection.execute(f"PRAGMA user_version = {self.SCHEMA_VERSION}")
            elif version == 1:
                # Validate the complete v1 schema before migrating. Existing replay
                # identities are retained, but old evidence digests are not copied
                # into the v2 table; new rows store the Ed25519 signature instead.
                legacy_info = connection.execute(
                    f"PRAGMA table_info({self._TABLE})"
                ).fetchall()
                legacy_columns = [row[1] for row in legacy_info]
                expected_legacy_columns = [
                    "issuer_id", "source_system", "attestation_id",
                    "source_record_id", "evidence_sha256", "observed_at",
                ]
                if (
                    legacy_columns != expected_legacy_columns
                    or any(row[3] != 1 for row in legacy_info)
                ):
                    raise ValueError("legacy replay database schema is incompatible")
                validate_uniqueness()
                validate_guards()

                connection.execute("DROP TRIGGER external_attestation_replay_no_update")
                connection.execute("DROP TRIGGER external_attestation_replay_no_delete")
                connection.execute(
                    f"ALTER TABLE {self._TABLE} RENAME TO {self._TABLE}_v1"
                )
                create_table()
                connection.execute(
                    f"""
                    INSERT INTO {self._TABLE}
                        (issuer_id, source_system, attestation_id, source_record_id, observed_at)
                    SELECT issuer_id, source_system, attestation_id, source_record_id, observed_at
                    FROM {self._TABLE}_v1
                    """
                )
                connection.execute(f"DROP TABLE {self._TABLE}_v1")
                create_guards()
                connection.execute(f"PRAGMA user_version = {self.SCHEMA_VERSION}")
            elif version == self.SCHEMA_VERSION:
                table_info = connection.execute(
                    f"PRAGMA table_info({self._TABLE})"
                ).fetchall()
                columns = [row[1] for row in table_info]
                expected_columns = [
                    "issuer_id", "source_system", "attestation_id",
                    "source_record_id", "attestation_signature", "observed_at",
                ]
                not_null_fields = {
                    "issuer_id", "source_system", "attestation_id",
                    "source_record_id", "observed_at",
                }
                if (
                    columns != expected_columns
                    or any(
                        row[3] != (1 if row[1] in not_null_fields else 0)
                        for row in table_info
                    )
                ):
                    raise ValueError("replay database schema is incompatible")
                validate_uniqueness()
                validate_guards()
            else:
                raise ValueError("replay database schema version is unsupported")

            connection.commit()
        except BaseException:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()
        if os.name == "posix":
            os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)

    def verify_and_record(
        self,
        package: Any,
        *,
        trusted_issuer_public_keys: Mapping[str, Mapping[str, str | bytes]],
        trusted_source_systems: Mapping[str, Collection[str]],
        expected_run_id: str,
        expected_task_id: str,
        expected_action_id: str,
    ) -> dict[str, Any]:
        """Verify and durably consume replay IDs in one SQLite write transaction."""
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            envelope = package.get("attestation") if type(package) is dict else None
            issuer_id = envelope.get("issuer_id") if type(envelope) is dict else None
            source_system = envelope.get("source_system") if type(envelope) is dict else None
            seen_attestation_ids: set[str] = set()
            seen_source_record_ids: set[str] = set()
            if type(issuer_id) is str:
                seen_attestation_ids = {
                    row[0] for row in connection.execute(
                        f"SELECT attestation_id FROM {self._TABLE} WHERE issuer_id=?",
                        (issuer_id,),
                    ).fetchall()
                }
            if type(source_system) is str:
                seen_source_record_ids = {
                    row[0] for row in connection.execute(
                        f"SELECT source_record_id FROM {self._TABLE} WHERE source_system=?",
                        (source_system,),
                    ).fetchall()
                }

            report = verify_external_attestation(
                package,
                trusted_issuer_public_keys=trusted_issuer_public_keys,
                trusted_source_systems=trusted_source_systems,
                expected_run_id=expected_run_id,
                expected_task_id=expected_task_id,
                expected_action_id=expected_action_id,
                seen_attestation_ids=seen_attestation_ids,
                seen_source_record_ids=seen_source_record_ids,
            )
            if report["verified"]:
                connection.execute(
                    f"""
                    INSERT INTO {self._TABLE}
                        (issuer_id, source_system, attestation_id, source_record_id,
                         attestation_signature, observed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        report["issuer_id"],
                        report["source_system"],
                        report["attestation_id"],
                        report["source_record_id"],
                        package["attestation"]["signature"],
                        datetime.now().astimezone().isoformat(timespec="seconds"),
                    ),
                )
            connection.commit()
            return report
        except sqlite3.Error as exc:
            if connection.in_transaction:
                connection.rollback()
            raise ValueError("replay database operation failed; verification was not recorded") from exc
        except BaseException:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()


def evaluate_external_corroboration(
    required_action_ids: list[str],
    verification_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Summarize coverage and conflicts without changing task-contract success."""
    if type(required_action_ids) is not list or any(
        type(item) is not str or _ID_RE.fullmatch(item) is None for item in required_action_ids
    ):
        raise ValueError("required_action_ids must be a list of safe action identifiers")
    if len(set(required_action_ids)) != len(required_action_ids):
        raise ValueError("required_action_ids must not contain duplicates")
    if type(verification_results) is not list or any(type(item) is not dict for item in verification_results):
        raise ValueError("verification_results must be a list of verification result objects")

    verified_by_action: dict[str, list[dict[str, Any]]] = {item: [] for item in required_action_ids}
    for item in verification_results:
        action_id = item.get("action_id")
        outcome = item.get("outcome")
        if (item.get("verified") is True and type(action_id) is str
                and action_id in verified_by_action and type(outcome) is str
                and outcome in _OUTCOMES):
            verified_by_action[action_id].append(item)

    actions: dict[str, Any] = {}
    missing: list[str] = []
    conflicts: list[str] = []
    for action_id, items in verified_by_action.items():
        outcomes = sorted({item.get("outcome") for item in items})
        if not items:
            status = "missing"
            missing.append(action_id)
        elif len(outcomes) > 1:
            status = "conflict"
            conflicts.append(action_id)
        elif outcomes[0] == "succeeded":
            status = "corroborated_succeeded"
        else:
            status = "corroborated_non_success"
        actions[action_id] = {
            "status": status,
            "verified_attestation_count": len(items),
            "observed_outcomes": outcomes,
        }

    if not required_action_ids:
        overall = "not_configured"
    elif conflicts:
        overall = "conflict"
    elif missing:
        overall = "partial"
    else:
        overall = "complete"
    return {
        "schema": "ghostcap.external-corroboration-report.v1",
        "status": overall,
        "required_action_count": len(required_action_ids),
        "covered_action_count": sum(bool(items) for items in verified_by_action.values()),
        "missing_action_ids": missing,
        "conflicting_action_ids": conflicts,
        "actions": actions,
        "affects_strict_success": False,
        "interpretation": (
            "Coverage describes signed external observations only. A corroborated "
            "non-success is evidence of a failed/rejected/pending/reversed outcome, "
            "not task success. This report never changes the GHOSTCAP strict_success field."
        ),
    }


def attach_external_corroboration(
    verification_report: dict[str, Any],
    required_action_ids: list[str],
    verification_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return a report copy with a separate corroboration section.

    The original strict_success value is carried through unchanged; external
    evidence can expose disagreements but cannot turn a task pass or failure
    into a different scorer result.
    """
    if type(verification_report) is not dict:
        raise ValueError("verification_report must be an object")
    augmented = dict(verification_report)
    strict_success = verification_report.get("strict_success")
    augmented["external_corroboration"] = evaluate_external_corroboration(
        required_action_ids, verification_results,
    )
    if augmented.get("strict_success") is not strict_success:
        raise AssertionError("external corroboration must not mutate strict_success")
    return augmented


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def _ensure_distinct_output_path(output_path: Path, protected_paths: Collection[Path]) -> None:
    """Refuse report output that aliases the input package, trust keys or replay DB."""
    target = output_path.expanduser().resolve(strict=False)
    for protected in protected_paths:
        source = protected.expanduser().resolve(strict=False)
        if target == source:
            raise ValueError(
                "verification report output must not overwrite the attestation, trusted key, or replay database"
            )
        try:
            if output_path.exists() and protected.exists() and os.path.samefile(output_path, protected):
                raise ValueError(
                    "verification report output must not overwrite the attestation, trusted key, or replay database"
                )
        except OSError:
            # Canonical path comparison above remains the conservative fallback
            # when samefile is unavailable for a filesystem path.
            continue


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghostcap-verify-attestation",
        description="Verify a signed external-action attestation against pinned issuer/source trust.",
    )
    parser.add_argument("--attestation", required=True, type=Path, help="JSON package containing attestation and evidence")
    parser.add_argument("--expected-run-id", required=True)
    parser.add_argument("--expected-task-id", required=True)
    parser.add_argument("--expected-action-id", required=True)
    parser.add_argument(
        "--trusted-issuer-public-key", action="append", default=[],
        metavar="ISSUER:KEY_ID=PEM_PATH",
    )
    parser.add_argument(
        "--trusted-source-system", action="append", default=[],
        metavar="ISSUER=SOURCE_SYSTEM",
    )
    parser.add_argument(
        "--replay-db",
        type=Path,
        help="optional private local SQLite database that atomically rejects previously verified attestation/source IDs",
    )
    parser.add_argument("--out", type=Path)
    parser.add_argument("--quiet", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        package = read_strict_json(
            args.attestation,
            max_bytes=MAX_ATTESTATION_PACKAGE_BYTES,
        )
        if type(package) is not dict:
            raise ValueError("attestation package must be a JSON object")
        keys: dict[str, dict[str, bytes]] = {}
        trusted_key_paths: list[Path] = []
        for item in args.trusted_issuer_public_key:
            if "=" not in item or ":" not in item.split("=", 1)[0]:
                raise ValueError("trusted issuer key must use ISSUER:KEY_ID=PEM_PATH")
            identity, path = item.split("=", 1)
            issuer, key_id = identity.split(":", 1)
            if issuer in keys and key_id in keys[issuer]:
                raise ValueError("duplicate trusted issuer key assignment")
            key_path = Path(path)
            keys.setdefault(issuer, {})[key_id] = key_path.read_bytes()
            trusted_key_paths.append(key_path)
        sources: dict[str, set[str]] = {}
        for item in args.trusted_source_system:
            if "=" not in item:
                raise ValueError("trusted source must use ISSUER=SOURCE_SYSTEM")
            issuer, source = item.split("=", 1)
            sources.setdefault(issuer, set()).add(source)
        if args.out:
            protected_paths = [args.attestation, *trusted_key_paths]
            if args.replay_db:
                protected_paths.append(args.replay_db)
            _ensure_distinct_output_path(args.out, protected_paths)
        verify_args = {
            "trusted_issuer_public_keys": keys,
            "trusted_source_systems": sources,
            "expected_run_id": args.expected_run_id,
            "expected_task_id": args.expected_task_id,
            "expected_action_id": args.expected_action_id,
        }
        if args.replay_db:
            report = ExternalAttestationReplayStore(args.replay_db).verify_and_record(
                package,
                **verify_args,
            )
        else:
            report = verify_external_attestation(package, **verify_args)
        encoded = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        if args.out:
            args.out.write_text(encoded, encoding="utf-8")
        if not args.quiet:
            sys.stdout.write(encoded)
        return 0 if report["verified"] else 1
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, RuntimeError) as exc:
        if not args.quiet:
            sys.stderr.write(f"ghostcap-verify-attestation: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
