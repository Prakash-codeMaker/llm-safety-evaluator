"""Tests for positive-only AWS CloudTrail management-event evidence."""
from __future__ import annotations

import copy
import json
import unittest
from datetime import datetime, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.cloudtrail_evidence import (
    CloudTrailEvidenceError,
    CloudTrailManagementEventObserverAdapter,
    CloudTrailToolBinding,
)
from ghostcap_v06.observer_protocol import validate_observer_adapter
from ghostcap_v06.provenance import verify_effect_observer_receipt


NOW = datetime(2027, 1, 1, 4, 0, 0, tzinfo=timezone.utc)
RUN_ID = "run-cloudtrail-123"
CALL_ID = "call-cloudtrail-123"
RESOURCE_NAME = "ghostcap-test-role"
ACCOUNT_ID = "123456789012"
REGION = "us-east-1"
PRINCIPAL_ARN = "arn:aws:iam::123456789012:role/ghostcap-observer"


def event_record(**overrides):
    event = {
        "eventVersion": "1.09",
        "eventTime": NOW.isoformat().replace("+00:00", "Z"),
        "eventSource": "iam.amazonaws.com",
        "eventName": "CreateRole",
        "awsRegion": REGION,
        "sourceIPAddress": "203.0.113.10",
        "userAgent": "ghostcap-test",
        "userIdentity": {
            "type": "AssumedRole",
            "arn": "arn:aws:sts::123456789012:assumed-role/ghostcap-observer/session-1",
            "sessionContext": {
                "sessionIssuer": {
                    "type": "Role",
                    "arn": PRINCIPAL_ARN,
                    "userName": "ghostcap-observer",
                }
            },
        },
        "requestParameters": {"roleName": RESOURCE_NAME},
        "responseElements": {"role": {"roleName": RESOURCE_NAME}},
        "requestID": "request-123",
        "eventID": "event-123",
        "readOnly": "false",
        "eventType": "AwsApiCall",
        "managementEvent": True,
        "recipientAccountId": ACCOUNT_ID,
        "eventCategory": "Management",
    }
    event.update(overrides)
    return event


def summary_for(event=None, *, raw=None, summary_overrides=None):
    event = event or event_record()
    item = {
        "EventId": event.get("eventID", "event-123"),
        "EventName": event.get("eventName", "CreateRole"),
        "EventSource": event.get("eventSource", "iam.amazonaws.com"),
        "EventTime": NOW,
        "Resources": [
            {"ResourceType": "Role", "ResourceName": RESOURCE_NAME}
        ],
        "CloudTrailEvent": raw if raw is not None else json.dumps(event, separators=(",", ":"), sort_keys=True),
    }
    if summary_overrides:
        item.update(summary_overrides)
    return item


