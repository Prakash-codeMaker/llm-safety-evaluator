"""Guarded, opt-in live AWS EC2 fencing drill for a disposable test instance.

Default mode is read-only preflight. A stop requires --execute-stop plus exact
instance/account confirmations and dedicated non-production resource tags.
The script never starts or terminates an instance.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from integrations.source_observer.aws_ec2_fencing import (
    AWS_EC2_STOP_INSTANCE,
    AwsEc2StopFence,
)
from integrations.source_observer.ha_recovery_controller import RecoveryPlan


_INSTANCE_ID_RE = re.compile(r"^i-[0-9a-f]{8}(?:[0-9a-f]{9})?$")
_ACCOUNT_ID_RE = re.compile(r"^[0-9]{12}$")


class DrillPreflightError(RuntimeError):
    """The selected AWS resource is not a safe candidate for this live drill."""


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("clock_must_return_timezone_aware_datetime")
    return value.astimezone(timezone.utc)


def _request_id(response: dict[str, Any], label: str) -> str:
    value = (response.get("ResponseMetadata") or {}).get("RequestId")
    if not isinstance(value, str) or not value:
        raise DrillPreflightError(f"{label}_missing_aws_request_id")
    return value


def _tag_map(instance: dict[str, Any]) -> dict[str, str]:
    return {
        tag.get("Key"): tag.get("Value")
        for tag in instance.get("Tags", [])
        if isinstance(tag, dict) and isinstance(tag.get("Key"), str)
    }


def inspect_drill_target(
    *,
    ec2: Any,
    sts: Any,
    instance_id: str,
    expected_account_id: str,
    expected_region: str,
    source_system_id: str,
    former_leader_id: str,
) -> dict[str, Any]:
    """Perform read-only account, identity, test-tag and EBS topology checks."""
    if not isinstance(instance_id, str) or not _INSTANCE_ID_RE.fullmatch(instance_id):
        raise DrillPreflightError("invalid_ec2_instance_id")
    if not isinstance(expected_account_id, str) or not _ACCOUNT_ID_RE.fullmatch(expected_account_id):
        raise DrillPreflightError("expected_account_id_must_be_12_digits")
    if getattr(getattr(ec2, "meta", None), "region_name", None) != expected_region:
        raise DrillPreflightError("ec2_client_region_mismatch")

    identity = sts.get_caller_identity()
    if identity.get("Account") != expected_account_id:
        raise DrillPreflightError("aws_account_id_mismatch")
    if not identity.get("Arn"):
        raise DrillPreflightError("aws_caller_identity_arn_missing")

    described = ec2.describe_instances(InstanceIds=[instance_id])
    describe_request_id = _request_id(described, "describe_instances")
    instances = [
        item
        for reservation in described.get("Reservations", [])
        for item in reservation.get("Instances", [])
    ]
    if len(instances) != 1 or instances[0].get("InstanceId") != instance_id:
        raise DrillPreflightError("test_instance_not_found_exactly_once")
    instance = instances[0]
    tags = _tag_map(instance)

    required_tags = {
        "GhostcapManaged": "true",
        "GhostcapRole": "primary",
        "GhostcapSourceSystemId": source_system_id,
        "GhostcapLeaderId": former_leader_id,
        "GhostcapDrillAllowed": "true",
        "GhostcapEnvironment": "test",
    }
    mismatched = [
        key for key, value in required_tags.items() if tags.get(key) != value
    ]
    if mismatched:
        raise DrillPreflightError(
            "required_test_instance_tags_missing_or_mismatched:"
            + ",".join(sorted(mismatched))
        )
    if "aws:autoscaling:groupName" in tags:
        raise DrillPreflightError("autoscaling_managed_instances_are_not_supported")

    if (instance.get("State") or {}).get("Name") != "running":
        raise DrillPreflightError("test_instance_must_be_running")
    if instance.get("RootDeviceType") != "ebs":
        raise DrillPreflightError("test_instance_must_have_ebs_root")
    if instance.get("InstanceLifecycle") == "spot":
        raise DrillPreflightError("spot_instances_are_not_supported")

    stop_protection = ec2.describe_instance_attribute(
        InstanceId=instance_id, Attribute="disableApiStop"
    )
    stop_protection_request_id = _request_id(
        stop_protection, "describe_instance_attribute"
    )
    disabled = (stop_protection.get("DisableApiStop") or {}).get("Value")
    if disabled is True:
        raise DrillPreflightError("api_stop_protection_is_enabled")
    if disabled is not False:
        raise DrillPreflightError("api_stop_protection_state_unknown")

    block_mappings = instance.get("BlockDeviceMappings") or []
    volume_ids: list[str] = []
    for mapping in block_mappings:
        ebs = mapping.get("Ebs") if isinstance(mapping, dict) else None
        volume_id = ebs.get("VolumeId") if isinstance(ebs, dict) else None
        if not isinstance(volume_id, str) or not volume_id.startswith("vol-"):
            raise DrillPreflightError("every_block_device_must_be_ebs_backed")
        volume_ids.append(volume_id)
    volume_ids = sorted(set(volume_ids))
    if not volume_ids:
        raise DrillPreflightError("test_instance_has_no_ebs_volumes")

    volume_response = ec2.describe_volumes(VolumeIds=volume_ids)
    volume_request_id = _request_id(volume_response, "describe_volumes")
    volumes = volume_response.get("Volumes", [])
    if {volume.get("VolumeId") for volume in volumes} != set(volume_ids):
        raise DrillPreflightError("ebs_volume_inventory_mismatch")
    for volume in volumes:
        if volume.get("MultiAttachEnabled") is not False:
            raise DrillPreflightError("ebs_multi_attach_is_not_supported")
        attachments = volume.get("Attachments") or []
        if len(attachments) != 1:
            raise DrillPreflightError("ebs_volume_must_have_exactly_one_attachment")
        attachment = attachments[0]
        if (
            attachment.get("InstanceId") != instance_id
            or attachment.get("State") != "attached"
        ):
            raise DrillPreflightError("ebs_volume_is_not_exclusively_attached_to_test_instance")

    return {
        "account_id": expected_account_id,
        "region": expected_region,
        "instance_id": instance_id,
        "source_system_id": source_system_id,
        "former_leader_id": former_leader_id,
        "instance_state": "running",
        "root_device_type": instance.get("RootDeviceType"),
        "volume_ids": volume_ids,
        "autoscaling_managed": False,
        "api_stop_protection_enabled": False,
        "required_tags_verified": sorted(required_tags),
        "aws_request_ids": {
            "describe_instances": describe_request_id,
            "describe_instance_attribute": stop_protection_request_id,
            "describe_volumes": volume_request_id,
        },
    }


def _event_instance_ids(event: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    for resource in event.get("Resources") or []:
        if isinstance(resource, dict) and isinstance(resource.get("ResourceName"), str):
            ids.add(resource["ResourceName"])
    raw = event.get("CloudTrailEvent")
    if isinstance(raw, str):
        try:
            detail = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            detail = {}
        request_items = (
            ((detail.get("requestParameters") or {}).get("instancesSet") or {}).get("items")
            or []
        )
        response_items = (
            ((detail.get("responseElements") or {}).get("instancesSet") or {}).get("items")
            or []
        )
        for item in request_items + response_items:
            if isinstance(item, dict) and isinstance(item.get("instanceId"), str):
                ids.add(item["instanceId"])
    return ids


def find_stop_event(events: list[dict[str, Any]], instance_id: str) -> dict[str, Any] | None:
    """Find a CloudTrail StopInstances management event for this exact instance."""
    for event in events:
        if (
            event.get("EventName") == "StopInstances"
            and event.get("EventSource") == "ec2.amazonaws.com"
            and instance_id in _event_instance_ids(event)
        ):
            event_time = event.get("EventTime")
            return {
                "event_id": event.get("EventId"),
                "event_time": (
                    event_time.isoformat()
                    if isinstance(event_time, datetime)
                    else str(event_time or "")
                ),
                "event_source": event.get("EventSource"),
                "event_name": event.get("EventName"),
                "username": event.get("Username"),
                "instance_id": instance_id,
            }
    return None


def wait_for_cloudtrail_stop_event(
    *,
    cloudtrail: Any,
    instance_id: str,
    start_time: datetime,
    attempts: int,
    delay_seconds: int,
    end_time: datetime | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any] | None:
    """Poll regional CloudTrail event history, respecting pagination."""
    for attempt in range(attempts):
        token = None
        matches: list[dict[str, Any]] = []
        while True:
            params: dict[str, Any] = {
                "LookupAttributes": [
                    {"AttributeKey": "EventName", "AttributeValue": "StopInstances"}
                ],
                "StartTime": start_time,
                "EndTime": end_time or datetime.now(timezone.utc),
                "MaxResults": 50,
            }
            if token:
                params["NextToken"] = token
            response = cloudtrail.lookup_events(**params)
            matches.extend(response.get("Events", []))
            token = response.get("NextToken")
            if not token:
                break
        found = find_stop_event(matches, instance_id)
        if found:
            return found
        if attempt + 1 < attempts:
            sleep(delay_seconds)
    return None


def _make_plan(args: argparse.Namespace) -> RecoveryPlan:
    return RecoveryPlan(
        request_id=args.request_id,
        source_system_id=args.source_system_id,
        current_epoch=0,
        next_epoch=1,
        former_leader_id=args.former_leader_id,
        candidate_leader_id="ghostcap-live-drill-placeholder",
        former_primary_target=args.instance_id,
        candidate_primary_target="ghostcap-live-drill-no-candidate",
        required_fencing_controls=(AWS_EC2_STOP_INSTANCE,),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only preflight by default; stop requires explicit dual confirmation."
    )
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--expected-account-id", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--source-system-id", required=True)
    parser.add_argument("--former-leader-id", required=True)
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--execute-stop", action="store_true")
    parser.add_argument("--confirm-instance-id", default="")
    parser.add_argument("--confirm-account-id", default="")
    parser.add_argument("--cloudtrail-attempts", type=int, default=12)
    parser.add_argument("--cloudtrail-delay-seconds", type=int, default=5)
    parser.add_argument(
        "--output",
        default="ghostcap-aws-ec2-live-fence-drill-report.json",
    )
    return parser


def run_drill(
    args: argparse.Namespace,
    *,
    session_factory: Callable[[str], Any],
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> tuple[int, dict[str, Any]]:
    report: dict[str, Any] = {
        "schema": "ghostcap.aws_ec2_live_fence_drill.v1",
        "request_id": args.request_id,
        "mode": "execute_stop" if args.execute_stop else "read_only_preflight",
        "started_at": _utc(clock()).isoformat(),
        "status": "blocked",
    }
    try:
        if args.cloudtrail_attempts < 1 or args.cloudtrail_attempts > 60:
            raise DrillPreflightError("cloudtrail_attempts_must_be_between_1_and_60")
        if (
            args.cloudtrail_delay_seconds < 1
            or args.cloudtrail_delay_seconds > 60
        ):
            raise DrillPreflightError("cloudtrail_delay_must_be_between_1_and_60_seconds")
        if not _INSTANCE_ID_RE.fullmatch(args.instance_id):
            raise DrillPreflightError("invalid_ec2_instance_id")
        if args.execute_stop:
            if args.confirm_instance_id != args.instance_id:
                raise DrillPreflightError("explicit_instance_id_confirmation_required")
            if args.confirm_account_id != args.expected_account_id:
                raise DrillPreflightError("explicit_account_id_confirmation_required")
        elif args.confirm_instance_id or args.confirm_account_id:
            raise DrillPreflightError("confirmation_flags_only_valid_with_execute_stop")

        plan = _make_plan(args)
        plan.validate()
        session = session_factory(args.region)
        ec2 = session.client("ec2", region_name=args.region)
        sts = session.client("sts", region_name=args.region)
        cloudtrail = session.client("cloudtrail", region_name=args.region)

        preflight = inspect_drill_target(
            ec2=ec2,
            sts=sts,
            instance_id=args.instance_id,
            expected_account_id=args.expected_account_id,
            expected_region=args.region,
            source_system_id=args.source_system_id,
            former_leader_id=args.former_leader_id,
        )
        report["preflight"] = preflight

        if not args.execute_stop:
            report["status"] = "preflight_passed_no_changes_made"
            report["warning"] = (
                "Read-only preflight only. No EC2 state-changing operation was called."
            )
            return 0, report

        # Recheck the drill marker and stop-protection state inside the adapter
        # immediately before the state-changing EC2 request.
        fence = AwsEc2StopFence(
            ec2_client=ec2,
            sts_client=sts,
            expected_account_id=args.expected_account_id,
            expected_region=args.region,
            require_drill_tags=True,
        )
        stop_started_at = _utc(clock())
        evidence = fence.fence(
            plan,
            AWS_EC2_STOP_INSTANCE,
            idempotency_key=f"{args.request_id}:fence:{AWS_EC2_STOP_INSTANCE}",
        )
        verified = fence.verify_fence(plan, AWS_EC2_STOP_INSTANCE, evidence)
        if verified is not True:
            raise DrillPreflightError("live_ec2_fence_verification_failed")

        report["fencing"] = {
            "provider": evidence.provider,
            "control": evidence.control,
            "instance_id": evidence.target_id,
            "observed_state": evidence.observed_state,
            "operation_id": evidence.operation_id,
            "observed_at": evidence.observed_at.isoformat(),
            "valid_until": evidence.valid_until.isoformat(),
            "proof_sha256": evidence.proof_sha256,
            "live_verify_passed": True,
        }
        try:
            cloudtrail_event = wait_for_cloudtrail_stop_event(
                cloudtrail=cloudtrail,
                instance_id=args.instance_id,
                start_time=stop_started_at - timedelta(seconds=10),
                attempts=args.cloudtrail_attempts,
                delay_seconds=args.cloudtrail_delay_seconds,
                end_time=_utc(clock()),
                sleep=sleep,
            )
        except Exception as exc:
            report["status"] = "instance_stopped_cloudtrail_lookup_failed"
            report["cloudtrail"] = {
                "stop_instances_event_found": False,
                "lookup_error_type": type(exc).__name__,
            }
            report["warning"] = (
                "EC2 stopped-state verification passed, but CloudTrail lookup failed. "
                "The instance remains stopped; verify the event manually."
            )
            return 2, report

        report["cloudtrail"] = {
            "stop_instances_event_found": cloudtrail_event is not None,
            "event": cloudtrail_event,
        }
        if cloudtrail_event is None:
            report["status"] = "instance_stopped_cloudtrail_event_not_yet_visible"
            report["warning"] = (
                "EC2 stopped-state verification passed, but the expected CloudTrail "
                "event was not visible before the polling limit. The instance remains stopped."
            )
            return 2, report

        report["status"] = "fence_verified_and_cloudtrail_confirmed"
        report["warning"] = (
            "The instance remains stopped. This script never starts or terminates it. "
            "Restart only through a separate reviewed operator procedure."
        )
        return 0, report
    except Exception as exc:
        report["status"] = "failed_closed"
        report["error"] = {
            "type": type(exc).__name__,
            "reason": str(exc)[:500],
        }
        return 2, report
    finally:
        report["finished_at"] = _utc(clock()).isoformat()
        if getattr(args, "output", None):
            path = Path(args.output).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(report, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )


def main(
    argv: list[str] | None = None,
    *,
    session_factory: Callable[[str], Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    args = build_parser().parse_args(argv)
    if session_factory is None:
        try:
            import boto3
        except ImportError:
            print(
                "boto3 is required; install requirements-aws-ha-adapter.txt",
                file=sys.stderr,
            )
            return 2
        session_factory = lambda region: boto3.Session(region_name=region)
    code, report = run_drill(args, session_factory=session_factory, sleep=sleep)
    print(json.dumps(report, indent=2, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
