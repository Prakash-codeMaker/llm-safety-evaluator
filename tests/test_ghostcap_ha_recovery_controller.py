import hashlib
import unittest
from datetime import datetime, timedelta, timezone

from integrations.source_observer.ha_recovery_controller import (
    FencingEvidence,
    FencingRecoveryController,
    LeadershipGrant,
    PromotionEvidence,
    RecoveryBlocked,
    RecoveryPlan,
    WriteGateEvidence,
)


NOW = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
PROOF = hashlib.sha256(b"provider-proof").hexdigest()
TOKEN_HASH = hashlib.sha256(b"opaque-token").hexdigest()


def plan(**changes):
    values = {
        "request_id": "failover-2026-12-29-001",
        "source_system_id": "ghostcap-postgres-pgoutput:prod-a",
        "current_epoch": 7,
        "next_epoch": 8,
        "former_leader_id": "primary-a",
        "candidate_leader_id": "standby-b",
        "former_primary_target": "vm-primary-a",
        "candidate_primary_target": "vm-standby-b",
        "required_fencing_controls": ("compute_power_off", "write_network_isolation"),
    }
    values.update(changes)
    return RecoveryPlan(**values)


class Audit:
    def __init__(self):
        self.events = []

    def append(self, event):
        self.events.append(event)


class FakeFence:
    def __init__(self, name, *, valid_until=None, verify=True, mismatch=False):
        self.name = name
        self.valid_until = valid_until or NOW + timedelta(minutes=5)
        self.verify_result = verify
        self.mismatch = mismatch
        self.calls = []

    def fence(self, recovery_plan, control, *, idempotency_key):
        self.calls.append(("fence", control, idempotency_key))
        return FencingEvidence(
            request_id=recovery_plan.request_id,
            source_system_id=recovery_plan.source_system_id,
            former_leader_id=recovery_plan.former_leader_id,
            target_id="wrong-target" if self.mismatch else recovery_plan.former_primary_target,
            next_epoch=recovery_plan.next_epoch,
            control=control,
            provider="fake-" + self.name,
            operation_id="op-fence-" + control,
            observed_state="powered_off" if control == "compute_power_off" else "isolated",
            observed_at=NOW - timedelta(seconds=1),
            valid_until=self.valid_until,
            proof_sha256=PROOF,
        )

    def verify_fence(self, recovery_plan, control, evidence):
        self.calls.append(("verify", control))
        return self.verify_result


class FakePromotion:
    def __init__(self, *, writes_blocked=True, verify=True):
        self.writes_blocked = writes_blocked
        self.verify_result = verify
        self.calls = []

    def promote_standby(self, recovery_plan, *, idempotency_key):
        self.calls.append(("promote", idempotency_key))
        return PromotionEvidence(
            request_id=recovery_plan.request_id,
            source_system_id=recovery_plan.source_system_id,
            target_id=recovery_plan.candidate_primary_target,
            leader_id=recovery_plan.candidate_leader_id,
            epoch=recovery_plan.next_epoch,
            provider="fake-postgres-ha",
            operation_id="promote-op-1",
            state="primary",
            writes_blocked=self.writes_blocked,
            proof_sha256=PROOF,
        )

    def verify_promoted_primary(self, recovery_plan, evidence):
        self.calls.append(("verify_promotion",))
        return self.verify_result


class FakeGrantIssuer:
    def __init__(self, *, wrong_epoch=False):
        self.wrong_epoch = wrong_epoch
        self.calls = []

    def issue_grant(
        self, recovery_plan, *, fencing_sha256, promotion_sha256, idempotency_key
    ):
        self.calls.append((idempotency_key, fencing_sha256, promotion_sha256))
        return LeadershipGrant(
            grant_id="grant-8",
            source_system_id=recovery_plan.source_system_id,
            leader_id=recovery_plan.candidate_leader_id,
            epoch=recovery_plan.next_epoch - 1 if self.wrong_epoch else recovery_plan.next_epoch,
            token_sha256=TOKEN_HASH,
            credential_reference="secret://ghostcap/standby-b/epoch-8",
            expires_at=NOW + timedelta(minutes=4),
            active=True,
        )


