"""Moto-backed AWS API integration tests for the GHOSTCAP EC2 fence.

These tests use real boto3 clients intercepted by Moto. They never contact AWS
and do not require AWS credentials, an AWS account, or billable infrastructure.
"""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

import boto3
from moto import mock_aws

from integrations.source_observer.aws_ec2_fencing import (
    AWS_EC2_STOP_INSTANCE,
    AwsEc2FencingError,
    AwsEc2StopFence,
)
from integrations.source_observer.ha_recovery_controller import RecoveryPlan


ACCOUNT_ID = "123456789012"
REGION = "ap-south-1"
SOURCE_SYSTEM_ID = "ghostcap-postgres-pgoutput:moto-test"
LEADER_ID = "primary-moto-test"
NOW = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)

class MotoEc2ClientCompatibility:
    """Expose an AWS-documented default omitted by Moto for gp2 test volumes.

    Moto's EC2 model leaves MultiAttachEnabled unset on volumes created as an
    instance's default gp2 root disk. AWS documents gp2 as not Multi-Attach
    capable and its DescribeVolumes examples return MultiAttachEnabled=false.
    Keep GHOSTCAP's fail-closed unknown-value check unchanged; normalize only
    this unambiguous Moto fixture case at the test boundary.
    """

    _NON_MULTI_ATTACH_VOLUME_TYPES = {"gp2", "gp3", "gp3a", "standard", "st1", "sc1"}

    def __init__(self, client) -> None:
        self._client = client
        self.meta = client.meta

    def __getattr__(self, name):
        return getattr(self._client, name)

    def describe_volumes(self, *, VolumeIds):
        response = self._client.describe_volumes(VolumeIds=VolumeIds)
        for volume in response.get("Volumes", []):
            if (
                volume.get("MultiAttachEnabled") is None
                and volume.get("VolumeType") in self._NON_MULTI_ATTACH_VOLUME_TYPES
            ):
                volume["MultiAttachEnabled"] = False
        return response


class MotoCompatibleSession:
    """Keep boto3 STS intact and apply the narrow EC2 response compatibility."""

    def __init__(self, session) -> None:
        self._session = session

    def client(self, service, *, region_name):
        client = self._session.client(service, region_name=region_name)
        if service == "ec2":
            return MotoEc2ClientCompatibility(client)
        return client


REQUIRED_TAGS = {
    "GhostcapManaged": "true",
    "GhostcapRole": "primary",
    "GhostcapSourceSystemId": SOURCE_SYSTEM_ID,
    "GhostcapLeaderId": LEADER_ID,
    "GhostcapDrillAllowed": "true",
    "GhostcapEnvironment": "test",
}


def make_plan(instance_id: str) -> RecoveryPlan:
    return RecoveryPlan(
        request_id="moto-ec2-fence-2026-12-29-001",
        source_system_id=SOURCE_SYSTEM_ID,
        current_epoch=7,
        next_epoch=8,
        former_leader_id=LEADER_ID,
        candidate_leader_id="standby-moto-test",
        former_primary_target=instance_id,
        candidate_primary_target="standby-target-moto-test",
        required_fencing_controls=(AWS_EC2_STOP_INSTANCE,),
    )


