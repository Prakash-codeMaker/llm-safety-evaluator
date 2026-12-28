"""Crash-resumable checkpoints for the PostgreSQL pgoutput observer."""
from __future__ import annotations

import base64
import contextlib
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any, Iterator

from cryptography.exceptions import InvalidSignature

from ghostcap_v06.source_effect_attestation_v10 import (
    canonical_bytes,
    canonical_sha256,
    source_dispatch_sha256,
)
from .postgres_pgoutput_observer import (
    OBSERVER_ID,
    OBSERVER_VERSION,
    PostgresPgoutputObservation,
    SourceObserverError,
    _load_signing_key,
    format_lsn,
    parse_lsn,
    utc_now,
)
from .postgres_source import _identifier, _validate_dispatch
from .postgres_pgoutput_wal_health import (
    WalHealthError,
    inspect_postgres_pgoutput_wal_health,
)

CHECKPOINT_SCHEMA_VERSION = "1.0.0"


class CheckpointError(SourceObserverError):
    """Unsafe, corrupt, missing or mismatched durable checkpoint state."""


class SignedCheckpointStore:
    """Single-host, owner-only, atomic checkpoint file with Ed25519 integrity."""

    def __init__(self, path: str | Path, signing_key):
        self.path = Path(path).expanduser().absolute()
        self.directory = self.path.parent
        self.signing_key = signing_key
        self.public_key = signing_key.public_key()

    def _prepare_directory(self) -> None:
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = self.directory.lstat()
        except OSError as exc:
            raise CheckpointError(
                f"unable to prepare checkpoint directory: {type(exc).__name__}"
            ) from exc
        if not stat.S_ISDIR(info.st_mode):
            raise CheckpointError("checkpoint parent must be a real directory, not a symlink")
        if os.name != "nt" and (
            info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise CheckpointError("checkpoint directory must be owner-owned and mode 0700")

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        self._prepare_directory()
        lock_path = Path(str(self.path) + ".lock")
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(str(lock_path), flags, 0o600)
        except OSError as exc:
            raise CheckpointError(
                f"unable to open checkpoint lock: {type(exc).__name__}"
            ) from exc
        try:
            os.fchmod(fd, 0o600)
            lock_info = os.fstat(fd)
            if not stat.S_ISREG(lock_info.st_mode):
                raise CheckpointError("checkpoint lock must be a regular file")
            if os.name != "nt" and (
                lock_info.st_uid != os.getuid()
                or stat.S_IMODE(lock_info.st_mode) & 0o077
            ):
                raise CheckpointError("checkpoint lock must be owner-owned and mode 0600")
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                    os.fsync(fd)
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def load(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        try:
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise CheckpointError("checkpoint must be a regular non-symlink file")
            if os.name != "nt" and (
                info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise CheckpointError("checkpoint file must be owner-owned and mode 0600")
            if info.st_size > 20 * 1024 * 1024:
                raise CheckpointError("checkpoint file exceeds the 20 MiB safety limit")
            envelope = json.loads(self.path.read_text(encoding="utf-8"))
        except CheckpointError:
            raise
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CheckpointError(
                f"unable to read checkpoint: {type(exc).__name__}"
            ) from exc
        if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature_b64"}:
            raise CheckpointError("checkpoint envelope shape is invalid")
        payload = envelope["payload"]
        signature_text = envelope["signature_b64"]
        if not isinstance(payload, dict) or not isinstance(signature_text, str):
            raise CheckpointError("checkpoint payload or signature is invalid")
        try:
            signature = base64.b64decode(signature_text, validate=True)
            self.public_key.verify(signature, canonical_bytes(payload))
        except (ValueError, InvalidSignature) as exc:
            raise CheckpointError("checkpoint signature verification failed") from exc
        if payload.get("checkpoint_schema_version") != CHECKPOINT_SCHEMA_VERSION:
            raise CheckpointError("checkpoint schema version is unsupported")
        return payload

    def save(self, payload: dict[str, Any]) -> None:
        if not isinstance(payload, dict):
            raise CheckpointError("checkpoint payload must be an object")
        try:
            signature = self.signing_key.sign(canonical_bytes(payload))
            envelope = {
                "payload": payload,
                "signature_b64": base64.b64encode(signature).decode("ascii"),
            }
            encoded = json.dumps(
                envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
            fd, temporary_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.", suffix=".tmp", dir=str(self.directory)
            )
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary_name, self.path)
                if os.name != "nt":
                    directory_fd = os.open(str(self.directory), os.O_RDONLY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                try:
                    os.unlink(temporary_name)
                except OSError:
                    pass
                raise
        except CheckpointError:
            raise
        except Exception as exc:
            raise CheckpointError(
                f"unable to durably write checkpoint: {type(exc).__name__}"
            ) from exc


class DurablePostgresPgoutputObserver:
    """Persistent logical slot plus signed local checkpoint for one source writer.

    initialize() must run before the application transaction. observe() runs
    after commit. Retrying the same call/result returns the stored receipt.
    """

    def __init__(
        self,
        observer_dsn: str,
        schema: str,
        publication_name: str,
        signing_key_file: str | Path,
        checkpoint_file: str | Path,
        slot_name: str,
    ):
        self.observer_dsn = observer_dsn
        self.schema = _identifier(schema, "schema")
        self.publication_name = _identifier(publication_name, "publication_name")
        self.slot_name = _identifier(slot_name, "slot_name")
        self.signing_key = _load_signing_key(signing_key_file)
        self.store = SignedCheckpointStore(checkpoint_file, self.signing_key)

    def _open(self, state: dict[str, Any] | None):
        return PostgresPgoutputObservation(
            self.observer_dsn,
            self.schema,
            self.publication_name,
            persistent_slot_name=self.slot_name,
            create_persistent_slot=state is None,
            persistent_initial_lsn=(state or {}).get("initial_lsn"),
        )

    def _initial_state(self, observation: PostgresPgoutputObservation) -> dict[str, Any]:
        assert observation.source_cursor_before is not None
        initial_lsn = format_lsn(parse_lsn(observation.source_cursor_before))
        return {
            "checkpoint_schema_version": CHECKPOINT_SCHEMA_VERSION,
            "slot_name": self.slot_name,
            "observer_id": OBSERVER_ID,
            "observer_version": OBSERVER_VERSION,
            "source_system_id": observation.source_system_id,
            "database_name": observation.database_name,
            "schema": self.schema,
            "publication_name": self.publication_name,
            "initial_lsn": initial_lsn,
            "acknowledged_lsn": initial_lsn,
            "last_watermark_lsn": initial_lsn,
            "last_call_id": None,
            "last_dispatch_sha256": None,
            "last_tool_result_sha256": None,
            "last_receipt": None,
            "updated_utc": utc_now(),
        }

    def _validate_binding(
        self, state: dict[str, Any], observation: PostgresPgoutputObservation
    ) -> None:
        expected = {
            "slot_name": self.slot_name,
            "observer_id": OBSERVER_ID,
            "observer_version": OBSERVER_VERSION,
            "source_system_id": observation.source_system_id,
            "database_name": observation.database_name,
            "schema": self.schema,
            "publication_name": self.publication_name,
        }
        for name, value in expected.items():
            if state.get(name) != value:
                raise CheckpointError(f"checkpoint {name} differs from the live source")
        for name in ("initial_lsn", "acknowledged_lsn", "last_watermark_lsn"):
            try:
                parse_lsn(state.get(name))
            except SourceObserverError as exc:
                raise CheckpointError(f"checkpoint {name} is invalid") from exc

    def _reconcile_slot(
        self,
        observation: PostgresPgoutputObservation,
        state: dict[str, Any],
    ) -> int:
        assert observation.source_cursor_before is not None
        current = parse_lsn(observation.source_cursor_before)
        acknowledged = parse_lsn(state["acknowledged_lsn"])
        watermark = parse_lsn(state["last_watermark_lsn"])
        if current < acknowledged:
            actual_text = observation.acknowledge(state["acknowledged_lsn"])
            current = parse_lsn(actual_text)
        if current < acknowledged:
            raise CheckpointError("persistent slot remains behind the durable checkpoint")
        if current > watermark:
            raise CheckpointError(
                "persistent slot advanced beyond the last signed observation watermark"
            )
        if current != acknowledged:
            state["acknowledged_lsn"] = format_lsn(current)
            state["updated_utc"] = utc_now()
            self.store.save(state)
        observation.source_cursor_before = format_lsn(current)
        observation.observation_started_utc = utc_now()
        return current

    def initialize(self) -> dict[str, Any]:
        """Create or recover the persistent slot and its signed initial checkpoint."""
        with self.store.locked():
            state = self.store.load()
            with self._open(state) as observation:
                if state is None:
                    state = self._initial_state(observation)
                    self.store.save(state)
                else:
                    self._validate_binding(state, observation)
                    self._reconcile_slot(observation, state)
                return {
                    "initialized": True,
                    "slot_name": self.slot_name,
                    "source_system_id": state["source_system_id"],
                    "acknowledged_lsn": state["acknowledged_lsn"],
                    "checkpoint_file": str(self.store.path),
                }

    def inspect_wal_health(
        self, *, min_safe_wal_bytes: int | None = None
    ) -> dict[str, Any]:
        """Return a read-only PostgreSQL WAL/slot health report.

        This method never creates, advances, drops or recreates the slot. A
        checkpoint-behind-slot state is reported as recovery-required; use
        initialize() for the existing bounded reconciliation path.
        """
        with self.store.locked():
            state = self.store.load()
            if state is None:
                raise CheckpointError(
                    "checkpoint is not initialized; call initialize() before health inspection"
                )
            expected = {
                "slot_name": self.slot_name,
                "schema": self.schema,
                "publication_name": self.publication_name,
            }
            for name, value in expected.items():
                if state.get(name) != value:
                    raise CheckpointError(
                        f"checkpoint {name} differs from this observer configuration"
                    )
            try:
                return inspect_postgres_pgoutput_wal_health(
                    self.observer_dsn,
                    schema=self.schema,
                    slot_name=self.slot_name,
                    expected_database_name=state["database_name"],
                    expected_source_system_id=state["source_system_id"],
                    acknowledged_lsn=state["acknowledged_lsn"],
                    watermark_lsn=state["last_watermark_lsn"],
                    min_safe_wal_bytes=min_safe_wal_bytes,
                )
            except WalHealthError as exc:
                raise CheckpointError(str(exc)) from exc

    def observe(self, dispatch: dict[str, Any], tool_result: dict[str, Any]) -> dict[str, Any]:
        """Persist a receipt before acknowledging the corresponding WAL position."""
        try:
            _validate_dispatch(dispatch)
        except (TypeError, ValueError) as exc:
            raise CheckpointError(str(exc)) from exc
        if not isinstance(tool_result, dict):
            raise CheckpointError("tool_result must be a JSON object")
        dispatch_digest = source_dispatch_sha256(dispatch)
        result_digest = canonical_sha256(tool_result)

        with self.store.locked():
            state = self.store.load()
            if state is None:
                raise CheckpointError(
                    "checkpoint is not initialized; call initialize() before the source transaction"
                )
            with self._open(state) as observation:
                self._validate_binding(state, observation)
                current = self._reconcile_slot(observation, state)

                if state.get("last_call_id") == dispatch["call_id"]:
                    if (
                        state.get("last_dispatch_sha256") != dispatch_digest
                        or state.get("last_tool_result_sha256") != result_digest
                        or not isinstance(state.get("last_receipt"), dict)
                    ):
                        raise CheckpointError(
                            "call_id was already checkpointed with different dispatch/result data"
                        )
                    return state["last_receipt"]

                receipt = observation.issue_receipt(
                    self.signing_key, dispatch, tool_result
                )
                payload = receipt.get("payload", {})
                try:
                    commit_text = payload["source_cursor_after"].removeprefix("pg-lsn:")
                    watermark_text = payload["source_watermark"].removeprefix("pg-lsn:")
                    commit_lsn = parse_lsn(commit_text)
                    watermark_lsn = parse_lsn(watermark_text)
                except (KeyError, AttributeError, TypeError, ValueError) as exc:
                    raise CheckpointError("signed receipt has invalid WAL cursor fields") from exc
                if not current < commit_lsn <= watermark_lsn:
                    raise CheckpointError("receipt commit is outside the persistent slot window")

                # Persist the receipt and target before advancing PostgreSQL.
                state.update({
                    "acknowledged_lsn": format_lsn(commit_lsn),
                    "last_watermark_lsn": format_lsn(watermark_lsn),
                    "last_call_id": dispatch["call_id"],
                    "last_dispatch_sha256": dispatch_digest,
                    "last_tool_result_sha256": result_digest,
                    "last_receipt": receipt,
                    "updated_utc": utc_now(),
                })
                self.store.save(state)

                actual_text = observation.acknowledge(format_lsn(commit_lsn))
                actual_lsn = parse_lsn(actual_text)
                if actual_lsn < commit_lsn or actual_lsn > watermark_lsn:
                    raise CheckpointError(
                        "PostgreSQL slot acknowledgement escaped the signed receipt window"
                    )
                if actual_lsn != commit_lsn:
                    state["acknowledged_lsn"] = format_lsn(actual_lsn)
                    state["updated_utc"] = utc_now()
                    self.store.save(state)
                return receipt
