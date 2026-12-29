import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from integrations.source_observer.aws_ec2_fencing import (
    AWS_EC2_STOP_INSTANCE,
    AwsEc2FencingError,
    AwsEc2StopFence,
)
from integrations.source_observer.ha_recovery_controller import (
    FencingRecoveryController,
    RecoveryBlocked,
    RecoveryPlan,
)


NOW = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
INSTANCE_ID = "i-0123456789abcdef0"
VOLUME_ID = "vol-0123456789abcdef0"
ACCOUNT_ID = "123456789012"
REGION = "ap-south-1"


def make_plan(**changes):
    values = {
        "request_id": "aws-fence-2026-12-29-001",
        "source_system_id": "ghostcap-postgres-pgoutput:prod-a",
        "current_epoch": 10,
        "next_epoch": 11,
        "former_leader_id": "primary-a",
        "candidate_leader_id": "standby-b",
        "former_primary_target": INSTANCE_ID,
        "candidate_primary_target": "vm-standby-b",
        "required_fencing_controls": (AWS_EC2_STOP_INSTANCE,),
    }
    values.update(changes)
    return RecoveryPlan(**values)


class FakeWaiter:
    def __init__(self, ec2, *, fail=False):
        self.ec2 = ec2
        self.fail = fail
        self.calls = []

    def wait(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise TimeoutError("EC2 stopped waiter timed out")
        self.ec2.instance_state = "stopped"


class FakeEC2:
    def __init__(
        self,
        *,
        state="running",
        root_device_type="ebs",
        multi_attach=False,
        volume_attachments=None,
        tags=None,
        waiter_fails=False,
    ):
        self.meta = SimpleNamespace(region_name=REGION)
        self.instance_state = state
        self.root_device_type = root_device_type
        self.multi_attach = multi_attach
        self.volume_attachments = volume_attachments or [
            {"InstanceId": INSTANCE_ID, "State": "attached"}
        ]
        self.tags = tags or {
            "GhostcapManaged": "true",
            "GhostcapRole": "primary",
            "GhostcapSourceSystemId": "ghostcap-postgres-pgoutput:prod-a",
            "GhostcapLeaderId": "primary-a",
        }
        self.waiter = FakeWaiter(self, fail=waiter_fails)
        self.stop_calls = []
        self.describe_calls = 0
        self.volume_calls = 0
        self.stop_error_after_apply = False
        self.stop_error_without_apply = False
        self.disable_api_stop = False

    @staticmethod
    def _meta(name):
        return {"ResponseMetadata": {"RequestId": name}}

    def describe_instances(self, *, InstanceIds):
        self.describe_calls += 1
        if InstanceIds != [INSTANCE_ID]:
            raise AssertionError("adapter described an unexpected instance")
        return {
            **self._meta(f"describe-{self.describe_calls}"),
            "Reservations": [{
                "Instances": [{
                    "InstanceId": INSTANCE_ID,
                    "State": {"Name": self.instance_state},
                    "RootDeviceType": self.root_device_type,
                    "Tags": [{"Key": k, "Value": v} for k, v in self.tags.items()],
                    "BlockDeviceMappings": [{"Ebs": {"VolumeId": VOLUME_ID}}],
                }]
            }],
        }

    def describe_instance_attribute(self, *, InstanceId, Attribute):
        if InstanceId != INSTANCE_ID or Attribute != "disableApiStop":
            raise AssertionError("adapter requested an unexpected instance attribute")
        return {
            **self._meta("stop-protection"),
            "DisableApiStop": {"Value": self.disable_api_stop},
        }

    def describe_volumes(self, *, VolumeIds):
        self.volume_calls += 1
        if VolumeIds != [VOLUME_ID]:
            raise AssertionError("adapter queried an unexpected volume")
        return {
            **self._meta(f"volumes-{self.volume_calls}"),
            "Volumes": [{
                "VolumeId": VOLUME_ID,
                "MultiAttachEnabled": self.multi_attach,
                "Attachments": self.volume_attachments,
            }],
        }

    def stop_instances(self, *, InstanceIds):
        self.stop_calls.append(InstanceIds)
        if InstanceIds != [INSTANCE_ID]:
            raise AssertionError("adapter stopped an unexpected instance")
        if self.stop_error_without_apply:
            raise TimeoutError("stop request timed out without state change")
        self.instance_state = "stopping"
        if self.stop_error_after_apply:
            raise TimeoutError("stop request timed out after AWS accepted it")
        return self._meta("stop-request-1")

    def get_waiter(self, name):
        if name != "instance_stopped":
            raise AssertionError("unexpected waiter")
        return self.waiter


class FakeSTS:
    def __init__(self, account=ACCOUNT_ID):
        self.account = account
        self.calls = 0

    def get_caller_identity(self):
        self.calls += 1
        return {"Account": self.account, "Arn": "arn:aws:iam::123456789012:role/ghostcap-fencer"}


def adapter(ec2=None, sts=None, **kwargs):
    options = {
        "waiter_delay_seconds": 1,
        "waiter_max_attempts": 3,
        "evidence_ttl_seconds": 600,
        "clock": lambda: NOW,
    }
    options.update(kwargs)
    return AwsEc2StopFence(
        ec2_client=ec2 or FakeEC2(),
        sts_client=sts or FakeSTS(),
        expected_account_id=ACCOUNT_ID,
        expected_region=REGION,
        **options,
    )


class AwsEc2StopFenceTests(unittest.TestCase):
    def test_stop_then_live_verify_produces_scope_bound_evidence(self):
        ec2 = FakeEC2()
        sts = FakeSTS()
        fence = adapter(ec2, sts)
        recovery_plan = make_plan()
        evidence = fence.fence(
            recovery_plan,
            AWS_EC2_STOP_INSTANCE,
            idempotency_key="aws-fence-2026-12-29-001:fence:aws_ec2_stop_instance",
        )
        self.assertEqual(ec2.instance_state, "stopped")
        self.assertEqual(ec2.stop_calls, [[INSTANCE_ID]])
        self.assertEqual(evidence.provider, "aws_ec2")
        self.assertEqual(evidence.target_id, INSTANCE_ID)
        self.assertEqual(evidence.observed_state, "stopped")
        self.assertEqual(len(evidence.proof_sha256), 64)
        self.assertTrue(fence.verify_fence(recovery_plan, AWS_EC2_STOP_INSTANCE, evidence))
        self.assertGreaterEqual(sts.calls, 2)

    def test_retry_when_instance_already_stopped_is_idempotent(self):
        ec2 = FakeEC2(state="stopped")
        fence = adapter(ec2)
        evidence = fence.fence(
            make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="retry-1"
        )
        self.assertEqual(ec2.stop_calls, [])
        self.assertTrue(fence.verify_fence(make_plan(), AWS_EC2_STOP_INSTANCE, evidence))

    def test_stop_timeout_after_provider_acceptance_is_reconciled(self):
        ec2 = FakeEC2()
        ec2.stop_error_after_apply = True
        fence = adapter(ec2)
        evidence = fence.fence(
            make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="timeout-after-apply"
        )
        self.assertEqual(ec2.instance_state, "stopped")
        self.assertTrue(fence.verify_fence(make_plan(), AWS_EC2_STOP_INSTANCE, evidence))

    def test_stop_timeout_without_state_change_is_failed_closed(self):
        ec2 = FakeEC2()
        ec2.stop_error_without_apply = True
        fence = adapter(ec2)
        with self.assertRaises(TimeoutError):
            fence.fence(make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="no-apply")
        self.assertEqual(ec2.instance_state, "running")

    def test_waiter_timeout_does_not_claim_fence(self):
        ec2 = FakeEC2(waiter_fails=True)
        fence = adapter(ec2)
        with self.assertRaisesRegex(TimeoutError, "waiter timed out"):
            fence.fence(make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="wait-timeout")
        self.assertEqual(ec2.instance_state, "stopping")
        self.assertFalse(
            fence.verify_fence(
                make_plan(),
                AWS_EC2_STOP_INSTANCE,
                # A valid-shape evidence object is required for the verifier;
                # None is rejected as untrusted evidence.
                None,
            )
        )

    def test_instance_store_root_is_rejected_without_stopping(self):
        ec2 = FakeEC2(root_device_type="instance-store")
        with self.assertRaisesRegex(AwsEc2FencingError, "instance_store_root"):
            adapter(ec2).fence(make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="x")
        self.assertEqual(ec2.stop_calls, [])

    def test_multi_attach_volume_is_rejected(self):
        ec2 = FakeEC2(multi_attach=True)
        with self.assertRaisesRegex(AwsEc2FencingError, "multi_attach"):
            adapter(ec2).fence(make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="x")
        self.assertEqual(ec2.stop_calls, [])

    def test_volume_attached_to_another_instance_is_rejected(self):
        ec2 = FakeEC2(
            volume_attachments=[
                {"InstanceId": "i-aaaaaaaa", "State": "attached"}
            ]
        )
        with self.assertRaisesRegex(AwsEc2FencingError, "attachment_identity"):
            adapter(ec2).fence(make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="x")
        self.assertEqual(ec2.stop_calls, [])

    def test_required_ghostcap_tags_are_enforced(self):
        ec2 = FakeEC2()
        ec2.tags["GhostcapLeaderId"] = "different-leader"
        with self.assertRaisesRegex(AwsEc2FencingError, "tags_mismatch"):
            adapter(ec2).fence(make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="x")
        self.assertEqual(ec2.stop_calls, [])

    def test_account_mismatch_is_rejected_before_ec2_actions(self):
        ec2 = FakeEC2()
        sts = FakeSTS(account="000000000000")
        with self.assertRaisesRegex(AwsEc2FencingError, "account_id_mismatch"):
            adapter(ec2, sts).fence(make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="x")
        self.assertEqual(ec2.stop_calls, [])

    def test_non_ec2_target_and_wrong_control_are_rejected(self):
        fence = adapter()
        with self.assertRaisesRegex(AwsEc2FencingError, "must_be_ec2_instance_id"):
            fence.fence(
                make_plan(former_primary_target="not-an-instance"),
                AWS_EC2_STOP_INSTANCE,
                idempotency_key="x",
            )
        with self.assertRaisesRegex(ValueError, "unsupported_aws"):
            fence.fence(make_plan(), "aws_ec2_terminate_instance", idempotency_key="x")

    def test_verification_rejects_restart_or_epoch_scope_mismatch(self):
        ec2 = FakeEC2()
        fence = adapter(ec2)
        recovery_plan = make_plan()
        evidence = fence.fence(
            recovery_plan, AWS_EC2_STOP_INSTANCE, idempotency_key="x"
        )
        ec2.instance_state = "running"
        self.assertFalse(fence.verify_fence(recovery_plan, AWS_EC2_STOP_INSTANCE, evidence))
        ec2.instance_state = "stopped"
        self.assertFalse(
            fence.verify_fence(
                make_plan(next_epoch=12),
                AWS_EC2_STOP_INSTANCE,
                evidence,
            )
        )

    def test_aws_control_plane_partition_blocks_controller_before_promotion(self):
        class PartitionedEc2(FakeEC2):
            def describe_instances(self, *, InstanceIds):
                raise TimeoutError("simulated AWS control-plane network partition")

        class Audit:
            def __init__(self):
                self.events = []
            def append(self, event):
                self.events.append(event)

        class Promotion:
            def __init__(self):
                self.calls = 0
            def promote_standby(self, *args, **kwargs):
                self.calls += 1
                raise AssertionError("promotion must not run without a verified fence")
            def verify_promoted_primary(self, *args, **kwargs):
                return False

        class GrantIssuer:
            def issue_grant(self, *args, **kwargs):
                raise AssertionError("grant must not run")
        class WriteGate:
            def open_writes(self, *args, **kwargs):
                raise AssertionError("write gate must not open")
            def verify_writes_open(self, *args, **kwargs):
                return False

        promotion = Promotion()
        audit = Audit()
        adapter_instance = adapter(PartitionedEc2())
        controller = FencingRecoveryController(clock=lambda: NOW)
        with self.assertRaises(RecoveryBlocked) as caught:
            controller.execute(
                make_plan(),
                fencing_adapters={AWS_EC2_STOP_INSTANCE: adapter_instance},
                promotion=promotion,
                grant_issuer=GrantIssuer(),
                write_gate=WriteGate(),
                audit=audit,
            )
        self.assertEqual(caught.exception.phase, "fencing")
        self.assertEqual(promotion.calls, 0)
        self.assertEqual(audit.events[-1].event_type, "recovery_blocked")

    def test_drill_mode_requires_test_tags_and_disabled_stop_protection(self):
        tags = {
            "GhostcapManaged": "true",
            "GhostcapRole": "primary",
            "GhostcapSourceSystemId": "ghostcap-postgres-pgoutput:prod-a",
            "GhostcapLeaderId": "primary-a",
            "GhostcapDrillAllowed": "true",
            "GhostcapEnvironment": "test",
        }
        ec2 = FakeEC2(tags=tags)
        drill_fence = adapter(ec2, require_drill_tags=True)
        evidence = drill_fence.fence(
            make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="drill-only"
        )
        self.assertTrue(
            drill_fence.verify_fence(make_plan(), AWS_EC2_STOP_INSTANCE, evidence)
        )

        missing_marker = dict(tags)
        del missing_marker["GhostcapDrillAllowed"]
        rejected = FakeEC2(tags=missing_marker)
        with self.assertRaisesRegex(AwsEc2FencingError, "tags_mismatch"):
            adapter(rejected, require_drill_tags=True).fence(
                make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="missing-marker"
            )
        self.assertEqual(rejected.stop_calls, [])

        protected = FakeEC2(tags=tags)
        protected.disable_api_stop = True
        with self.assertRaisesRegex(AwsEc2FencingError, "stop_protection"):
            adapter(protected, require_drill_tags=True).fence(
                make_plan(), AWS_EC2_STOP_INSTANCE, idempotency_key="protected"
            )
        self.assertEqual(protected.stop_calls, [])

    def test_constructor_rejects_region_mismatch(self):
        ec2 = FakeEC2()
        ec2.meta.region_name = "us-east-1"
        with self.assertRaisesRegex(ValueError, "region_does_not_match"):
            adapter(ec2)

    def test_constructor_rejects_non_positive_wait_and_evidence_values(self):
        ec2 = FakeEC2()
        with self.assertRaisesRegex(ValueError, "waiter_max_attempts"):
            adapter(ec2, waiter_max_attempts=0)
        with self.assertRaisesRegex(ValueError, "evidence_ttl"):
            adapter(ec2, evidence_ttl_seconds=0)


if __name__ == "__main__":
    unittest.main()