class AwsEc2StopFenceMotoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.aws = mock_aws()
        self.aws.start()
        self.addCleanup(self.aws.stop)

        # Explicit dummy credentials are consumed by Moto's in-process
        # interceptors. They are not real credentials and make no network call.
        self.session = boto3.Session(
            aws_access_key_id="moto-test-access-key",
            aws_secret_access_key="moto-test-secret-key",
            aws_session_token="moto-test-session-token",
            region_name=REGION,
        )
        self.ec2 = self.session.client("ec2", region_name=REGION)
        self.instance_id = self._launch_tagged_instance()
        self.plan = make_plan(self.instance_id)

    def _launch_tagged_instance(self) -> str:
        response = self.ec2.run_instances(
            ImageId="ami-12345678",
            InstanceType="t3.micro",
            MinCount=1,
            MaxCount=1,
            DisableApiStop=False,
            TagSpecifications=[{
                "ResourceType": "instance",
                "Tags": [
                    {"Key": key, "Value": value}
                    for key, value in REQUIRED_TAGS.items()
                ],
            }],
        )
        instance_id = response["Instances"][0]["InstanceId"]
        self.assertTrue(instance_id.startswith("i-"))
        return instance_id

    def _fence(self, *, expected_account_id: str = ACCOUNT_ID) -> AwsEc2StopFence:
        return AwsEc2StopFence.from_boto3_session(
            MotoCompatibleSession(self.session),
            expected_account_id=expected_account_id,
            expected_region=REGION,
            waiter_delay_seconds=1,
            waiter_max_attempts=5,
            evidence_ttl_seconds=600,
            require_drill_tags=True,
            clock=lambda: NOW,
        )

    def _instance_state(self) -> str:
        response = self.ec2.describe_instances(InstanceIds=[self.instance_id])
        return response["Reservations"][0]["Instances"][0]["State"]["Name"]

    def test_read_only_inspection_uses_boto3_and_makes_no_state_change(self) -> None:
        snapshot = self._fence()._inspect(self.plan)

        self.assertEqual(snapshot["account_id"], ACCOUNT_ID)
        self.assertEqual(snapshot["region"], REGION)
        self.assertEqual(snapshot["instance_id"], self.instance_id)
        self.assertEqual(snapshot["state"], "running")
        self.assertTrue(snapshot["volume_ids"])
        self.assertEqual(self._instance_state(), "running")

    def test_stop_and_fresh_live_verification_produce_bound_evidence(self) -> None:
        fence = self._fence()

        evidence = fence.fence(
            self.plan,
            AWS_EC2_STOP_INSTANCE,
            idempotency_key="moto-test:fence:1",
        )

        self.assertEqual(self._instance_state(), "stopped")
        self.assertEqual(evidence.target_id, self.instance_id)
        self.assertEqual(evidence.observed_state, "stopped")
        self.assertTrue(evidence.operation_id)
        self.assertEqual(len(evidence.proof_sha256), 64)
        self.assertTrue(
            fence.verify_fence(self.plan, AWS_EC2_STOP_INSTANCE, evidence)
        )

    def test_wrong_expected_account_fails_before_ec2_stop(self) -> None:
        fence = self._fence(expected_account_id="000000000000")

        with self.assertRaisesRegex(AwsEc2FencingError, "account_id_mismatch"):
            fence.fence(
                self.plan,
                AWS_EC2_STOP_INSTANCE,
                idempotency_key="moto-test:wrong-account",
            )

        self.assertEqual(self._instance_state(), "running")

    def test_missing_drill_marker_fails_closed_without_stopping(self) -> None:
        self.ec2.delete_tags(
            Resources=[self.instance_id],
            Tags=[{"Key": "GhostcapDrillAllowed"}],
        )

        with self.assertRaisesRegex(AwsEc2FencingError, "tags_mismatch"):
            self._fence().fence(
                self.plan,
                AWS_EC2_STOP_INSTANCE,
                idempotency_key="moto-test:missing-drill-marker",
            )

        self.assertEqual(self._instance_state(), "running")

    def test_stop_protection_fails_closed_without_stopping(self) -> None:
        self.ec2.modify_instance_attribute(
            InstanceId=self.instance_id,
            Attribute="disableApiStop",
            Value="true",
        )

        with self.assertRaisesRegex(AwsEc2FencingError, "stop_protection"):
            self._fence().fence(
                self.plan,
                AWS_EC2_STOP_INSTANCE,
                idempotency_key="moto-test:stop-protected",
            )

        self.assertEqual(self._instance_state(), "running")

    def test_wrong_source_leader_binding_fails_closed_without_stopping(self) -> None:
        self.ec2.create_tags(
            Resources=[self.instance_id],
            Tags=[{"Key": "GhostcapLeaderId", "Value": "another-leader"}],
        )

        with self.assertRaisesRegex(AwsEc2FencingError, "tags_mismatch"):
            self._fence().fence(
                self.plan,
                AWS_EC2_STOP_INSTANCE,
                idempotency_key="moto-test:wrong-leader",
            )

        self.assertEqual(self._instance_state(), "running")


if __name__ == "__main__":
    unittest.main()