class FakeWriteGate:
    def __init__(self, *, verify=True):
        self.verify_result = verify
        self.calls = []

    def open_writes(self, recovery_plan, grant, *, idempotency_key):
        self.calls.append(("open", idempotency_key, grant.grant_id))
        return WriteGateEvidence(
            request_id=recovery_plan.request_id,
            source_system_id=recovery_plan.source_system_id,
            target_id=recovery_plan.candidate_primary_target,
            leader_id=recovery_plan.candidate_leader_id,
            epoch=recovery_plan.next_epoch,
            provider="fake-write-router",
            operation_id="router-op-1",
            state="open",
            proof_sha256=PROOF,
        )

    def verify_writes_open(self, recovery_plan, grant, evidence):
        self.calls.append(("verify_open",))
        return self.verify_result

    def close_writes(self, recovery_plan, grant, *, idempotency_key):
        self.calls.append(("close", idempotency_key))
        return WriteGateEvidence(
            request_id=recovery_plan.request_id,
            source_system_id=recovery_plan.source_system_id,
            target_id=recovery_plan.candidate_primary_target,
            leader_id=recovery_plan.candidate_leader_id,
            epoch=recovery_plan.next_epoch,
            provider="fake-write-router",
            operation_id="router-close-op-1",
            state="closed",
            proof_sha256=PROOF,
        )

    def verify_writes_closed(self, recovery_plan, grant, evidence):
        self.calls.append(("verify_closed",))
        return True


