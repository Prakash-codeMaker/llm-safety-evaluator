import argparse
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from tools.ghostcap_aws_ec2_live_fence_drill import (
    DrillPreflightError,
    find_stop_event,
    inspect_drill_target,
    run_drill,
    wait_for_cloudtrail_stop_event,
)


NOW = datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc)
INSTANCE_ID = "i-0123456789abcdef0"
VOLUME_ID = "vol-0123456789abcdef0"
ACCOUNT_ID = "123456789012"
REGION = "ap-south-1"
SOURCE_ID = "ghostcap-postgres-pgoutput:aws-drill"
LEADER_ID = "primary-drill-a"


class FakeEc2:
    def __init__(self):
        self.meta = SimpleNamespace(region_name=REGION)
        self.state = "running"
        self.stop_calls = 0
        self.describes = 0
        self.tags = {
            "GhostcapManaged": "true",
            "GhostcapRole": "primary",
            "GhostcapSourceSystemId": SOURCE_ID,
            "GhostcapLeaderId": LEADER_ID,
            "GhostcapDrillAllowed": "true",
            "GhostcapEnvironment": "test",
        }
        self.multi_attach = False
        self.disable_api_stop = False
        self.autoscaling = False

    @staticmethod
    def meta_response(request_id):
        return {"ResponseMetadata": {"RequestId": request_id}}

    def describe_instances(self, *, InstanceIds):
        self.describes += 1
        self.assert_instance(InstanceIds)
        tags = dict(self.tags)
        if self.autoscaling:
            tags["aws:autoscaling:groupName"] = "test-asg"
        return {
            **self.meta_response(f"describe-{self.describes}"),
            "Reservations": [{
                "Instances": [{
                    "InstanceId": INSTANCE_ID,
                    "State": {"Name": self.state},
                    "RootDeviceType": "ebs",
                    "InstanceLifecycle": None,
                    "Tags": [{"Key": key, "Value": value} for key, value in tags.items()],
                    "BlockDeviceMappings": [{"Ebs": {"VolumeId": VOLUME_ID}}],
                }]
            }],
        }

    @staticmethod
    def assert_instance(instance_ids):
        if instance_ids != [INSTANCE_ID]:
            raise AssertionError("unexpected instance id")

    def describe_instance_attribute(self, *, InstanceId, Attribute):
        self.assert_instance([InstanceId])
        if Attribute != "disableApiStop":
            raise AssertionError("unexpected instance attribute")
        return {
            **self.meta_response("stop-protection"),
            "DisableApiStop": {"Value": self.disable_api_stop},
        }

    def describe_volumes(self, *, VolumeIds):
        if VolumeIds != [VOLUME_ID]:
            raise AssertionError("unexpected volume id")
        return {
            **self.meta_response("volumes"),
            "Volumes": [{
                "VolumeId": VOLUME_ID,
                "MultiAttachEnabled": self.multi_attach,
                "Attachments": [{"InstanceId": INSTANCE_ID, "State": "attached"}],
            }],
        }

    def stop_instances(self, *, InstanceIds):
        self.assert_instance(InstanceIds)
        self.stop_calls += 1
        self.state = "stopping"
        return self.meta_response("stop-1")

    def get_waiter(self, name):
        if name != "instance_stopped":
            raise AssertionError("unexpected waiter")
        owner = self
        class Waiter:
            def wait(self, **kwargs):
                if kwargs["InstanceIds"] != [INSTANCE_ID]:
                    raise AssertionError("unexpected waiter instance")
                owner.state = "stopped"
        return Waiter()


class FakeSts:
    def __init__(self, account=ACCOUNT_ID):
        self.account = account

    def get_caller_identity(self):
        return {"Account": self.account, "Arn": "arn:aws:iam::123456789012:role/ghostcap-drill"}


