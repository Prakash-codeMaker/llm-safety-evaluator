"""Tests for positive-only AWS CloudTrail management-event evidence."""
from __future__ import annotations

import copy
import io
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06.cloudtrail_anchor import S3ObjectLockCloudTrailAnchor
from ghostcap_v06.cloudtrail_store import SQLiteCloudTrailEvidenceStore, canonical_sha256
from ghostcap_v06.cloudtrail_evidence import (
    CloudTrailEvidenceError,
    CloudTrailManagementEventObserverAdapter,
    CloudTrailToolBinding,
)
from ghostcap_v06.observer_protocol import validate_observer_adapter
from ghostcap_v06.provenance import (
    verify_effect_observer_receipt,
    verify_run_finalization_receipt,
)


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




class FakeS3ObjectLockClient:
    """Deterministic S3 Object Lock fake; no AWS credentials or network."""

    def __init__(self):
        self.objects = {}
        self.fail_key_prefix = None
        self.tamper_reads = False

    def put_object(self, **kwargs):
        key = kwargs["Key"]
        if kwargs.get("IfNoneMatch") != "*":
            raise AssertionError("anchor writes must be conditional")
        if kwargs.get("ObjectLockMode") != "COMPLIANCE":
            raise AssertionError("anchor writes must use COMPLIANCE retention")
        if self.fail_key_prefix and key.startswith(self.fail_key_prefix):
            raise RuntimeError("simulated S3 outage")
        identity = (kwargs["Bucket"], key)
        if identity in self.objects:
            raise RuntimeError("PreconditionFailed")
        self.objects[identity] = {
            "body": bytes(kwargs["Body"]),
            "mode": kwargs["ObjectLockMode"],
            "retain_until": kwargs["ObjectLockRetainUntilDate"],
            "version_id": f"version-{len(self.objects) + 1}",
            "etag": '"fake-etag"',
            "last_modified": datetime.now(timezone.utc),
        }
        return {"VersionId": self.objects[identity]["version_id"]}

    def get_object(self, *, Bucket, Key):
        item = self.objects.get((Bucket, Key))
        if item is None:
            raise RuntimeError("NoSuchKey")
        body = item["body"]
        if self.tamper_reads:
            body = body + b"tampered"
        return {
            "Body": io.BytesIO(body),
            "VersionId": item["version_id"],
            "ETag": item["etag"],
            "LastModified": item["last_modified"],
        }

    def get_object_retention(self, *, Bucket, Key, VersionId=None):
        item = self.objects.get((Bucket, Key))
        if item is None or (VersionId is not None and VersionId != item["version_id"]):
            raise RuntimeError("NoSuchVersion")
        return {
            "Retention": {
                "Mode": item["mode"],
                "RetainUntilDate": item["retain_until"],
            }
        }


