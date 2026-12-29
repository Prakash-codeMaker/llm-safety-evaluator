"""Provider-neutral, fail-closed HA recovery orchestration for GHOSTCAP.

This module defines the controller and adapter contracts. It deliberately does
not implement cloud, hypervisor, network, storage, PostgreSQL, secret-manager or
audit-store APIs. A deployment must provide independently authenticated
adapters whose verification methods query live provider state.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Mapping, Protocol


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTROL_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_REQUEST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class RecoveryBlocked(RuntimeError):
    """A recovery stopped before completing its guarded promotion sequence."""

    def __init__(
        self,
        phase: str,
        reason_code: str,
        audit_recorded: bool,
        write_gate_close_confirmed: bool | None = None,
    ):
        self.phase = phase
        self.reason_code = reason_code
        self.audit_recorded = audit_recorded
        self.write_gate_close_confirmed = write_gate_close_confirmed
        super().__init__(
            f"GHOSTCAP recovery blocked during {phase} "
            f"({reason_code}; audit_recorded={audit_recorded}; "
            f"write_gate_close_confirmed={write_gate_close_confirmed})"
        )


@dataclass(frozen=True)
class RecoveryPlan:
    """Immutable intent for one failover; request_id is the idempotency key."""

    request_id: str
    source_system_id: str
    current_epoch: int
    next_epoch: int
    former_leader_id: str
    candidate_leader_id: str
    former_primary_target: str
    candidate_primary_target: str
    required_fencing_controls: tuple[str, ...]

    def validate(self) -> None:
        if not isinstance(self.request_id, str) or not _REQUEST_RE.fullmatch(
            self.request_id
        ):
            raise ValueError("invalid_request_id")
        for name in (
            "source_system_id",
            "former_leader_id",
            "candidate_leader_id",
            "former_primary_target",
            "candidate_primary_target",
        ):
            _require_text(getattr(self, name), name)
        if self.former_leader_id == self.candidate_leader_id:
            raise ValueError("leader_identity_must_change")
        if self.former_primary_target == self.candidate_primary_target:
            raise ValueError("primary_target_must_change")
        if (
            isinstance(self.current_epoch, bool)
            or not isinstance(self.current_epoch, int)
            or self.current_epoch < 0
            or isinstance(self.next_epoch, bool)
            or not isinstance(self.next_epoch, int)
            or self.next_epoch != self.current_epoch + 1
        ):
            raise ValueError("next_epoch_must_be_exact_successor")
        if (
            not isinstance(self.required_fencing_controls, tuple)
            or not self.required_fencing_controls
        ):
            raise ValueError("at_least_one_fencing_control_required")
        for control in self.required_fencing_controls:
            if not isinstance(control, str) or not _CONTROL_RE.fullmatch(control):
                raise ValueError("invalid_fencing_control")
        if len(set(self.required_fencing_controls)) != len(
            self.required_fencing_controls
        ):
            raise ValueError("duplicate_fencing_control")

    def canonical_dict(self) -> dict[str, object]:
        self.validate()
        return {
            "request_id": self.request_id,
            "source_system_id": self.source_system_id,
            "current_epoch": self.current_epoch,
            "next_epoch": self.next_epoch,
            "former_leader_id": self.former_leader_id,
            "candidate_leader_id": self.candidate_leader_id,
            "former_primary_target": self.former_primary_target,
            "candidate_primary_target": self.candidate_primary_target,
            "required_fencing_controls": sorted(
                self.required_fencing_controls
            ),
        }


@dataclass(frozen=True)
class FencingEvidence:
    """Provider attestation for one isolation control on the former primary."""

    request_id: str
    source_system_id: str
    former_leader_id: str
    target_id: str
    next_epoch: int
    control: str
    provider: str
    operation_id: str
    observed_state: str
    observed_at: datetime
    valid_until: datetime
    proof_sha256: str


@dataclass(frozen=True)
class PromotionEvidence:
    """Proof that the candidate is primary while write access remains held."""

    request_id: str
    source_system_id: str
    target_id: str
    leader_id: str
    epoch: int
    provider: str
    operation_id: str
    state: str
    writes_blocked: bool
    proof_sha256: str


@dataclass(frozen=True)
class LeadershipGrant:
    """GHOSTCAP authorization metadata; the bearer token is never returned."""

    grant_id: str
    source_system_id: str
    leader_id: str
    epoch: int
    token_sha256: str
    credential_reference: str
    expires_at: datetime
    active: bool


@dataclass(frozen=True)
class WriteGateEvidence:
    """Evidence that the new leader's write path was opened after authorization."""

    request_id: str
    source_system_id: str
    target_id: str
    leader_id: str
    epoch: int
    provider: str
    operation_id: str
    state: str
    proof_sha256: str