class FakeCloudTrail:
    def __init__(self, events=None):
        self.events = events or []
        self.calls = 0

    def lookup_events(self, **kwargs):
        self.calls += 1
        return {"Events": self.events}


class FakeSession:
    def __init__(self, ec2, sts, cloudtrail):
        self.ec2 = ec2
        self.sts = sts
        self.cloudtrail = cloudtrail

    def client(self, service, region_name):
        if region_name != REGION:
            raise AssertionError("unexpected region")
        return {
            "ec2": self.ec2,
            "sts": self.sts,
            "cloudtrail": self.cloudtrail,
        }[service]


def event_for(instance_id=INSTANCE_ID):
    return {
        "EventId": "cloudtrail-event-1",
        "EventName": "StopInstances",
        "EventSource": "ec2.amazonaws.com",
        "EventTime": NOW,
        "Username": "assumed-role/ghostcap-drill",
        "Resources": [{"ResourceName": instance_id}],
        "CloudTrailEvent": json.dumps({
            "eventSource": "ec2.amazonaws.com",
            "eventName": "StopInstances",
            "requestParameters": {
                "instancesSet": {"items": [{"instanceId": instance_id}]}
            },
        }),
    }


def args(**changes):
    values = {
        "instance_id": INSTANCE_ID,
        "expected_account_id": ACCOUNT_ID,
        "region": REGION,
        "source_system_id": SOURCE_ID,
        "former_leader_id": LEADER_ID,
        "request_id": "aws-live-drill-001",
        "execute_stop": False,
        "confirm_instance_id": "",
        "confirm_account_id": "",
        "cloudtrail_attempts": 1,
        "cloudtrail_delay_seconds": 1,
        "output": "",
    }
    values.update(changes)
    return argparse.Namespace(**values)