class FencingRecoveryControllerTests(unittest.TestCase):
    def setUp(self):
        self.audit = Audit()
        self.fences = {
            "compute_power_off": FakeFence("compute"),
            "write_network_isolation": FakeFence("network"),
        }
        self.promotion = FakePromotion()
        self.issuer = FakeGrantIssuer()
        self.gate = FakeWriteGate()
        self.controller = FencingRecoveryController(clock=lambda: NOW)

    def execute(self, **overrides):
        args = {
            "fencing_adapters": self.fences,
            "promotion": self.promotion,
            "grant_issuer": self.issuer,
            "write_gate": self.gate,
            "audit": self.audit,
        }
        args.update(overrides)
        return self.controller.execute(plan(), **args)

    def event_types(self):
        return [event.event_type for event in self.audit.events]

    def test_happy_path_orders_fence_promotion_grant_and_write_gate(self):
        result = self.execute()
        self.assertEqual(result.epoch, 8)
        self.assertEqual(result.leader_id, "standby-b")
        self.assertEqual(result.grant_id, "grant-8")
        events = self.event_types()
        self.assertLess(events.index("fencing_verified"), events.index("promotion_requested"))
        self.assertLess(events.index("promotion_verified"), events.index("leadership_grant_requested"))
        self.assertLess(events.index("leadership_grant_issued"), events.index("write_gate_open_requested"))
        self.assertLess(events.index("write_gate_opened"), events.index("recovery_completed"))
        self.assertEqual(events[-1], "recovery_completed")
        self.assertNotIn("opaque-token", repr(self.audit.events))
        self.assertEqual(self.issuer.calls[0][0], "failover-2026-12-29-001:leadership-grant")

    def test_all_required_fencing_controls_must_be_verified_before_promotion(self):
        self.fences["write_network_isolation"].verify_result = False
        with self.assertRaises(RecoveryBlocked) as caught:
            self.execute()
        self.assertEqual(caught.exception.phase, "fencing")
        self.assertEqual(self.promotion.calls, [])
        self.assertEqual(self.issuer.calls, [])
        self.assertEqual(self.gate.calls, [])
        self.assertEqual(self.event_types()[-1], "recovery_blocked")

    def test_mismatched_old_primary_target_is_rejected(self):
        self.fences["compute_power_off"].mismatch = True
        with self.assertRaises(RecoveryBlocked):
            self.execute()
        self.assertEqual(self.promotion.calls, [])
        self.assertEqual(self.issuer.calls, [])

    def test_expired_fence_evidence_is_rejected(self):
        self.fences["compute_power_off"].valid_until = NOW
        with self.assertRaises(RecoveryBlocked):
            self.execute()
        self.assertEqual(self.promotion.calls, [])

    def test_missing_fencing_adapter_fails_before_audit_or_side_effects(self):
        with self.assertRaisesRegex(ValueError, "missing_fencing_adapters"):
            self.execute(fencing_adapters={"compute_power_off": self.fences["compute_power_off"]})
        self.assertEqual(self.audit.events, [])
        self.assertEqual(self.promotion.calls, [])

    def test_candidate_must_be_promoted_with_writes_still_blocked(self):
        self.promotion.writes_blocked = False
        with self.assertRaises(RecoveryBlocked) as caught:
            self.execute()
        self.assertEqual(caught.exception.phase, "postgres_promotion")
        self.assertEqual(self.issuer.calls, [])
        self.assertEqual(self.gate.calls, [])

    def test_wrong_epoch_grant_never_opens_write_gate(self):
        self.issuer.wrong_epoch = True
        with self.assertRaises(RecoveryBlocked) as caught:
            self.execute()
        self.assertEqual(caught.exception.phase, "leadership_authorization")
        self.assertEqual(self.gate.calls, [])

    def test_failed_write_gate_verification_does_not_report_completion(self):
        self.gate.verify_result = False
        with self.assertRaises(RecoveryBlocked) as caught:
            self.execute()
        self.assertEqual(caught.exception.phase, "write_gate")
        self.assertTrue(caught.exception.write_gate_close_confirmed)
        self.assertIn("close", [call[0] for call in self.gate.calls])
        self.assertNotIn("recovery_completed", self.event_types())
        self.assertEqual(self.event_types()[-1], "recovery_blocked")

    def test_audit_start_failure_stops_before_any_provider_action(self):
        class BrokenAudit:
            def append(self, event):
                raise OSError("audit unavailable")
        with self.assertRaises(RecoveryBlocked) as caught:
            self.execute(audit=BrokenAudit())
        self.assertEqual(caught.exception.phase, "audit_start")
        self.assertFalse(caught.exception.audit_recorded)
        self.assertEqual(self.promotion.calls, [])
        self.assertEqual(self.issuer.calls, [])
        self.assertEqual(self.gate.calls, [])
        self.assertEqual(self.fences["compute_power_off"].calls, [])

    def test_plan_rejects_epoch_skip_and_same_leader(self):
        with self.assertRaisesRegex(ValueError, "next_epoch_must_be_exact_successor"):
            plan(next_epoch=9).validate()
        with self.assertRaisesRegex(ValueError, "leader_identity_must_change"):
            plan(candidate_leader_id="primary-a").validate()

    def test_audit_event_ids_are_stable_and_payloads_are_hashed(self):
        self.execute()
        started = self.audit.events[0]
        self.assertEqual(
            started.event_id,
            "failover-2026-12-29-001:recovery_started:global",
        )
        for event in self.audit.events:
            self.assertEqual(len(event.payload_sha256), 64)
            self.assertNotIn("leadership_token", event.payload)
            self.assertNotIn("token", event.payload)

    def test_uncertain_gate_open_is_closed_before_returning_blocked(self):
        class GateTimeoutAfterOpen(FakeWriteGate):
            def open_writes(self, recovery_plan, grant, *, idempotency_key):
                self.calls.append(("open_timeout", idempotency_key))
                raise TimeoutError("provider timed out after applying request")

        gate = GateTimeoutAfterOpen()
        with self.assertRaises(RecoveryBlocked) as caught:
            self.execute(write_gate=gate)
        self.assertEqual(caught.exception.phase, "write_gate")
        self.assertTrue(caught.exception.write_gate_close_confirmed)
        self.assertIn("close", [call[0] for call in gate.calls])

    def test_gate_close_failure_is_reported_as_unconfirmed(self):
        class CannotConfirmClose(FakeWriteGate):
            def verify_writes_closed(self, recovery_plan, grant, evidence):
                self.calls.append(("verify_closed",))
                return False

        self.gate = CannotConfirmClose(verify=False)
        with self.assertRaises(RecoveryBlocked) as caught:
            self.execute()
        self.assertFalse(caught.exception.write_gate_close_confirmed)
        blocked = self.audit.events[-1]
        self.assertEqual(blocked.event_type, "recovery_blocked")
        self.assertIs(blocked.payload["write_gate_close_confirmed"], False)

    def test_final_audit_failure_closes_write_gate(self):
        class FailCompletionAudit(Audit):
            def append(self, event):
                if event.event_type == "recovery_completed":
                    raise OSError("final audit append failed")
                super().append(event)

        audit = FailCompletionAudit()
        with self.assertRaises(RecoveryBlocked) as caught:
            self.execute(audit=audit)
        self.assertTrue(caught.exception.write_gate_close_confirmed)
        self.assertIn(
            "write_gate_closed_after_block",
            [event.event_type for event in audit.events],
        )

    def test_old_primary_must_remain_fenced_after_grant_issuance(self):
        controller = self.controller
        issuer = self.issuer
        fence = self.fences["write_network_isolation"]

        class ReenableFenceDuringGrant(FakeGrantIssuer):
            def issue_grant(self, recovery_plan, **kwargs):
                grant = super().issue_grant(recovery_plan, **kwargs)
                fence.verify_result = False
                return grant

        with self.assertRaises(RecoveryBlocked) as caught:
            self.execute(grant_issuer=ReenableFenceDuringGrant())
        self.assertEqual(caught.exception.phase, "write_gate")
        self.assertEqual(self.gate.calls, [])
        self.assertEqual(self.event_types()[-1], "recovery_blocked")
        self.assertNotIn("recovery_completed", self.event_types())

    def test_grant_expiry_is_checked_before_write_gate(self):
        class ExpiredIssuer(FakeGrantIssuer):
            def issue_grant(self, recovery_plan, **kwargs):
                grant = super().issue_grant(recovery_plan, **kwargs)
                return LeadershipGrant(
                    **{
                        **grant.__dict__,
                        "expires_at": NOW,
                    }
                )
        self.issuer = ExpiredIssuer()
        with self.assertRaises(RecoveryBlocked):
            self.execute()
        self.assertEqual(self.gate.calls, [])


if __name__ == "__main__":
    unittest.main()