@dataclass(frozen=True)
class RecoveryAuditEvent:
    """Secret-free audit event suitable for an append-only external ledger."""

    event_id: str
    request_id: str
    event_type: str
    phase: str
    occurred_at: str
    payload: Mapping[str, object]
    payload_sha256: str


@dataclass(frozen=True)
class RecoveryResult:
    request_id: str
    source_system_id: str
    leader_id: str
    epoch: int
    fencing_sha256: str
    promotion_sha256: str
    grant_id: str
    credential_reference: str
    write_gate_sha256: str


class FencingAdapter(Protocol):
    """One independently administered isolation control for the old primary."""

    def fence(
        self, plan: RecoveryPlan, control: str, *, idempotency_key: str
    ) -> FencingEvidence:
        """Apply the control; repeated calls with the key must be safe."""

    def verify_fence(
        self, plan: RecoveryPlan, control: str, evidence: FencingEvidence
    ) -> bool:
        """Re-query live provider state and verify the old target remains fenced."""


class PostgreSQLPromotionAdapter(Protocol):
    """Promote the candidate but keep its application write path closed."""

    def promote_standby(
        self, plan: RecoveryPlan, *, idempotency_key: str
    ) -> PromotionEvidence:
        """Promote candidate_primary_target with writes still blocked."""

    def verify_promoted_primary(
        self, plan: RecoveryPlan, evidence: PromotionEvidence
    ) -> bool:
        """Verify live database role/identity and that the write gate is still closed."""


class LeadershipGrantIssuer(Protocol):
    """Issue the evidence-store authorization only after verified promotion."""

    def issue_grant(
        self,
        plan: RecoveryPlan,
        *,
        fencing_sha256: str,
        promotion_sha256: str,
        idempotency_key: str,
    ) -> LeadershipGrant:
        """Idempotently issue the next-epoch GHOSTCAP grant.

        The bearer token must be delivered through a secret manager or equivalent
        channel. Only its SHA-256 and a non-secret credential reference are returned.
        """


class WriteTrafficGate(Protocol):
    """Independent application/database-proxy gate opened only after the grant."""

    def open_writes(
        self,
        plan: RecoveryPlan,
        grant: LeadershipGrant,
        *,
        idempotency_key: str,
    ) -> WriteGateEvidence:
        """Enable writes for the candidate leader and no other target."""

    def verify_writes_open(
        self, plan: RecoveryPlan, grant: LeadershipGrant, evidence: WriteGateEvidence
    ) -> bool:
        """Verify exact target/epoch and that the issued grant is still active."""

    def close_writes(
        self,
        plan: RecoveryPlan,
        grant: LeadershipGrant,
        *,
        idempotency_key: str,
    ) -> WriteGateEvidence:
        """Fail closed out of band; this operation must remain available on grant expiry."""

    def verify_writes_closed(
        self, plan: RecoveryPlan, grant: LeadershipGrant, evidence: WriteGateEvidence
    ) -> bool:
        """Re-query live state and prove the candidate write path is closed."""


class RecoveryAuditSink(Protocol):
    """Durable append-only ledger.

    Implementations must persist before returning, preserve event order, and
    deduplicate event_id. A duplicate ID with a different event type, request ID
    or payload hash must be rejected. Store and verify a tamper-evident hash chain
    outside the source primary's failure domain.
    """

    def append(self, event: RecoveryAuditEvent) -> None:
        """Durably append or idempotently acknowledge an identical event."""