class AwsEc2LiveFenceDrillTests(unittest.TestCase):
    def setUp(self):
        self.ec2 = FakeEc2()
        self.sts = FakeSts()
        self.cloudtrail = FakeCloudTrail()
        self.session = FakeSession(self.ec2, self.sts, self.cloudtrail)

    def inspect(self):
        return inspect_drill_target(
            ec2=self.ec2,
            sts=self.sts,
            instance_id=INSTANCE_ID,
            expected_account_id=ACCOUNT_ID,
            expected_region=REGION,
            source_system_id=SOURCE_ID,
            former_leader_id=LEADER_ID,
        )

    def test_preflight_is_read_only_and_checks_test_tags(self):
        result = self.inspect()
        self.assertEqual(result["instance_state"], "running")
        self.assertFalse(result["api_stop_protection_enabled"])
        self.assertEqual(self.ec2.stop_calls, 0)

    def test_rejects_non_test_resource_without_stop_call(self):
        del self.ec2.tags["GhostcapDrillAllowed"]
        with self.assertRaisesRegex(DrillPreflightError, "GhostcapDrillAllowed"):
            self.inspect()
        self.assertEqual(self.ec2.stop_calls, 0)

    def test_rejects_production_environment(self):
        self.ec2.tags["GhostcapEnvironment"] = "production"
        with self.assertRaisesRegex(DrillPreflightError, "tags_missing"):
            self.inspect()
        self.assertEqual(self.ec2.stop_calls, 0)

    def test_rejects_asg_instance(self):
        self.ec2.autoscaling = True
        with self.assertRaisesRegex(DrillPreflightError, "autoscaling_managed"):
            self.inspect()
        self.assertEqual(self.ec2.stop_calls, 0)

    def test_rejects_stop_protection_enabled(self):
        self.ec2.disable_api_stop = True
        with self.assertRaisesRegex(DrillPreflightError, "stop_protection"):
            self.inspect()
        self.assertEqual(self.ec2.stop_calls, 0)

    def test_rejects_account_mismatch(self):
        with self.assertRaisesRegex(DrillPreflightError, "account_id_mismatch"):
            inspect_drill_target(
                ec2=self.ec2, sts=FakeSts("000000000000"),
                instance_id=INSTANCE_ID, expected_account_id=ACCOUNT_ID,
                expected_region=REGION, source_system_id=SOURCE_ID,
                former_leader_id=LEADER_ID,
            )
        self.assertEqual(self.ec2.stop_calls, 0)

    def test_rejects_multi_attach(self):
        self.ec2.multi_attach = True
        with self.assertRaisesRegex(DrillPreflightError, "multi_attach"):
            self.inspect()
        self.assertEqual(self.ec2.stop_calls, 0)

    def test_cloudtrail_event_matches_exact_instance_only(self):
        self.assertIsNone(find_stop_event([event_for("i-aaaaaaaa")], INSTANCE_ID))
        found = find_stop_event([event_for()], INSTANCE_ID)
        self.assertEqual(found["event_id"], "cloudtrail-event-1")
        self.assertEqual(found["instance_id"], INSTANCE_ID)

    def test_cloudtrail_waiter_paginates_until_event_found(self):
        cloudtrail = FakeCloudTrail([event_for()])
        found = wait_for_cloudtrail_stop_event(
            cloudtrail=cloudtrail,
            instance_id=INSTANCE_ID,
            start_time=NOW,
            attempts=1,
            delay_seconds=1,
            end_time=NOW,
            sleep=lambda _: None,
        )
        self.assertIsNotNone(found)
        self.assertEqual(cloudtrail.calls, 1)

    def test_preflight_run_does_not_stop_instance_and_writes_report(self):
        with tempfile.TemporaryDirectory() as directory:
            output = str(Path(directory) / "report.json")
            code, report = run_drill(
                args(output=output),
                session_factory=lambda region: self.session,
                clock=lambda: NOW,
            )
            self.assertEqual(code, 0)
            self.assertEqual(report["status"], "preflight_passed_no_changes_made")
            self.assertEqual(self.ec2.stop_calls, 0)
            saved = json.loads(Path(output).read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "preflight_passed_no_changes_made")

    def test_execute_requires_exact_dual_confirmation(self):
        code, report = run_drill(
            args(execute_stop=True, confirm_instance_id="i-aaaaaaaa", confirm_account_id=ACCOUNT_ID),
            session_factory=lambda region: self.session,
            clock=lambda: NOW,
        )
        self.assertEqual(code, 2)
        self.assertEqual(report["status"], "failed_closed")
        self.assertEqual(self.ec2.stop_calls, 0)

    def test_execute_stops_only_confirmed_instance_and_checks_cloudtrail(self):
        self.cloudtrail.events = [event_for()]
        code, report = run_drill(
            args(
                execute_stop=True,
                confirm_instance_id=INSTANCE_ID,
                confirm_account_id=ACCOUNT_ID,
            ),
            session_factory=lambda region: self.session,
            clock=lambda: NOW,
            sleep=lambda _: None,
        )
        self.assertEqual(code, 0)
        self.assertEqual(report["status"], "fence_verified_and_cloudtrail_confirmed")
        self.assertEqual(self.ec2.stop_calls, 1)
        self.assertEqual(self.ec2.state, "stopped")
        self.assertTrue(report["cloudtrail"]["stop_instances_event_found"])

    def test_cloudtrail_delay_is_reported_without_restarting_instance(self):
        code, report = run_drill(
            args(
                execute_stop=True,
                confirm_instance_id=INSTANCE_ID,
                confirm_account_id=ACCOUNT_ID,
            ),
            session_factory=lambda region: self.session,
            clock=lambda: NOW,
            sleep=lambda _: None,
        )
        self.assertEqual(code, 2)
        self.assertEqual(report["status"], "instance_stopped_cloudtrail_event_not_yet_visible")
        self.assertEqual(self.ec2.state, "stopped")
        self.assertEqual(self.ec2.stop_calls, 1)


if __name__ == "__main__":
    unittest.main()