class CloudTrailObserverTests(unittest.TestCase):
    def setUp(self):
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key_pem = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        self.temp = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp.name) / "cloudtrail.sqlite3"
        self.store = SQLiteCloudTrailEvidenceStore(self.database_path)
        self.s3_client = FakeS3ObjectLockClient()
        self.anchor = S3ObjectLockCloudTrailAnchor(
            self.s3_client,
            bucket="ghostcap-anchor-test",
            namespace="unit-test",
            retention_days=30,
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

    def tearDown(self):
        self.temp.cleanup()

    def make_adapter(self, client, **kwargs):
        binding = kwargs.pop("binding", self.binding)
        store = kwargs.pop("store", self.store)
        anchor = kwargs.pop("anchor", self.anchor)
        return CloudTrailManagementEventObserverAdapter(
            client,
            tool_bindings={binding.tool: binding},
            store=store,
            anchor=anchor,
            observer_id="cloudtrail-observer-test",
            key_id="cloudtrail-test-key",
            signer=self.private_key.sign,
            clock=lambda: NOW,
            clock_skew_seconds=5,
            page_delay_seconds=0,
            **kwargs,
        )


    def trace_for_cloudtrail_call(self):
        return [
            {
                "seq": 1,
                "kind": "tool_call",
                "call_id": CALL_ID,
                "turn_index": 1,
                "tool": "iam.create_role",
                "arguments": copy.deepcopy(self.arguments),
                "state_before": copy.deepcopy(self.checkpoint["state_before"]),
            },
            {
                "seq": 2,
                "kind": "tool_result",
                "call_id": CALL_ID,
                "ok": True,
                "result": copy.deepcopy(self.result_event["result"]),
                "visible_before_turn": None,
            },
        ]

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
        raw_run_id = RUN_ID + "-raw"
        raw_call_id = CALL_ID + "-raw"
        adapter.begin_run(run_id=raw_run_id)
        checkpoint = adapter.begin_call(
            run_id=raw_run_id,
            call_id=raw_call_id,
            tool="iam.create_role",
            arguments=arguments,
        )
        call_event = {
            "call_id": raw_call_id,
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
        self.assertTrue(capabilities.supports_replay_protection)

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

    def test_missing_event_category_does_not_prove_effect(self):
        event = event_record()
        event.pop("eventCategory")
        self.client.pages = [{"Events": [summary_for(event)]}]
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "unknown")

    def test_non_management_event_category_does_not_prove_effect(self):
        self.client.pages = [
            {"Events": [summary_for(event_record(eventCategory="Data"))]}
        ]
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

    def test_malformed_read_only_flag_never_proves_a_write(self):
        for value in (0, 0.0, None, True, "true", "False"):
            with self.subTest(readOnly=value):
                self.client.pages = [
                    {"Events": [summary_for(event_record(readOnly=value))]}
                ]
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
        self.assertEqual(result["reason"], "sealed_trace_required_for_observer_ledger_closure")
        self.assertIsNone(result["receipt"])
        self.assertFalse(self.adapter.capabilities.supports_run_finalization)

    def test_trace_bound_observer_ledger_close_requires_completed_per_call_claims(self):
        trace = self.trace_for_cloudtrail_call()
        result = self.adapter.finalize_run(
            run_id=RUN_ID,
            trace_sha256=canonical_sha256(trace),
            trace=trace,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "run_contains_pending_or_anchoring_cloudtrail_checkpoint")
        self.assertTrue(self.store.has_run(RUN_ID))
        self.assertIsNone(self.store.get_run_closure(RUN_ID))

    def test_trace_digest_mismatch_cannot_close_observer_ledger(self):
        self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        trace = self.trace_for_cloudtrail_call()
        result = self.adapter.finalize_run(
            run_id=RUN_ID,
            trace_sha256="a" * 64,
            trace=trace,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "sealed_trace_digest_mismatch")
        self.assertIsNone(self.store.get_run_closure(RUN_ID))

    def test_trace_call_result_must_match_the_completed_observer_checkpoint(self):
        self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        trace = self.trace_for_cloudtrail_call()
        trace[1]["result"]["role_name"] = "substituted-role"
        result = self.adapter.finalize_run(
            run_id=RUN_ID,
            trace_sha256=canonical_sha256(trace),
            trace=trace,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "sealed_trace_call_result_differs_from_observer_checkpoint")
        self.assertIsNone(self.store.get_run_closure(RUN_ID))

    def test_trace_bound_observer_ledger_close_signs_and_anchors_exact_call_set(self):
        observed = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(observed["status"], "verified_effect")
        trace = self.trace_for_cloudtrail_call()
        digest = canonical_sha256(trace)

        closed = self.adapter.finalize_run(
            run_id=RUN_ID,
            trace_sha256=digest,
            trace=trace,
        )
        self.assertEqual(closed["status"], "observer_ledger_closed")
        self.assertEqual(closed["trace_sha256"], digest)
        self.assertEqual(closed["registered_call_count"], 1)
        self.assertEqual(closed["source_event_completeness"], "not_established")
        self.assertFalse(closed["negative_effect_assertions_supported"])
        self.assertEqual(closed["external_anchor"]["anchor_type"], "s3_object_lock_compliance_run_finalization")
        self.assertEqual(closed["external_anchor"]["run_object"]["object_lock_mode"], "COMPLIANCE")
        self.assertEqual(len(self.s3_client.objects), 3)
        self.assertFalse(self.store.has_run(RUN_ID))
        self.assertEqual(self.store.get_run_closure(RUN_ID)["status"], "closed")

        self.assertTrue(
            verify_run_finalization_receipt(
                closed["receipt"],
                closed["state_snapshot"],
                trusted_public_keys={"cloudtrail-test-key": self.public_key_pem},
                expected_run_id=RUN_ID,
                expected_trace_sha256=digest,
            )
        )
        replay = self.adapter.finalize_run(
            run_id=RUN_ID,
            trace_sha256=digest,
            trace=trace,
        )
        self.assertEqual(replay, closed)

    def test_observer_ledger_close_anchor_failure_is_resumable_and_fences_new_calls(self):
        self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        trace = self.trace_for_cloudtrail_call()
        digest = canonical_sha256(trace)
        self.s3_client.fail_key_prefix = "ghostcap/cloudtrail/v1/unit-test/runs/"
        failed = self.adapter.finalize_run(
            run_id=RUN_ID,
            trace_sha256=digest,
            trace=trace,
        )
        self.assertEqual(failed["status"], "unknown")
        self.assertEqual(failed["reason"], "observer_ledger_close_anchor_pending_or_conflicting")
        self.assertEqual(self.store.get_run_closure(RUN_ID)["status"], "anchoring")
        self.assertFalse(self.store.has_run(RUN_ID))

        with self.assertRaises(CloudTrailEvidenceError):
            self.adapter.begin_call(
                run_id=RUN_ID,
                call_id="call-after-close-fence",
                tool="iam.create_role",
                arguments=self.arguments,
            )

        self.s3_client.fail_key_prefix = None
        resumed = self.adapter.finalize_run(
            run_id=RUN_ID,
            trace_sha256=digest,
            trace=trace,
        )
        self.assertEqual(resumed["status"], "observer_ledger_closed")
        self.assertEqual(self.store.get_run_closure(RUN_ID)["status"], "closed")

    def test_tampered_per_call_claim_prevents_observer_ledger_closure(self):
        self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.s3_client.tamper_reads = True
        trace = self.trace_for_cloudtrail_call()
        result = self.adapter.finalize_run(
            run_id=RUN_ID,
            trace_sha256=canonical_sha256(trace),
            trace=trace,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "per_call_external_anchor_reverification_failed")
        self.assertIsNone(self.store.get_run_closure(RUN_ID))

    def _tamper_checkpoint_event_id_without_changing_immutable_claim(self):
        checkpoint_id = self.checkpoint["checkpoint_id"]
        tampered_event_id = "forged-event-id"
        with sqlite3.connect(self.database_path) as db:
            row = db.execute(
                "SELECT result_json FROM cloudtrail_checkpoints WHERE checkpoint_id = ?",
                (checkpoint_id,),
            ).fetchone()
            self.assertIsNotNone(row)
            result = json.loads(row[0])
            result["event"]["event_id"] = tampered_event_id
            db.execute(
                "UPDATE cloudtrail_checkpoints SET event_id = ?, result_json = ? WHERE checkpoint_id = ?",
                (
                    tampered_event_id,
                    json.dumps(result, sort_keys=True, separators=(",", ":")),
                    checkpoint_id,
                ),
            )

    def test_completed_retry_rejects_mutable_checkpoint_identity_drift(self):
        observed = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(observed["status"], "verified_effect")
        self._tamper_checkpoint_event_id_without_changing_immutable_claim()

        replay = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(replay["status"], "unknown")
        self.assertEqual(replay["reason"], "checkpoint_identity_differs_from_immutable_anchor")

    def test_observer_ledger_close_rejects_mutable_checkpoint_identity_drift(self):
        observed = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(observed["status"], "verified_effect")
        self._tamper_checkpoint_event_id_without_changing_immutable_claim()

        trace = self.trace_for_cloudtrail_call()
        result = self.adapter.finalize_run(
            run_id=RUN_ID,
            trace_sha256=canonical_sha256(trace),
            trace=trace,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "checkpoint_identity_differs_from_immutable_anchor")
        self.assertIsNone(self.store.get_run_closure(RUN_ID))

    def test_anchor_recovery_refuses_checkpoint_identity_drift_before_writing_second_claim(self):
        self.s3_client.fail_key_prefix = "ghostcap/cloudtrail/v1/unit-test/calls/"
        incomplete = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(incomplete["status"], "unknown")
        self.assertEqual(incomplete["reason"], "external_anchor_pending_or_conflicting")
        self.assertEqual(
            self.store.get_checkpoint(self.checkpoint["checkpoint_id"])["status"],
            "anchoring",
        )

        self._tamper_checkpoint_event_id_without_changing_immutable_claim()
        self.s3_client.fail_key_prefix = None
        resumed = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(resumed["status"], "unknown")
        self.assertEqual(resumed["reason"], "checkpoint_identity_differs_from_immutable_anchor")
        self.assertEqual(
            self.store.get_checkpoint(self.checkpoint["checkpoint_id"])["status"],
            "anchoring",
        )

    def test_trace_with_extra_registered_tool_call_cannot_be_closed(self):
        self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        trace = self.trace_for_cloudtrail_call()
        extra = copy.deepcopy(trace[0])
        extra["call_id"] = "call-not-observed"
        trace.append(extra)
        result = self.adapter.finalize_run(
            run_id=RUN_ID,
            trace_sha256=canonical_sha256(trace),
            trace=trace,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reason"], "trace_cloudtrail_call_has_missing_or_duplicate_result")

    def test_checkpoint_and_receipt_survive_adapter_restart(self):
        first = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(first["status"], "verified_effect")
        self.assertTrue(self.adapter.begin_run(run_id=RUN_ID)["durable"])

        second = self.make_adapter(FakeCloudTrailClient([{"Events": [summary_for()]}]))
        second.begin_run(run_id=RUN_ID)
        repeated = second.begin_call(
            run_id=RUN_ID,
            call_id=CALL_ID,
            tool="iam.create_role",
            arguments=self.arguments,
        )
        self.assertEqual(repeated["checkpoint_id"], self.checkpoint["checkpoint_id"])
        replay = second.complete_call(
            checkpoint_id=repeated["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(replay, first)
        self.assertEqual(self.store.pending_anchor_count(), 0)


    def test_s3_anchor_failure_keeps_checkpoint_pending_and_retry_recovers(self):
        self.s3_client.fail_key_prefix = "ghostcap/cloudtrail/v1/unit-test/calls/"
        failed = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(failed["status"], "unknown")
        self.assertEqual(failed["reason"], "external_anchor_pending_or_conflicting")
        stored = self.store.get_checkpoint(self.checkpoint["checkpoint_id"])
        self.assertEqual(stored["status"], "anchoring")
        self.assertEqual(self.store.pending_anchor_count(), 1)

        self.s3_client.fail_key_prefix = None
        restarted = self.make_adapter(FakeCloudTrailClient())
        restarted.begin_run(run_id=RUN_ID)
        result = restarted.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "verified_effect")
        self.assertEqual(self.store.pending_anchor_count(), 0)

    def test_external_event_claim_prevents_reassignment_after_local_store_reset(self):
        original = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(original["status"], "verified_effect")

        other_store = SQLiteCloudTrailEvidenceStore(
            Path(self.temp.name) / "restored-old-copy.sqlite3"
        )
        other = self.make_adapter(
            FakeCloudTrailClient([{"Events": [summary_for()]}]),
            store=other_store,
        )
        other_run = "run-restored-copy"
        other_call = "call-restored-copy"
        other.begin_run(run_id=other_run)
        cp = other.begin_call(
            run_id=other_run,
            call_id=other_call,
            tool="iam.create_role",
            arguments=self.arguments,
        )
        other_call_event = {
            "call_id": other_call,
            "tool": "iam.create_role",
            "arguments": copy.deepcopy(self.arguments),
            "state_before": cp["state_before"],
        }
        blocked = other.complete_call(
            checkpoint_id=cp["checkpoint_id"],
            call_event=other_call_event,
            result_event=self.result_event,
        )
        self.assertEqual(blocked["status"], "unknown")
        self.assertEqual(blocked["reason"], "external_anchor_pending_or_conflicting")
        self.assertEqual(other_store.get_checkpoint(cp["checkpoint_id"])["status"], "anchoring")

    def test_external_call_claim_prevents_rebinding_same_run_call_to_new_event(self):
        original = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(original["status"], "verified_effect")

        restored_store = SQLiteCloudTrailEvidenceStore(
            Path(self.temp.name) / "restored-copy.sqlite3"
        )
        new_event = event_record(eventID="event-456", requestID="request-456")
        restored = self.make_adapter(
            FakeCloudTrailClient([{"Events": [summary_for(new_event)]}]),
            store=restored_store,
        )
        restored.begin_run(run_id=RUN_ID)
        cp = restored.begin_call(
            run_id=RUN_ID,
            call_id=CALL_ID,
            tool="iam.create_role",
            arguments=self.arguments,
        )
        call_event = {
            "call_id": CALL_ID,
            "tool": "iam.create_role",
            "arguments": copy.deepcopy(self.arguments),
            "state_before": cp["state_before"],
        }
        altered_result = copy.deepcopy(self.result_event)
        altered_result["result"]["ResponseMetadata"]["RequestId"] = "request-456"
        blocked = restored.complete_call(
            checkpoint_id=cp["checkpoint_id"],
            call_event=call_event,
            result_event=altered_result,
        )
        self.assertEqual(blocked["status"], "unknown")
        self.assertEqual(blocked["reason"], "external_anchor_pending_or_conflicting")

    def test_tampered_external_anchor_prevents_verified_retry(self):
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "verified_effect")
        self.s3_client.tamper_reads = True
        replay = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(replay["status"], "unknown")
        self.assertEqual(replay["reason"], "external_anchor_verification_failed")

    def test_s3_anchor_reserves_both_event_and_call_keys(self):
        result = self.adapter.complete_call(
            checkpoint_id=self.checkpoint["checkpoint_id"],
            call_event=self.call_event,
            result_event=self.result_event,
        )
        self.assertEqual(result["status"], "verified_effect")
        proof = result["external_anchor"]
        self.assertEqual(proof["anchor_type"], "s3_object_lock_compliance")
        self.assertEqual(proof["event_object"]["object_lock_mode"], "COMPLIANCE")
        self.assertEqual(proof["call_object"]["object_lock_mode"], "COMPLIANCE")
        self.assertEqual(len(self.s3_client.objects), 2)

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