def _require_text(value: object, label: str, maximum: int = 512) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > maximum
        or any(ord(char) < 32 for char in value)
    ):
        raise ValueError(f"invalid_{label}")
    return value


def _require_sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"invalid_{label}")
    return value


def _aware_utc(value: object, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"invalid_{label}")
    try:
        return value.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"invalid_{label}") from exc


def _canonical_sha256(value: object) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class FencingRecoveryController:
    """Execute a strictly ordered, fail-closed HA promotion protocol."""

    def __init__(self, clock: Callable[[], datetime] | None = None):
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _now(self) -> datetime:
        return _aware_utc(self._clock(), "controller_clock")

    def _emit(
        self,
        audit: RecoveryAuditSink,
        plan: RecoveryPlan,
        event_type: str,
        phase: str,
        payload: Mapping[str, object],
        *,
        scope: str = "global",
    ) -> None:
        safe_payload = dict(payload)
        event = RecoveryAuditEvent(
            event_id=f"{plan.request_id}:{event_type}:{scope}",
            request_id=plan.request_id,
            event_type=event_type,
            phase=phase,
            occurred_at=self._now().isoformat(timespec="microseconds"),
            payload=safe_payload,
            payload_sha256=_canonical_sha256(safe_payload),
        )
        audit.append(event)

    @staticmethod
    def _validate_fencing_evidence(
        plan: RecoveryPlan, control: str, evidence: FencingEvidence, now: datetime
    ) -> None:
        if not isinstance(evidence, FencingEvidence):
            raise ValueError("invalid_fencing_evidence_type")
        expected = (
            evidence.request_id == plan.request_id
            and evidence.source_system_id == plan.source_system_id
            and evidence.former_leader_id == plan.former_leader_id
            and evidence.target_id == plan.former_primary_target
            and evidence.next_epoch == plan.next_epoch
            and evidence.control == control
        )
        if not expected:
            raise ValueError("fencing_evidence_scope_mismatch")
        if isinstance(evidence.next_epoch, bool) or not isinstance(evidence.next_epoch, int):
            raise ValueError("invalid_fencing_evidence_epoch")
        for value, label in (
            (evidence.provider, "fencing_provider"),
            (evidence.operation_id, "fencing_operation_id"),
            (evidence.observed_state, "fencing_observed_state"),
        ):
            _require_text(value, label)
        _require_sha256(evidence.proof_sha256, "fencing_proof_sha256")
        observed_at = _aware_utc(evidence.observed_at, "fencing_observed_at")
        valid_until = _aware_utc(evidence.valid_until, "fencing_valid_until")
        if observed_at > now or valid_until <= now or valid_until <= observed_at:
            raise ValueError("fencing_evidence_not_current")

    @staticmethod
    def _validate_promotion_evidence(
        plan: RecoveryPlan, evidence: PromotionEvidence
    ) -> None:
        if not isinstance(evidence, PromotionEvidence):
            raise ValueError("invalid_promotion_evidence_type")
        expected = (
            evidence.request_id == plan.request_id
            and evidence.source_system_id == plan.source_system_id
            and evidence.target_id == plan.candidate_primary_target
            and evidence.leader_id == plan.candidate_leader_id
            and evidence.epoch == plan.next_epoch
            and evidence.state == "primary"
            and evidence.writes_blocked is True
        )
        if not expected:
            raise ValueError("promotion_evidence_scope_or_write_gate_mismatch")
        if isinstance(evidence.epoch, bool) or not isinstance(evidence.epoch, int):
            raise ValueError("invalid_promotion_evidence_epoch")
        _require_text(evidence.provider, "promotion_provider")
        _require_text(evidence.operation_id, "promotion_operation_id")
        _require_sha256(evidence.proof_sha256, "promotion_proof_sha256")

    @staticmethod
    def _validate_grant(plan: RecoveryPlan, grant: LeadershipGrant, now: datetime) -> None:
        if not isinstance(grant, LeadershipGrant):
            raise ValueError("invalid_leadership_grant_type")
        expected = (
            grant.source_system_id == plan.source_system_id
            and grant.leader_id == plan.candidate_leader_id
            and grant.epoch == plan.next_epoch
            and grant.active is True
        )
        if not expected:
            raise ValueError("leadership_grant_scope_mismatch")
        if isinstance(grant.epoch, bool) or not isinstance(grant.epoch, int):
            raise ValueError("invalid_leadership_grant_epoch")
        _require_text(grant.grant_id, "grant_id")
        _require_sha256(grant.token_sha256, "grant_token_sha256")
        _require_text(grant.credential_reference, "credential_reference")
        if _aware_utc(grant.expires_at, "grant_expires_at") <= now:
            raise ValueError("leadership_grant_expired")

    @staticmethod
    def _validate_write_gate_evidence(
        plan: RecoveryPlan,
        evidence: WriteGateEvidence,
        expected_state: str = "open",
    ) -> None:
        if not isinstance(evidence, WriteGateEvidence):
            raise ValueError("invalid_write_gate_evidence_type")
        expected = (
            evidence.request_id == plan.request_id
            and evidence.source_system_id == plan.source_system_id
            and evidence.target_id == plan.candidate_primary_target
            and evidence.leader_id == plan.candidate_leader_id
            and evidence.epoch == plan.next_epoch
            and evidence.state == expected_state
        )
        if not expected:
            raise ValueError("write_gate_evidence_scope_mismatch")
        if isinstance(evidence.epoch, bool) or not isinstance(evidence.epoch, int):
            raise ValueError("invalid_write_gate_evidence_epoch")
        _require_text(evidence.provider, "write_gate_provider")
        _require_text(evidence.operation_id, "write_gate_operation_id")
        _require_sha256(evidence.proof_sha256, "write_gate_proof_sha256")

    def execute(
        self,
        plan: RecoveryPlan,
        *,
        fencing_adapters: Mapping[str, FencingAdapter],
        promotion: PostgreSQLPromotionAdapter,
        grant_issuer: LeadershipGrantIssuer,
        write_gate: WriteTrafficGate,
        audit: RecoveryAuditSink,
    ) -> RecoveryResult:
        """Fence, promote under a closed write gate, authorize, then open writes.

        Provider actions are keyed by request_id and must be idempotent. The
        controller never unfences the former primary on failure; a blocked
        recovery remains unavailable until an operator resolves the cause.
        """
        plan.validate()
        missing = set(plan.required_fencing_controls) - set(fencing_adapters)
        if missing:
            raise ValueError(
                "missing_fencing_adapters:" + ",".join(sorted(missing))
            )
        if any(fencing_adapters[name] is None for name in plan.required_fencing_controls):
            raise ValueError("null_fencing_adapter")
        plan_sha256 = _canonical_sha256(plan.canonical_dict())

        try:
            self._emit(
                audit, plan, "recovery_started", "preflight",
                {"plan_sha256": plan_sha256},
            )
        except Exception as exc:
            raise RecoveryBlocked("audit_start", type(exc).__name__, False) from exc

        phase = "fencing"
        grant: LeadershipGrant | None = None
        write_gate_open_attempted = False
        try:
            fence_digests: list[tuple[str, str]] = []
            fence_evidence_by_control: dict[str, FencingEvidence] = {}
            for control in sorted(plan.required_fencing_controls):
                adapter = fencing_adapters[control]
                self._emit(
                    audit, plan, "fence_requested", phase,
                    {
                        "control": control,
                        "target_id": plan.former_primary_target,
                        "former_leader_id": plan.former_leader_id,
                        "next_epoch": plan.next_epoch,
                    },
                    scope=control,
                )
                evidence = adapter.fence(
                    plan, control,
                    idempotency_key=f"{plan.request_id}:fence:{control}",
                )
                now = self._now()
                self._validate_fencing_evidence(plan, control, evidence, now)
                if adapter.verify_fence(plan, control, evidence) is not True:
                    raise ValueError("live_fencing_verification_failed")
                # Recheck expiry after the provider's live verification call.
                if _aware_utc(evidence.valid_until, "fencing_valid_until") <= self._now():
                    raise ValueError("fencing_evidence_expired_during_verification")
                self._emit(
                    audit, plan, "fence_verified", phase,
                    {
                        "control": control,
                        "provider": evidence.provider,
                        "operation_id": evidence.operation_id,
                        "observed_state": evidence.observed_state,
                        "proof_sha256": evidence.proof_sha256,
                        "valid_until": _aware_utc(
                            evidence.valid_until, "fencing_valid_until"
                        ).isoformat(),
                    },
                    scope=control,
                )
                fence_digests.append((control, evidence.proof_sha256))
                fence_evidence_by_control[control] = evidence

            def reverify_fences(stage: str, phase_name: str) -> None:
                for fence_control in sorted(fence_evidence_by_control):
                    fence_evidence = fence_evidence_by_control[fence_control]
                    check_time = self._now()
                    self._validate_fencing_evidence(
                        plan, fence_control, fence_evidence, check_time
                    )
                    fence_adapter = fencing_adapters[fence_control]
                    if fence_adapter.verify_fence(
                        plan, fence_control, fence_evidence
                    ) is not True:
                        raise ValueError(
                            "live_fencing_reverification_failed:" + fence_control
                        )
                    if _aware_utc(
                        fence_evidence.valid_until, "fencing_valid_until"
                    ) <= self._now():
                        raise ValueError(
                            "fencing_evidence_expired_during_reverification"
                        )
                self._emit(
                    audit, plan, "fencing_reverified", phase_name,
                    {
                        "stage": stage,
                        "controls": sorted(fence_evidence_by_control),
                        "fencing_sha256": _canonical_sha256(
                            [{"control": name, "proof_sha256": digest}
                             for name, digest in fence_digests]
                        ),
                    },
                    scope=stage,
                )

            fencing_sha256 = _canonical_sha256(
                [{"control": name, "proof_sha256": digest}
                 for name, digest in fence_digests]
            )
            self._emit(
                audit, plan, "fencing_verified", phase,
                {
                    "controls": [name for name, _ in fence_digests],
                    "fencing_sha256": fencing_sha256,
                },
            )

            phase = "postgres_promotion"
            self._emit(
                audit, plan, "promotion_requested", phase,
                {
                    "candidate_target": plan.candidate_primary_target,
                    "candidate_leader_id": plan.candidate_leader_id,
                    "writes_must_remain_blocked": True,
                },
            )
            promotion_evidence = promotion.promote_standby(
                plan, idempotency_key=f"{plan.request_id}:postgres-promotion"
            )
            self._validate_promotion_evidence(plan, promotion_evidence)
            if promotion.verify_promoted_primary(plan, promotion_evidence) is not True:
                raise ValueError("live_postgres_promotion_verification_failed")
            promotion_sha256 = promotion_evidence.proof_sha256
            self._emit(
                audit, plan, "promotion_verified", phase,
                {
                    "provider": promotion_evidence.provider,
                    "operation_id": promotion_evidence.operation_id,
                    "target_id": promotion_evidence.target_id,
                    "state": promotion_evidence.state,
                    "writes_blocked": True,
                    "proof_sha256": promotion_sha256,
                },
            )

            phase = "leadership_authorization"
            reverify_fences("before_grant", phase)
            self._emit(
                audit, plan, "leadership_grant_requested", phase,
                {
                    "epoch": plan.next_epoch,
                    "leader_id": plan.candidate_leader_id,
                    "fencing_sha256": fencing_sha256,
                    "promotion_sha256": promotion_sha256,
                },
            )
            grant = grant_issuer.issue_grant(
                plan,
                fencing_sha256=fencing_sha256,
                promotion_sha256=promotion_sha256,
                idempotency_key=f"{plan.request_id}:leadership-grant",
            )
            self._validate_grant(plan, grant, self._now())
            self._emit(
                audit, plan, "leadership_grant_issued", phase,
                {
                    "grant_id": grant.grant_id,
                    "epoch": grant.epoch,
                    "leader_id": grant.leader_id,
                    "token_sha256": grant.token_sha256,
                    "expires_at": _aware_utc(
                        grant.expires_at, "grant_expires_at"
                    ).isoformat(),
                },
            )

            phase = "write_gate"
            reverify_fences("before_write_gate", phase)
            self._emit(
                audit, plan, "write_gate_open_requested", phase,
                {
                    "target_id": plan.candidate_primary_target,
                    "leader_id": plan.candidate_leader_id,
                    "epoch": plan.next_epoch,
                    "grant_id": grant.grant_id,
                },
            )
            write_gate_open_attempted = True
            gate_evidence = write_gate.open_writes(
                plan, grant, idempotency_key=f"{plan.request_id}:write-gate"
            )
            self._validate_write_gate_evidence(plan, gate_evidence)
            if write_gate.verify_writes_open(plan, grant, gate_evidence) is not True:
                raise ValueError("live_write_gate_verification_failed")
            self._emit(
                audit, plan, "write_gate_opened", phase,
                {
                    "provider": gate_evidence.provider,
                    "operation_id": gate_evidence.operation_id,
                    "proof_sha256": gate_evidence.proof_sha256,
                    "target_id": gate_evidence.target_id,
                    "epoch": gate_evidence.epoch,
                },
            )

            self._emit(
                audit, plan, "recovery_completed", "complete",
                {
                    "epoch": plan.next_epoch,
                    "leader_id": plan.candidate_leader_id,
                    "fencing_sha256": fencing_sha256,
                    "promotion_sha256": promotion_sha256,
                    "grant_id": grant.grant_id,
                    "write_gate_sha256": gate_evidence.proof_sha256,
                },
            )
            return RecoveryResult(
                request_id=plan.request_id,
                source_system_id=plan.source_system_id,
                leader_id=plan.candidate_leader_id,
                epoch=plan.next_epoch,
                fencing_sha256=fencing_sha256,
                promotion_sha256=promotion_sha256,
                grant_id=grant.grant_id,
                credential_reference=grant.credential_reference,
                write_gate_sha256=gate_evidence.proof_sha256,
            )
        except Exception as exc:
            write_gate_close_confirmed: bool | None = None
            if write_gate_open_attempted and grant is not None:
                try:
                    close_evidence = write_gate.close_writes(
                        plan, grant,
                        idempotency_key=f"{plan.request_id}:write-gate-close",
                    )
                    self._validate_write_gate_evidence(
                        plan, close_evidence, expected_state="closed"
                    )
                    if write_gate.verify_writes_closed(
                        plan, grant, close_evidence
                    ) is not True:
                        raise ValueError("live_write_gate_close_verification_failed")
                    write_gate_close_confirmed = True
                except Exception:
                    write_gate_close_confirmed = False
            audit_recorded = False
            try:
                if write_gate_close_confirmed is True:
                    self._emit(
                        audit, plan, "write_gate_closed_after_block", phase,
                        {
                            "target_id": plan.candidate_primary_target,
                            "epoch": plan.next_epoch,
                            "proof_sha256": close_evidence.proof_sha256,
                        },
                        scope=f"{phase}:{close_evidence.operation_id}",
                    )
                self._emit(
                    audit, plan, "recovery_blocked", phase,
                    {
                        "phase": phase,
                        "reason_code": type(exc).__name__,
                        "plan_sha256": plan_sha256,
                        "automatic_unfence_attempted": False,
                        "write_gate_close_confirmed": write_gate_close_confirmed,
                    },
                    scope=f"{phase}:{type(exc).__name__}:{write_gate_close_confirmed}",
                )
                audit_recorded = True
            except Exception:
                # The exception exposes that audit persistence failed; do not
                # claim a durable blocked event when the sink was unavailable.
                audit_recorded = False
            raise RecoveryBlocked(
                phase,
                type(exc).__name__,
                audit_recorded,
                write_gate_close_confirmed,
            ) from exc
