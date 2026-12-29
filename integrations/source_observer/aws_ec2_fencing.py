"""AWS EC2 compute fencing adapter for the GHOSTCAP HA recovery controller.

This adapter stops one explicitly tagged, EBS-backed EC2 instance and verifies
its live stopped state. It never starts, reboots, terminates, or force-stops an
instance. It is a compute fence only: shared storage, external writers, network
paths, database promotion and the application write gate need their own controls.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .ha_recovery_controller import FencingEvidence, RecoveryPlan


AWS_EC2_STOP_INSTANCE = "aws_ec2_stop_instance"
_INSTANCE_ID_RE = re.compile(r"^i-[0-9a-f]{8}(?:[0-9a-f]{9})?$")
_ACCOUNT_ID_RE = re.compile(r"^[0-9]{12}$")


class AwsEc2FencingError(RuntimeError):
    """AWS EC2 state or identity did not satisfy the configured fencing contract."""


def _request_id(response: dict[str, Any], label: str) -> str:
    metadata = response.get("ResponseMetadata") or {}
    value = metadata.get("RequestId")
    if not isinstance(value, str) or not value.strip():
        raise AwsEc2FencingError(f"{label}_missing_aws_request_id")
    return value


def _sha256(payload: dict[str, object]) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class AwsEc2StopFence:
    """Stop and verify the former primary EC2 instance using the AWS API.

    Required instance tags:
      GhostcapManaged=true
      GhostcapRole=primary
      GhostcapSourceSystemId=<RecoveryPlan.source_system_id>
      GhostcapLeaderId=<RecoveryPlan.former_leader_id>

    All attached block-device mappings must be EBS-backed. EBS volumes must be
    non-Multi-Attach and attached only to this instance. The adapter fails closed
    if it cannot prove those preconditions.
    """

    CONTROL = AWS_EC2_STOP_INSTANCE
    PROVIDER = "aws_ec2"

    def __init__(
        self,
        *,
        ec2_client: Any,
        sts_client: Any,
        expected_account_id: str,
        expected_region: str,
        waiter_delay_seconds: int = 5,
        waiter_max_attempts: int = 120,
        evidence_ttl_seconds: int = 1800,
        require_drill_tags: bool = False,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(expected_account_id, str) or not _ACCOUNT_ID_RE.fullmatch(
            expected_account_id
        ):
            raise ValueError("expected_account_id_must_be_12_digits")
        if not isinstance(expected_region, str) or not expected_region.strip():
            raise ValueError("expected_region_required")
        if isinstance(waiter_delay_seconds, bool) or not isinstance(
            waiter_delay_seconds, int
        ) or waiter_delay_seconds < 1:
            raise ValueError("waiter_delay_seconds_must_be_positive")
        if isinstance(waiter_max_attempts, bool) or not isinstance(
            waiter_max_attempts, int
        ) or waiter_max_attempts < 1:
            raise ValueError("waiter_max_attempts_must_be_positive")
        if isinstance(evidence_ttl_seconds, bool) or not isinstance(
            evidence_ttl_seconds, int
        ) or evidence_ttl_seconds < 1:
            raise ValueError("evidence_ttl_seconds_must_be_positive")
        if not isinstance(require_drill_tags, bool):
            raise ValueError("require_drill_tags_must_be_boolean")
        if ec2_client is None or sts_client is None:
            raise ValueError("ec2_and_sts_clients_required")
        client_region = getattr(getattr(ec2_client, "meta", None), "region_name", None)
        if client_region != expected_region:
            raise ValueError("ec2_client_region_does_not_match_expected_region")

        self.ec2 = ec2_client
        self.sts = sts_client
        self.expected_account_id = expected_account_id
        self.expected_region = expected_region
        self.waiter_delay_seconds = waiter_delay_seconds
        self.waiter_max_attempts = waiter_max_attempts
        self.evidence_ttl = timedelta(seconds=evidence_ttl_seconds)
        self.require_drill_tags = require_drill_tags
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    @classmethod
    def from_boto3_session(
        cls,
        session: Any,
        *,
        expected_account_id: str,
        expected_region: str,
        **kwargs: Any,
    ) -> "AwsEc2StopFence":
        """Build clients from a boto3 Session using its normal credential chain."""
        if session is None or not callable(getattr(session, "client", None)):
            raise ValueError("boto3_session_required")
        ec2 = session.client("ec2", region_name=expected_region)
        sts = session.client("sts", region_name=expected_region)
        return cls(
            ec2_client=ec2,
            sts_client=sts,
            expected_account_id=expected_account_id,
            expected_region=expected_region,
            **kwargs,
        )

    def _now(self) -> datetime:
        value = self.clock()
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise AwsEc2FencingError("adapter_clock_must_return_aware_datetime")
        try:
            return value.astimezone(timezone.utc)
        except (ValueError, OverflowError) as exc:
            raise AwsEc2FencingError("adapter_clock_invalid") from exc

    def _assert_account(self) -> str:
        identity = self.sts.get_caller_identity()
        account_id = identity.get("Account")
        if account_id != self.expected_account_id:
            raise AwsEc2FencingError("aws_account_id_mismatch")
        if not identity.get("Arn"):
            raise AwsEc2FencingError("aws_caller_identity_arn_missing")
        return account_id

    @staticmethod
    def _instance_id(plan: RecoveryPlan) -> str:
        target = plan.former_primary_target
        if not isinstance(target, str) or not _INSTANCE_ID_RE.fullmatch(target):
            raise AwsEc2FencingError("former_primary_target_must_be_ec2_instance_id")
        return target

    @staticmethod
    def _tags(instance: dict[str, Any]) -> dict[str, str]:
        return {
            item.get("Key"): item.get("Value")
            for item in instance.get("Tags", [])
            if isinstance(item, dict) and isinstance(item.get("Key"), str)
        }

    def _inspect(self, plan: RecoveryPlan) -> dict[str, Any]:
        """Read current AWS identity, instance state, tags and EBS attachment state."""
        account_id = self._assert_account()
        instance_id = self._instance_id(plan)
        response = self.ec2.describe_instances(InstanceIds=[instance_id])
        describe_request_id = _request_id(response, "describe_instances")
        instances = [
            instance
            for reservation in response.get("Reservations", [])
            for instance in reservation.get("Instances", [])
        ]
        if len(instances) != 1 or instances[0].get("InstanceId") != instance_id:
            raise AwsEc2FencingError("former_primary_instance_not_found_exactly_once")
        instance = instances[0]

        tags = self._tags(instance)
        expected_tags = {
            "GhostcapManaged": "true",
            "GhostcapRole": "primary",
            "GhostcapSourceSystemId": plan.source_system_id,
            "GhostcapLeaderId": plan.former_leader_id,
        }
        if self.require_drill_tags:
            expected_tags.update({
                "GhostcapDrillAllowed": "true",
                "GhostcapEnvironment": "test",
            })
            if "aws:autoscaling:groupName" in tags:
                raise AwsEc2FencingError("autoscaling_managed_drill_target_not_supported")
        if any(tags.get(key) != value for key, value in expected_tags.items()):
            raise AwsEc2FencingError("former_primary_ghostcap_tags_mismatch")
        if self.require_drill_tags:
            stop_protection = self.ec2.describe_instance_attribute(
                InstanceId=instance_id, Attribute="disableApiStop"
            )
            _request_id(stop_protection, "describe_instance_attribute")
            disabled = (stop_protection.get("DisableApiStop") or {}).get("Value")
            if disabled is not False:
                raise AwsEc2FencingError("drill_api_stop_protection_enabled_or_unknown")
        if instance.get("RootDeviceType") != "ebs":
            raise AwsEc2FencingError("instance_store_root_cannot_be_stopped")
        if instance.get("InstanceLifecycle") == "spot":
            raise AwsEc2FencingError("spot_instance_not_supported_for_fencing")

        block_mappings = instance.get("BlockDeviceMappings") or []
        volume_ids: list[str] = []
        for mapping in block_mappings:
            ebs = mapping.get("Ebs") if isinstance(mapping, dict) else None
            volume_id = ebs.get("VolumeId") if isinstance(ebs, dict) else None
            if not isinstance(volume_id, str) or not volume_id.startswith("vol-"):
                raise AwsEc2FencingError("all_block_devices_must_be_ebs_volumes")
            volume_ids.append(volume_id)
        volume_ids = sorted(set(volume_ids))
        if not volume_ids:
            raise AwsEc2FencingError("former_primary_has_no_verified_ebs_volumes")

        volumes_response = self.ec2.describe_volumes(VolumeIds=volume_ids)
        volumes_request_id = _request_id(volumes_response, "describe_volumes")
        volumes = volumes_response.get("Volumes", [])
        if {item.get("VolumeId") for item in volumes} != set(volume_ids):
            raise AwsEc2FencingError("ebs_volume_inventory_mismatch")
        for volume in volumes:
            if volume.get("MultiAttachEnabled") is not False:
                raise AwsEc2FencingError("ebs_multi_attach_volume_not_supported")
            attachments = volume.get("Attachments") or []
            if len(attachments) != 1:
                raise AwsEc2FencingError("ebs_volume_attachment_count_not_one")
            attachment = attachments[0]
            if (
                attachment.get("InstanceId") != instance_id
                or attachment.get("State") != "attached"
            ):
                raise AwsEc2FencingError("ebs_volume_attachment_identity_mismatch")

        state = (instance.get("State") or {}).get("Name")
        if state not in {"pending", "running", "stopping", "stopped", "shutting-down", "terminated"}:
            raise AwsEc2FencingError("unknown_ec2_instance_state")

        return {
            "account_id": account_id,
            "region": self.expected_region,
            "instance_id": instance_id,
            "source_system_id": plan.source_system_id,
            "leader_id": plan.former_leader_id,
            "epoch": plan.next_epoch,
            "state": state,
            "root_device_type": instance.get("RootDeviceType"),
            "volume_ids": volume_ids,
            "drill_mode": self.require_drill_tags,
            "describe_request_id": describe_request_id,
            "volumes_request_id": volumes_request_id,
        }

    @staticmethod
    def _proof(snapshot: dict[str, Any]) -> str:
        return _sha256({
            "provider": AwsEc2StopFence.PROVIDER,
            "control": AwsEc2StopFence.CONTROL,
            "account_id": snapshot["account_id"],
            "region": snapshot["region"],
            "instance_id": snapshot["instance_id"],
            "source_system_id": snapshot["source_system_id"],
            "leader_id": snapshot["leader_id"],
            "epoch": snapshot["epoch"],
            "state": "stopped",
            "root_device_type": snapshot["root_device_type"],
            "volume_ids": snapshot["volume_ids"],
            "drill_mode": snapshot["drill_mode"],
        })

    def fence(
        self,
        plan: RecoveryPlan,
        control: str,
        *,
        idempotency_key: str,
    ) -> FencingEvidence:
        """Stop the exact former primary; retries detect the already-stopped state."""
        plan.validate()
        if control != self.CONTROL:
            raise ValueError("unsupported_aws_ec2_fencing_control")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key_required")
        snapshot = self._inspect(plan)
        instance_id = snapshot["instance_id"]
        operation_id = snapshot["describe_request_id"]

        if snapshot["state"] == "running":
            try:
                stopped_response = self.ec2.stop_instances(InstanceIds=[instance_id])
                operation_id = _request_id(stopped_response, "stop_instances")
            except Exception:
                # The stop call can time out after AWS accepted it. Reconcile by
                # querying the live instance state before deciding whether to fail.
                after_error = self._inspect(plan)
                if after_error["state"] not in {"stopping", "stopped"}:
                    raise
                snapshot = after_error
                operation_id = after_error["describe_request_id"]
        elif snapshot["state"] in {"stopping", "stopped"}:
            pass
        else:
            raise AwsEc2FencingError(
                "former_primary_not_in_a_stoppable_state:" + str(snapshot["state"])
            )

        if snapshot["state"] != "stopped":
            waiter = self.ec2.get_waiter("instance_stopped")
            waiter.wait(
                InstanceIds=[instance_id],
                WaiterConfig={
                    "Delay": self.waiter_delay_seconds,
                    "MaxAttempts": self.waiter_max_attempts,
                },
            )

        verified = self._inspect(plan)
        if verified["state"] != "stopped":
            raise AwsEc2FencingError("ec2_instance_did_not_reach_stopped_state")
        now = self._now()
        return FencingEvidence(
            request_id=plan.request_id,
            source_system_id=plan.source_system_id,
            former_leader_id=plan.former_leader_id,
            target_id=instance_id,
            next_epoch=plan.next_epoch,
            control=self.CONTROL,
            provider=self.PROVIDER,
            operation_id=operation_id,
            observed_state="stopped",
            observed_at=now,
            valid_until=now + self.evidence_ttl,
            proof_sha256=self._proof(verified),
        )

    def verify_fence(
        self,
        plan: RecoveryPlan,
        control: str,
        evidence: FencingEvidence,
    ) -> bool:
        """Re-query AWS; do not trust the cached StopInstances response."""
        try:
            plan.validate()
        except (AttributeError, TypeError, ValueError):
            return False
        if control != self.CONTROL or not isinstance(evidence, FencingEvidence):
            return False
        if (
            evidence.request_id != plan.request_id
            or evidence.source_system_id != plan.source_system_id
            or evidence.former_leader_id != plan.former_leader_id
            or evidence.target_id != plan.former_primary_target
            or evidence.next_epoch != plan.next_epoch
            or evidence.control != self.CONTROL
            or evidence.provider != self.PROVIDER
            or evidence.observed_state != "stopped"
        ):
            return False
        if (
            not isinstance(evidence.operation_id, str)
            or not evidence.operation_id.strip()
            or not isinstance(evidence.proof_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", evidence.proof_sha256)
            or not isinstance(evidence.valid_until, datetime)
            or evidence.valid_until.tzinfo is None
        ):
            return False
        now = self._now()
        if evidence.valid_until.astimezone(timezone.utc) <= now:
            return False
        current = self._inspect(plan)
        if current["state"] != "stopped":
            return False
        return self._proof(current) == evidence.proof_sha256