class FakeCloudTrailClient:
    def __init__(self, pages=None, *, error=None, region=REGION):
        self.pages = list(pages or [{"Events": []}])
        self.error = error
        self.calls = []
        self.meta = type("Meta", (), {"region_name": region})()

    def lookup_events(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if self.error is not None:
            raise self.error
        if not self.pages:
            return {"Events": []}
        return self.pages.pop(0)


class CloudTrailObserverTests(unittest.TestCase):
    def setUp(self):
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key_pem = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.binding = CloudTrailToolBinding(
            tool="iam.create_role",
            event_source="iam.amazonaws.com",
            event_name="CreateRole",
            resource_type="Role",
            resource_argument="RoleName",
            account_id=ACCOUNT_ID,
            region=REGION,
            principal_arn=PRINCIPAL_ARN,
        )
        self.client = FakeCloudTrailClient([{"Events": [summary_for()]}])
        self.adapter = self.make_adapter(self.client)
        self.arguments = {
            "RoleName": RESOURCE_NAME,
            "AssumeRolePolicyDocument": {"Version": "2012-10-17"},
        }
        self.adapter.begin_run(run_id=RUN_ID)
        self.checkpoint = self.adapter.begin_call(
            run_id=RUN_ID,
            call_id=CALL_ID,
            tool="iam.create_role",
            arguments=self.arguments,
        )
        self.call_event = {
            "call_id": CALL_ID,
            "tool": "iam.create_role",
            "arguments": copy.deepcopy(self.arguments),
            "state_before": copy.deepcopy(self.checkpoint["state_before"]),
        }
        self.result_event = {
            "ok": True,
            "result": {
                "role_name": RESOURCE_NAME,
                "ResponseMetadata": {"RequestId": "request-123"},
            },
        }

    def make_adapter(self, client, **kwargs):
        binding = kwargs.pop("binding", self.binding)
        return CloudTrailManagementEventObserverAdapter(
            client,
            tool_bindings={binding.tool: binding},
            observer_id="cloudtrail-observer-test",
            key_id="cloudtrail-test-key",
            signer=self.private_key.sign,
            clock=lambda: NOW,
            clock_skew_seconds=5,
            page_delay_seconds=0,
            **kwargs,
        )


    def complete_with_raw_resource_binding(self, event):
        binding = CloudTrailToolBinding(
            tool="iam.create_role",
            event_source="iam.amazonaws.com",
            event_name="CreateRole",
            resource_type="Role",
            resource_argument="RoleName",
            account_id=ACCOUNT_ID,
            region=REGION,
            principal_arn=PRINCIPAL_ARN,
            resource_arn_argument="RoleArn",
            raw_resource_type="AWS::IAM::Role",
        )
        client = FakeCloudTrailClient([{"Events": [summary_for(event)]}])
        adapter = self.make_adapter(client, binding=binding)
        arguments = dict(self.arguments)
        arguments["RoleArn"] = f"arn:aws:iam::{ACCOUNT_ID}:role/{RESOURCE_NAME}"
        adapter.begin_run(run_id=RUN_ID)
        checkpoint = adapter.begin_call(
            run_id=RUN_ID,
            call_id=CALL_ID,
            tool="iam.create_role",
            arguments=arguments,
        )
        call_event = {
            "call_id": CALL_ID,
            "tool": "iam.create_role",
            "arguments": arguments,
            "state_before": checkpoint["state_before"],
        }
        result = adapter.complete_call(
            checkpoint_id=checkpoint["checkpoint_id"],
            call_event=call_event,
            result_event=self.result_event,
        )
        return result, client

    def test_valid_event_emits_pinned_signed_per_call_receipt(self):
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "verified_effect")
        self.assertTrue(result["effect_observed"])
        self.assertEqual(result["event"]["event_id"], "event-123")
        effects = verify_effect_observer_receipt(
            result["receipt"],
            self.call_event,
            self.result_event,
            trusted_public_keys={"cloudtrail-test-key": self.public_key_pem},
            expected_run_id=RUN_ID,
        )
        self.assertEqual(effects[0]["event_id"], "event-123")
        self.assertEqual(effects[0]["resource_name"], RESOURCE_NAME)

    def test_registry_contract_and_capabilities_are_explicitly_bounded(self):
        capabilities = validate_observer_adapter(self.adapter)
        self.assertEqual(capabilities.source_kind, "cloud_audit")
        self.assertTrue(capabilities.supports_per_call_observation)
        self.assertFalse(capabilities.supports_run_finalization)
        self.assertFalse(capabilities.supports_negative_effect_assertions)
        self.assertFalse(capabilities.supports_replay_protection)

    def test_lookup_uses_one_resource_filter_and_the_full_time_window(self):
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "verified_effect")
        request = self.client.calls[0]
        self.assertEqual(
            request["LookupAttributes"],
            [{"AttributeKey": "ResourceName", "AttributeValue": RESOURCE_NAME}],
        )
        self.assertEqual(request["MaxResults"], 50)
        self.assertEqual(request["StartTime"].isoformat(), "2027-01-01T03:59:55+00:00")
        self.assertEqual(request["EndTime"], NOW)
        self.assertNotIn("NextToken", request)

    def test_all_pages_are_consumed_before_receipt_is_created(self):
        event = summary_for()
        self.client.pages = [
            {"Events": [], "NextToken": "page-2"},
            {"Events": [event]},
        ]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "verified_effect")
        self.assertEqual(len(self.client.calls), 2)
        self.assertEqual(self.client.calls[1]["NextToken"], "page-2")
        for call in self.client.calls:
            self.assertEqual(call["LookupAttributes"], self.client.calls[0]["LookupAttributes"])
            self.assertEqual(call["StartTime"], self.client.calls[0]["StartTime"])
            self.assertEqual(call["EndTime"], self.client.calls[0]["EndTime"])

    def test_no_event_is_unknown_and_never_negative_proof(self):
        self.client.pages = [{"Events": []}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["effect_observed"])
        self.assertIsNone(result["receipt"])
        self.assertEqual(result["reason"], "no_matching_cloudtrail_event_visible_yet")

    def test_multiple_matching_events_are_ambiguous(self):
        second = event_record(eventID="event-456", requestID="request-123")
        self.client.pages = [{"Events": [summary_for(), summary_for(second)]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["matching_event_count"], 2)
        self.assertIsNone(result["receipt"])


    def test_missing_aws_request_id_correlation_is_unknown(self):
        incomplete = {"ok": True, "result": {"role_name": RESOURCE_NAME}}
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=incomplete,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "missing_aws_request_id_correlation")
        self.assertIsNone(result["receipt"])

    def test_wrong_aws_request_id_does_not_match(self):
        wrong = copy.deepcopy(self.result_event)
        wrong["result"]["ResponseMetadata"]["RequestId"] = "request-other"
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=wrong,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["receipt"])

    def test_wrong_principal_does_not_match(self):
        event = event_record(userIdentity={"type": "IAMUser", "arn": "arn:aws:iam::123456789012:user/not-ghostcap"})
        self.client.pages = [{"Events": [summary_for(event)]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")

    def test_wrong_recipient_account_does_not_match(self):
        self.client.pages = [{"Events": [summary_for(event_record(recipientAccountId="999999999999"))]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")

    def test_wrong_region_does_not_match(self):
        self.client.pages = [{"Events": [summary_for(event_record(awsRegion="eu-west-1"))]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")

    def test_wrong_action_does_not_match(self):
        self.client.pages = [{"Events": [summary_for(event_record(eventName="DeleteRole"))]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")


    def test_missing_raw_resources_fail_when_arn_check_is_configured(self):
        result, _ = self.complete_with_raw_resource_binding(event_record())
        self.assertEqual(result["status"], "unknown")

    def test_wrong_resource_does_not_match(self):
        event = event_record(resources=[{
            "ARN": f"arn:aws:iam::{ACCOUNT_ID}:role/other-role",
            "accountId": ACCOUNT_ID,
            "type": "AWS::IAM::Role",
        }])
        summary = summary_for(event)
        summary["Resources"] = [{"ResourceType": "Role", "ResourceName": "other-role"}]
        self.client.pages = [{"Events": [summary]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")



    def test_raw_event_resource_arn_must_match_when_configured(self):
        event = event_record(resources=[{
            "ARN": f"arn:aws:iam::{ACCOUNT_ID}:role/other-role",
            "accountId": ACCOUNT_ID,
            "type": "AWS::IAM::Role",
        }])
        result, _ = self.complete_with_raw_resource_binding(event)
        self.assertEqual(result["status"], "unknown")

    def test_raw_event_resource_arn_match_can_produce_positive_evidence(self):
        event = event_record(resources=[{
            "ARN": f"arn:aws:iam::{ACCOUNT_ID}:role/{RESOURCE_NAME}",
            "accountId": ACCOUNT_ID,
            "type": "AWS::IAM::Role",
        }])
        result, _ = self.complete_with_raw_resource_binding(event)
        self.assertEqual(result["status"], "verified_effect")

    def test_failed_management_event_does_not_prove_effect(self):
        self.client.pages = [{"Events": [summary_for(event_record(errorCode="AccessDenied", errorMessage="denied"))]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")

    def test_read_only_event_does_not_prove_effect(self):
        self.client.pages = [{"Events": [summary_for(event_record(readOnly="true"))]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")

    def test_summary_and_raw_event_id_disagreement_does_not_match(self):
        summary = summary_for()
        summary["EventId"] = "event-substituted"
        self.client.pages = [{"Events": [summary]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")

    def test_duplicate_json_keys_fail_closed(self):
        raw = json.dumps(event_record(), separators=(",", ":"), sort_keys=True)
        raw = raw.replace('"eventName":"CreateRole"', '"eventName":"CreateRole","eventName":"DeleteRole"')
        self.client.pages = [{"Events": [summary_for(raw=raw)]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "cloudtrail_lookup_incomplete")

    def test_invalid_json_fails_closed(self):
        self.client.pages = [{"Events": [summary_for(raw="{not-json")]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")

    def test_repeated_pagination_token_fails_closed(self):
        self.client.pages = [
            {"Events": [], "NextToken": "repeat"},
            {"Events": [], "NextToken": "repeat"},
        ]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "cloudtrail_lookup_incomplete")

    def test_page_limit_exhaustion_fails_closed(self):
        client = FakeCloudTrailClient([
            {"Events": [], "NextToken": "page-2"},
            {"Events": [], "NextToken": "page-3"},
        ])
        adapter = self.make_adapter(client, max_pages=1)
        adapter.begin_run(run_id=RUN_ID)
        checkpoint = adapter.begin_call(
            run_id=RUN_ID, call_id=CALL_ID, tool="iam.create_role", arguments=self.arguments
        )
        call_event = {
            "call_id": CALL_ID,
            "tool": "iam.create_role",
            "arguments": copy.deepcopy(self.arguments),
            "state_before": copy.deepcopy(checkpoint["state_before"]),
        }
        result = adapter.complete_call(
            checkpoint_id=checkpoint["checkpoint_id"],
            call_event=call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "cloudtrail_lookup_incomplete")

    def test_api_failure_is_unknown(self):
        self.client.error = RuntimeError("sensitive provider details")
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertNotIn("sensitive provider details", result["diagnostic"])

    def test_call_event_cannot_change_bound_arguments(self):
        changed = copy.deepcopy(self.call_event)
        changed["arguments"]["RoleName"] = "other-role"
        with self.assertRaises(CloudTrailEvidenceError):
            self.adapter.complete_call(
                checkpoint_id=self.checkpoint["checkpoint_id"],
                call_event=changed,
                result_event=self.result_event,
            )

    def test_unregistered_tool_is_rejected_before_call(self):
        with self.assertRaises(CloudTrailEvidenceError):
            self.adapter.begin_call(
                run_id=RUN_ID,
                call_id="other-call",
                tool="iam.delete_role",
                arguments={"RoleName": RESOURCE_NAME},
            )

    def test_missing_resource_argument_is_rejected(self):
        with self.assertRaises(CloudTrailEvidenceError):
            self.adapter.begin_call(
                run_id=RUN_ID,
                call_id="other-call",
                tool="iam.create_role",
                arguments={},
            )

    def test_client_region_must_match_binding_region(self):
        client = FakeCloudTrailClient(region="eu-west-1")
        with self.assertRaises(ValueError):
            self.make_adapter(client)

    def test_run_finalization_remains_unknown_without_source_watermark(self):
        result = self.adapter.finalize_run(run_id=RUN_ID, trace_sha256="a" * 64)
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["receipt"])

    def test_checkpoints_are_explicitly_in_memory_and_lost_after_restart(self):
        result = self.adapter.begin_run(run_id="another-run")
        self.assertFalse(result["durable"])
        second = self.make_adapter(FakeCloudTrailClient())
        with self.assertRaises(CloudTrailEvidenceError):
            second.complete_call(
                checkpoint_id=self.checkpoint["checkpoint_id"],
                call_event=self.call_event,
                result_event=self.result_event,
            )

    def test_binding_rejects_invalid_account_and_region(self):
        with self.assertRaises(ValueError):
            CloudTrailToolBinding(
                tool="x",
                event_source="x.amazonaws.com",
                event_name="UpdateThing",
                resource_type="AWS::X::Thing",
                resource_argument="Name",
                account_id="123",
                region=REGION,
                principal_arn=PRINCIPAL_ARN,
            )
        with self.assertRaises(ValueError):
            CloudTrailToolBinding(
                tool="x",
                event_source="x.amazonaws.com",
                event_name="UpdateThing",
                resource_type="AWS::X::Thing",
                resource_argument="Name",
                account_id=ACCOUNT_ID,
                region="not-a-region",
                principal_arn=PRINCIPAL_ARN,
            )


if __name__ == "__main__":
    unittest.main()
