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
from .postgres_pgoutput_evidence import (
    EvidenceStoreError,
    PostgresEvidenceStore,
    checkpoint_payload_digest,
    stamp_checkpoint,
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

    def sign_envelope(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise CheckpointError("checkpoint payload must be an object")
        signature = self.signing_key.sign(canonical_bytes(payload))
        return {
            "payload": payload,
            "signature_b64": base64.b64encode(signature).decode("ascii"),
        }

    def verify_payload_signature(self, payload: dict[str, Any], signature_b64: str) -> None:
        if not isinstance(payload, dict) or not isinstance(signature_b64, str):
            raise CheckpointError("checkpoint payload or signature is invalid")
        try:
            signature = base64.b64decode(signature_b64, validate=True)
            self.public_key.verify(signature, canonical_bytes(payload))
        except (ValueError, InvalidSignature) as exc:
            raise CheckpointError("checkpoint signature verification failed") from exc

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
        self.verify_payload_signature(payload, signature_text)
        if payload.get("checkpoint_schema_version") != CHECKPOINT_SCHEMA_VERSION:
            raise CheckpointError("checkpoint schema version is unsupported")
        return payload

    def save(self, payload: dict[str, Any]) -> None:
        if not isinstance(payload, dict):
            raise CheckpointError("checkpoint payload must be an object")
        try:
            envelope = self.sign_envelope(payload)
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
        evidence_dsn: str | None = None,
        evidence_schema: str = "ghostcap_evidence",
        allow_same_evidence_server_for_testing: bool = False,
        failover_slot: bool = False,
        leadership_epoch: int | None = None,
        leader_id: str | None = None,
        leadership_token: str | None = None,
    ):
        self.observer_dsn = observer_dsn
        self.schema = _identifier(schema, "schema")
        self.publication_name = _identifier(publication_name, "publication_name")
        self.slot_name = _identifier(slot_name, "slot_name")
        if not isinstance(failover_slot, bool):
            raise ValueError("failover_slot must be a boolean")
        self.failover_slot = failover_slot
        leadership_values = (
            leadership_epoch is not None,
            leader_id is not None,
            leadership_token is not None,
        )
        if any(leadership_values) and not all(leadership_values):
            raise ValueError(
                "leadership_epoch, leader_id and leadership_token must be supplied together"
            )
        if any(leadership_values) and evidence_dsn is None:
            raise ValueError("leadership authorization requires an external evidence store")
        self.leadership_epoch = leadership_epoch
        self.leader_id = leader_id
        self.leadership_token = leadership_token
        self.signing_key = _load_signing_key(signing_key_file)
        self.store = SignedCheckpointStore(checkpoint_file, self.signing_key)
        self.evidence_store = (
            PostgresEvidenceStore(
                evidence_dsn,
                evidence_schema,
                allow_same_server_for_testing=allow_same_evidence_server_for_testing,
            )
            if evidence_dsn is not None else None
        )

    def _assert_leadership_authorized(
        self, state: dict[str, Any] | None = None
    ) -> None:
        """Fail closed before source-slot or checkpoint mutations for a stale leader."""
        if self.leadership_epoch is None:
            return
        if self.evidence_store is None:
            raise CheckpointError("leadership authorization requires an external evidence store")
        source_system_id = (state or {}).get("source_system_id")
        if not source_system_id:
            try:
                import psycopg
                with psycopg.connect(self.observer_dsn) as connection:
                    row = connection.execute(
                        f'SELECT value FROM "{self.schema}".ghostcap_source_meta '
                        "WHERE key = 'source_system_id'"
                    ).fetchone()
                source_system_id = row[0] if row else None
            except Exception as exc:
                raise CheckpointError(
                    f"unable to read source identity for leadership authorization: {type(exc).__name__}"
                ) from exc
        if not isinstance(source_system_id, str) or not source_system_id:
            raise CheckpointError("source system identity is missing for leadership authorization")
        try:
            self.evidence_store.assert_leadership_authorized(
                source_system_id=source_system_id,
                leadership_epoch=self.leadership_epoch,
                leader_id=self.leader_id,
                leadership_token=self.leadership_token,
            )
        except EvidenceStoreError as exc:
            raise CheckpointError(str(exc)) from exc

    def _open(self, state: dict[str, Any] | None):
        return PostgresPgoutputObservation(
            self.observer_dsn,
            self.schema,
            self.publication_name,
            persistent_slot_name=self.slot_name,
            create_persistent_slot=state is None,
            persistent_initial_lsn=(state or {}).get("initial_lsn"),
            failover_slot=self.failover_slot,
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
            "leadership_epoch": self.leadership_epoch or 0,
            "leader_id": self.leader_id,
            "slot_failover_enabled": observation.failover_slot,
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
            "slot_failover_enabled": observation.failover_slot,
        }
        for name, value in expected.items():
            actual = state.get(name, False) if name == "slot_failover_enabled" else state.get(name)
            if actual != value:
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
        # The checkpoint records the receipt-covered target LSN. PostgreSQL
        # may report a slot position later than that target while remaining
        # inside the signed watermark. Keep that observation cursor ephemeral:
        # rewriting local state here would bypass the external anchor CAS.
        observation.source_cursor_before = format_lsn(current)
        observation.observation_started_utc = utc_now()
        return current

    def _recover_anchored_state(
        self,
        local_state: dict[str, Any] | None,
        *,
        allow_bootstrap: bool = False,
    ) -> dict[str, Any] | None:
        """Reconcile local state to the external monotonic anchor, never vice versa."""
        if self.evidence_store is None:
            return local_state
        self.evidence_store.assert_separate_server(self.observer_dsn)

        local_generation = None
        if local_state is not None:
            local_generation = local_state.get("checkpoint_generation")
            if local_generation is not None and (
                isinstance(local_generation, bool)
                or not isinstance(local_generation, int)
                or local_generation < 0
            ):
                raise CheckpointError("local checkpoint generation is invalid")

        try:
            chain = self.evidence_store.load_chain_for_slot(
                self.slot_name,
                from_generation=local_generation,
            )
        except EvidenceStoreError as exc:
            raise CheckpointError(str(exc)) from exc

        if chain is None:
            if local_state is None:
                return None
            if local_generation is not None or "checkpoint_digest" in local_state:
                raise CheckpointError(
                    "external checkpoint anchor is missing while local state claims to be anchored"
                )
            if not allow_bootstrap:
                raise CheckpointError(
                    "legacy checkpoint has no external anchor; first-time migration "
                    "requires initialize(bootstrap_evidence_anchor=True)"
                )
            # Explicit one-time opt-in can migrate a legacy v1.4 local
            # checkpoint. A previously anchored state is never silently
            # re-enrolled after loss of the external anchor.
            migration_payload = dict(local_state)
            migration_payload["leadership_epoch"] = self.leadership_epoch or 0
            migration_payload["leader_id"] = self.leader_id
            migrated = stamp_checkpoint(
                migration_payload, generation=0, previous_checkpoint_digest=None
            )
            envelope = self.store.sign_envelope(migrated)
            try:
                self.evidence_store.bootstrap(
                    migrated,
                    envelope["signature_b64"],
                    leadership_epoch=self.leadership_epoch,
                    leader_id=self.leader_id,
                    leadership_token=self.leadership_token,
                )
            except EvidenceStoreError as exc:
                raise CheckpointError(str(exc)) from exc
            self.store.save(migrated)
            return migrated

        head = chain["head"]
        snapshots = chain["snapshots"]
        if not snapshots:
            raise CheckpointError("external checkpoint anchor has no checkpoint snapshots")

        latest_payload = None
        if local_generation is None:
            if local_state is None:
                expected_generation = 0
                previous_digest = None
            else:
                # Migration may have committed generation zero remotely and
                # crashed before rewriting the legacy local file. Accept that
                # precise state only when it equals the unwrapped generation-0
                # snapshot byte-for-byte at the JSON-object level.
                if "checkpoint_digest" in local_state or not snapshots:
                    raise CheckpointError(
                        "local checkpoint predates an existing external anchor"
                    )
                first = snapshots[0]
                first_payload = first["checkpoint_payload"]
                if int(first["generation"]) != 0 or not isinstance(first_payload, dict):
                    raise CheckpointError("external anchor has no valid generation-zero snapshot")
                self.store.verify_payload_signature(
                    first_payload, first["signature_b64"]
                )
                if (
                    first_payload.get("checkpoint_generation") != 0
                    or first_payload.get("previous_checkpoint_digest") is not None
                    or first_payload.get("checkpoint_digest") != checkpoint_payload_digest(first_payload)
                    or first["checkpoint_digest"] != checkpoint_payload_digest(first_payload)
                ):
                    raise CheckpointError("external generation-zero snapshot is invalid")
                legacy_baseline = dict(first_payload)
                legacy_baseline.pop("checkpoint_generation", None)
                legacy_baseline.pop("previous_checkpoint_digest", None)
                legacy_baseline.pop("checkpoint_digest", None)
                # Leadership provenance was added after the v1.4 local
                # checkpoint format; it is supplied by the active grant when
                # the one-time generation-zero migration is stamped.
                legacy_baseline.pop("leadership_epoch", None)
                legacy_baseline.pop("leader_id", None)
                if legacy_baseline != local_state:
                    raise CheckpointError(
                        "legacy local checkpoint does not match the anchored generation-zero state"
                    )
                local_generation = 0
                latest_payload = first_payload
                expected_generation = 1
                previous_digest = first_payload["checkpoint_digest"]
        else:
            if int(head["generation"]) < local_generation:
                raise CheckpointError("local checkpoint generation is ahead of the external anchor")
            if not snapshots or int(snapshots[0]["generation"]) != local_generation:
                raise CheckpointError("external checkpoint history is missing the local generation")
            local_digest = local_state.get("checkpoint_digest")
            if (
                not isinstance(local_digest, str)
                or local_digest != checkpoint_payload_digest(local_state)
            ):
                raise CheckpointError("local checkpoint content digest is invalid")
            first = snapshots[0]
            first_payload = first["checkpoint_payload"]
            if (
                first["checkpoint_digest"] != local_digest
                or first_payload != local_state
            ):
                raise CheckpointError(
                    "local checkpoint does not match the externally anchored generation"
                )
            self.store.verify_payload_signature(
                first_payload, first["signature_b64"]
            )
            expected_generation = local_generation + 1
            previous_digest = local_digest

        for snapshot in snapshots:
            generation = int(snapshot["generation"])
            if local_generation is not None and generation == local_generation:
                latest_payload = snapshot["checkpoint_payload"]
                continue
            if generation != expected_generation:
                raise CheckpointError("external checkpoint history has a missing generation")
            payload = snapshot["checkpoint_payload"]
            if not isinstance(payload, dict):
                raise CheckpointError("external checkpoint snapshot payload is invalid")
            if payload.get("checkpoint_generation") != generation:
                raise CheckpointError("external snapshot generation differs from its payload")
            if payload.get("previous_checkpoint_digest") != previous_digest:
                raise CheckpointError("external checkpoint predecessor chain is broken")
            digest = checkpoint_payload_digest(payload)
            if (
                digest != snapshot["checkpoint_digest"]
                or payload.get("checkpoint_digest") != digest
            ):
                raise CheckpointError("external checkpoint snapshot digest is invalid")
            self.store.verify_payload_signature(payload, snapshot["signature_b64"])
            latest_payload = payload
            previous_digest = digest
            expected_generation += 1

        if latest_payload is None:
            raise CheckpointError("unable to resolve the externally anchored checkpoint")
        if (
            int(head["generation"]) != latest_payload.get("checkpoint_generation")
            or head["checkpoint_digest"] != latest_payload.get("checkpoint_digest")
        ):
            raise CheckpointError("external anchor head differs from its snapshot history")
        head_fields = {
            "source_system_id": latest_payload.get("source_system_id"),
            "database_name": latest_payload.get("database_name"),
            "slot_name": latest_payload.get("slot_name"),
            "schema_name": latest_payload.get("schema"),
            "publication_name": latest_payload.get("publication_name"),
            "observer_id": latest_payload.get("observer_id"),
            "observer_version": latest_payload.get("observer_version"),
            "generation": latest_payload.get("checkpoint_generation"),
            "acknowledged_lsn": latest_payload.get("acknowledged_lsn"),
            "watermark_lsn": latest_payload.get("last_watermark_lsn"),
            "last_call_id": latest_payload.get("last_call_id"),
            "leadership_epoch": latest_payload.get("leadership_epoch", 0),
            "leader_id": latest_payload.get("leader_id"),
        }
        for name, value in head_fields.items():
            if head.get(name) != value:
                raise CheckpointError(f"external anchor {name} differs from its snapshot")
        expected_receipt_digest = (
            canonical_sha256(latest_payload["last_receipt"])
            if isinstance(latest_payload.get("last_receipt"), dict) else None
        )
        if head.get("receipt_digest") != expected_receipt_digest:
            raise CheckpointError("external anchor receipt digest differs from its snapshot")

        archived = chain.get("archive")
        if latest_payload.get("last_call_id") is None:
            if archived is not None:
                raise CheckpointError("external archive contains a receipt for an empty checkpoint")
        else:
            receipt = latest_payload.get("last_receipt")
            if not isinstance(receipt, dict) or archived is None:
                raise CheckpointError("latest anchored receipt is missing from the external archive")
            receipt_payload = receipt.get("payload", {})
            expected_archive = {
                "source_system_id": latest_payload.get("source_system_id"),
                "call_id": latest_payload.get("last_call_id"),
                "dispatch_sha256": latest_payload.get("last_dispatch_sha256"),
                "tool_result_sha256": latest_payload.get("last_tool_result_sha256"),
                "receipt_sha256": expected_receipt_digest,
                "commit_lsn": str(receipt_payload.get("source_cursor_after", "")).removeprefix("pg-lsn:"),
                "watermark_lsn": str(receipt_payload.get("source_watermark", "")).removeprefix("pg-lsn:"),
                "checkpoint_generation": latest_payload.get("checkpoint_generation"),
                "receipt_json": receipt,
                "leadership_epoch": int(head.get("leadership_epoch", 0)),
                "leader_id": head.get("leader_id"),
            }
            for name, value in expected_archive.items():
                if archived.get(name) != value:
                    raise CheckpointError(f"external receipt archive {name} differs from the checkpoint")

        if local_state != latest_payload:
            self.store.save(latest_payload)
        return latest_payload

    def initialize(
        self, *, bootstrap_evidence_anchor: bool = False
    ) -> dict[str, Any]:
        """Create or recover the slot; require explicit opt-in for a new anchor."""
        with self.store.locked():
            local_state = self.store.load()
            self._assert_leadership_authorized(local_state)
            state = self._recover_anchored_state(
                local_state, allow_bootstrap=bootstrap_evidence_anchor
            )
            if state is None and self.evidence_store is not None and not bootstrap_evidence_anchor:
                raise CheckpointError(
                    "no local checkpoint or external anchor exists; first-time setup "
                    "requires initialize(bootstrap_evidence_anchor=True)"
                )
            with self._open(state) as observation:
                if state is None:
                    state = self._initial_state(observation)
                    if self.evidence_store is not None:
                        state = stamp_checkpoint(
                            state, generation=0, previous_checkpoint_digest=None
                        )
                        envelope = self.store.sign_envelope(state)
                        try:
                            self.evidence_store.bootstrap(
                                state,
                                envelope["signature_b64"],
                                leadership_epoch=self.leadership_epoch,
                                leader_id=self.leader_id,
                                leadership_token=self.leadership_token,
                            )
                        except EvidenceStoreError as exc:
                            raise CheckpointError(str(exc)) from exc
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
            local_state = self.store.load()
            self._assert_leadership_authorized(local_state)
            state = self._recover_anchored_state(local_state)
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

                # The external transaction archives the receipt, appends the
                # signed snapshot, and CAS-advances the monotonic anchor before
                # the local checkpoint or PostgreSQL slot can advance.
                next_state = dict(state)
                next_state.update({
                    "acknowledged_lsn": format_lsn(commit_lsn),
                    "last_watermark_lsn": format_lsn(watermark_lsn),
                    "last_call_id": dispatch["call_id"],
                    "last_dispatch_sha256": dispatch_digest,
                    "last_tool_result_sha256": result_digest,
                    "last_receipt": receipt,
                    "leadership_epoch": self.leadership_epoch or 0,
                    "leader_id": self.leader_id,
                    "updated_utc": utc_now(),
                })
                if self.evidence_store is not None:
                    previous_generation = state["checkpoint_generation"]
                    previous_digest = state["checkpoint_digest"]
                    next_state = stamp_checkpoint(
                        next_state,
                        generation=previous_generation + 1,
                        previous_checkpoint_digest=previous_digest,
                    )
                    envelope = self.store.sign_envelope(next_state)
                    try:
                        self.evidence_store.commit_transition(
                            expected_generation=previous_generation,
                            expected_checkpoint_digest=previous_digest,
                            payload=next_state,
                            signature_b64=envelope["signature_b64"],
                            receipt=receipt,
                            dispatch_sha256=dispatch_digest,
                            tool_result_sha256=result_digest,
                            leadership_epoch=self.leadership_epoch,
                            leader_id=self.leader_id,
                            leadership_token=self.leadership_token,
                        )
                    except EvidenceStoreError as exc:
                        raise CheckpointError(str(exc)) from exc
                self.store.save(next_state)
                state = next_state

                actual_text = observation.acknowledge(format_lsn(commit_lsn))
                actual_lsn = parse_lsn(actual_text)
                if actual_lsn != commit_lsn or actual_lsn > watermark_lsn:
                    raise CheckpointError(
                        "PostgreSQL slot acknowledgement did not stop at this receipt's transaction boundary"
                    )
                # The receipt watermark is this transaction's commit LSN.
                # Requiring an exact acknowledgement keeps later queued XIDs
                # outside the durable checkpoint until their own receipts exist.
                return receipt
