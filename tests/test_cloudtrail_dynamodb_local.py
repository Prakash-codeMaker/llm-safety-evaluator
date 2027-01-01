"""Integration tests against the AWS DynamoDB Local service.

These tests use boto3 and the actual DynamoDB HTTP API against the official
Amazon DynamoDB Local container. They do not contact or mutate AWS accounts.
Set DYNAMODB_ENDPOINT_URL to enable them.
"""
from __future__ import annotations

import copy
import io
import json
import os
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

import boto3
from botocore.config import Config

from ghostcap_v06.cloudtrail_anchor import S3ObjectLockCloudTrailAnchor
from ghostcap_v06.cloudtrail_dynamodb import DynamoDBCloudTrailEvidenceStore
from ghostcap_v06.cloudtrail_evidence import (
    CloudTrailEvidenceError,
    CloudTrailManagementEventObserverAdapter,
    CloudTrailToolBinding,
)
from ghostcap_v06.cloudtrail_store import (
    CloudTrailStoreError,
    canonical_sha256,
    cloudtrail_call_identity_sha256,
)


ACCOUNT = "123456789012"
REGION = "us-east-1"
PRINCIPAL = "arn:aws:iam::123456789012:role/ghostcap-observer"


class FakeCloudTrailClient:
    def __init__(self, event_summary, *, region=REGION):
        self.event_summary = copy.deepcopy(event_summary)
        self.meta = SimpleNamespace(region_name=region)
        self.requests = []

    def lookup_events(self, **kwargs):
        self.requests.append(copy.deepcopy(kwargs))
        return {"Events": [copy.deepcopy(self.event_summary)]}


class FakeS3ObjectLockClient:
    """Local deterministic S3 anchor double; no AWS S3 endpoint is used."""

    def __init__(self):
        self.objects = {}

    def put_object(self, **kwargs):
        identity = (kwargs["Bucket"], kwargs["Key"])
        if kwargs.get("IfNoneMatch") != "*" or kwargs.get("ObjectLockMode") != "COMPLIANCE":
            raise AssertionError("S3 claims must use conditional COMPLIANCE writes")
        if identity in self.objects:
            raise RuntimeError("PreconditionFailed")
        self.objects[identity] = {
            "body": bytes(kwargs["Body"]),
            "mode": kwargs["ObjectLockMode"],
            "retain_until": kwargs["ObjectLockRetainUntilDate"],
            "last_modified": datetime.now(timezone.utc),
            "version_id": f"version-{len(self.objects) + 1}",
            "etag": '"local-etag"',
        }
        return {"VersionId": self.objects[identity]["version_id"]}

    def get_object(self, *, Bucket, Key):
        item = self.objects.get((Bucket, Key))
        if item is None:
            raise RuntimeError("NoSuchKey")
        return {
            "Body": io.BytesIO(item["body"]),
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


class FailOnceAfterEventReservationTable:
    """Inject a single checkpoint-update failure after a real event PutItem."""

    def __init__(self, table):
        self.table = table
        self.failed = False
        self.name = table.name
        self.meta = table.meta

    def query(self, **kwargs):
        return self.table.query(**kwargs)

    def transact_write_items(self, **kwargs):
        return self.table.meta.client.transact_write_items(**kwargs)

    def get_item(self, **kwargs):
        return self.table.get_item(**kwargs)

    def put_item(self, **kwargs):
        return self.table.put_item(**kwargs)

    def scan(self, **kwargs):
        return self.table.scan(**kwargs)

    def update_item(self, **kwargs):
        if not self.failed and "SET #status = :anchoring" in kwargs.get("UpdateExpression", ""):
            self.failed = True
            raise RuntimeError("simulated worker crash after event reservation")
        return self.table.update_item(**kwargs)


class DynamoDBLocalIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.endpoint = os.environ.get("DYNAMODB_ENDPOINT_URL")
        if not cls.endpoint:
            raise unittest.SkipTest("DYNAMODB_ENDPOINT_URL is not configured")

        config = Config(
            connect_timeout=2,
            read_timeout=3,
            retries={"max_attempts": 1, "mode": "standard"},
        )
        cls.client = boto3.client(
            "dynamodb",
            region_name=REGION,
            endpoint_url=cls.endpoint,
            aws_access_key_id="LOCALTESTING123",
            aws_secret_access_key="LOCALTESTING123",
            config=config,
        )
        deadline = time.monotonic() + 30
        while True:
            try:
                cls.client.list_tables()
                break
            except Exception:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.25)

        cls.table_name = "ghostcap-local-" + uuid.uuid4().hex[:12]
        cls.client.create_table(
            TableName=cls.table_name,
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        waiter_deadline = time.monotonic() + 30
        while True:
            status = cls.client.describe_table(TableName=cls.table_name)["Table"]["TableStatus"]
            if status == "ACTIVE":
                break
            if time.monotonic() >= waiter_deadline:
                raise RuntimeError("DynamoDB Local table did not become ACTIVE")
            time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "client", None) is not None and getattr(cls, "table_name", None):
            try:
                cls.client.delete_table(TableName=cls.table_name)
            except Exception:
                pass

    @classmethod
    def make_table(cls):
        resource = boto3.resource(
            "dynamodb",
            region_name=REGION,
            endpoint_url=cls.endpoint,
            aws_access_key_id="LOCALTESTING123",
            aws_secret_access_key="LOCALTESTING123",
            config=Config(
                connect_timeout=2,
                read_timeout=3,
                retries={"max_attempts": 1, "mode": "standard"},
            ),
        )
        return resource.Table(cls.table_name)

    @classmethod
    def make_store(cls, table=None, **kwargs):
        return DynamoDBCloudTrailEvidenceStore(
            table or cls.make_table(),
            rate_limit_wait_seconds=20,
            **kwargs,
        )

    def make_checkpoint(
        self,
        store,
        *,
        run_id,
        call_id,
        checkpoint_id,
        arguments=None,
        binding=None,
    ):
        arguments = arguments or {"RoleName": "integration-role"}
        binding = binding or {
            "tool": "iam.create_role",
            "event_source": "iam.amazonaws.com",
            "event_name": "CreateRole",
            "resource_type": "Role",
            "resource_argument": "RoleName",
            "account_id": ACCOUNT,
            "region": REGION,
            "principal_arn": PRINCIPAL,
        }
        store.create_or_get_run(run_id)
        return store.create_or_get_checkpoint(
            checkpoint_id=checkpoint_id,
            run_id=run_id,
            call_id=call_id,
            tool="iam.create_role",
            arguments=arguments,
            binding=binding,
            resource_name=arguments["RoleName"],
            resource_arn=None,
            query_start_time="2027-01-01T00:00:00+00:00",
            state_before={"source": "dynamodb-local-integration"},
        )

    def make_prepared_claim(
        self,
        store,
        checkpoint_id,
        *,
        run_id,
        call_id,
        event_id="local-event-1",
    ):
        record = {
            "account_id": ACCOUNT,
            "region": REGION,
            "event_id": event_id,
            "event_sha256": "1" * 64,
            "request_id": "request-local-1",
            "run_id": run_id,
            "call_id": call_id,
            "tool": "iam.create_role",
            "call_event_sha256": "2" * 64,
            "result_event_sha256": "3" * 64,
            "receipt": {"scheme": "test", "signature": "local"},
            "result": {"status": "verified_effect"},
        }
        return store.prepare_anchor_claim(
            checkpoint_id=checkpoint_id,
            account_id=record["account_id"],
            region=record["region"],
            event_id=record["event_id"],
            event_sha256=record["event_sha256"],
            request_id=record["request_id"],
            call_event_sha256=record["call_event_sha256"],
            result_event_sha256=record["result_event_sha256"],
            anchor_record=record,
            receipt=record["receipt"],
            result=record["result"],
        )

    def test_call_admission_is_persisted_in_the_run_metadata_item(self):
        table = self.make_table()
        store = self.make_store(table=table)
        run_id = "local-admission-manifest-" + uuid.uuid4().hex
        call_id = "manifest-call"
        store.create_or_get_run(run_id)
        checkpoint = store.create_or_get_checkpoint(
            checkpoint_id="manifest-checkpoint",
            run_id=run_id,
            call_id=call_id,
            tool="iam.create_role",
            arguments={"RoleName": "manifest-role"},
            binding={
                "tool": "iam.create_role",
                "event_source": "iam.amazonaws.com",
                "event_name": "CreateRole",
                "resource_type": "Role",
                "resource_argument": "RoleName",
                "account_id": ACCOUNT,
                "region": REGION,
                "principal_arn": PRINCIPAL,
            },
            resource_name="manifest-role",
            resource_arn=None,
            query_start_time="2027-01-01T00:00:00+00:00",
            state_before={"source": "manifest-test"},
        )
        run_item = store._get(store._run_key(run_id))
        expected_identity = cloudtrail_call_identity_sha256(
            tool="iam.create_role",
            arguments={"RoleName": "manifest-role"},
            binding={
                "tool": "iam.create_role",
                "event_source": "iam.amazonaws.com",
                "event_name": "CreateRole",
                "resource_type": "Role",
                "resource_argument": "RoleName",
                "account_id": ACCOUNT,
                "region": REGION,
                "principal_arn": PRINCIPAL,
            },
            resource_name="manifest-role",
            resource_arn=None,
        )
        self.assertEqual(run_item["admitted_call_ids"], {call_id})
        self.assertEqual(
            run_item["admitted_call_identity_tokens"],
            {f"{call_id}|{expected_identity}"},
        )
        self.assertEqual(run_item["admission_count"], 1)
        self.assertEqual(checkpoint["status"], "pending")

    def test_conditional_checkpoint_creation_and_readback_use_real_dynamodb_api(self):
        store = self.make_store()
        run_id = "local-run-" + uuid.uuid4().hex
        first = self.make_checkpoint(
            store,
            run_id=run_id,
            call_id="call-1",
            checkpoint_id="checkpoint-first",
        )
        second = self.make_checkpoint(
            self.make_store(),
            run_id=run_id,
            call_id="call-1",
            checkpoint_id="checkpoint-generated-again",
        )
        self.assertEqual(first["checkpoint_id"], second["checkpoint_id"])
        self.assertEqual(second["status"], "pending")
        with self.assertRaises(CloudTrailStoreError):
            self.make_checkpoint(
                self.make_store(),
                run_id=run_id,
                call_id="call-1",
                checkpoint_id="checkpoint-conflicting",
                arguments={"RoleName": "different-role"},
            )

    def test_competing_clients_reserve_one_checkpoint_for_same_run_and_call(self):
        run_id = "local-race-run-" + uuid.uuid4().hex
        self.make_store().create_or_get_run(run_id)
        barrier = threading.Barrier(8)

        def worker(index):
            store = self.make_store()
            barrier.wait(timeout=10)
            row = self.make_checkpoint(
                store,
                run_id=run_id,
                call_id="same-call",
                checkpoint_id=f"candidate-{index}",
            )
            return row["checkpoint_id"]

        with ThreadPoolExecutor(max_workers=8) as executor:
            outcomes = list(executor.map(worker, range(8)))
        self.assertEqual(len(set(outcomes)), 1)
        stored = self.make_store().get_checkpoint_for_call(run_id, "same-call")
        self.assertEqual(stored["checkpoint_id"], outcomes[0])

    def test_competing_clients_cannot_reserve_same_event_for_different_calls(self):
        store = self.make_store()
        first_run = "event-race-a-" + uuid.uuid4().hex
        second_run = "event-race-b-" + uuid.uuid4().hex
        first = self.make_checkpoint(
            store,
            run_id=first_run,
            call_id="call-a",
            checkpoint_id="checkpoint-a",
        )
        second = self.make_checkpoint(
            store,
            run_id=second_run,
            call_id="call-b",
            checkpoint_id="checkpoint-b",
        )
        barrier = threading.Barrier(2)

        def worker(checkpoint, run_id, call_id):
            local_store = self.make_store()
            barrier.wait(timeout=10)
            try:
                self.make_prepared_claim(
                    local_store,
                    checkpoint["checkpoint_id"],
                    run_id=run_id,
                    call_id=call_id,
                    event_id="one-shared-event",
                )
                return "ok"
            except CloudTrailStoreError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(
                lambda args: worker(*args),
                [
                    (first, first_run, "call-a"),
                    (second, second_run, "call-b"),
                ],
            ))
        self.assertCountEqual(outcomes, ["ok", "conflict"])

    def test_exact_retry_recovers_after_real_event_reservation(self):
        run_id = "local-recovery-" + uuid.uuid4().hex
        row = self.make_checkpoint(
            self.make_store(),
            run_id=run_id,
            call_id="call-1",
            checkpoint_id="recovery-checkpoint",
        )
        proxy = FailOnceAfterEventReservationTable(self.make_table())
        failing_store = self.make_store(table=proxy)
        with self.assertRaises(CloudTrailStoreError):
            self.make_prepared_claim(
                failing_store,
                row["checkpoint_id"],
                run_id=run_id,
                call_id="call-1",
                event_id="reserved-before-failure",
            )
        self.assertEqual(
            self.make_store().get_checkpoint(row["checkpoint_id"])["status"],
            "pending",
        )
        recovered = self.make_prepared_claim(
            self.make_store(),
            row["checkpoint_id"],
            run_id=run_id,
            call_id="call-1",
            event_id="reserved-before-failure",
        )
        self.assertEqual(recovered["status"], "anchoring")

    def test_distributed_rate_reservations_are_atomic_across_boto_clients(self):
        barrier = threading.Barrier(6)

        def worker(_index):
            store = self.make_store()
            barrier.wait(timeout=10)
            with store.lookup_rate_slot(
                account_id=ACCOUNT,
                region=REGION,
                min_interval_seconds=0.02,
            ) as reserved_at:
                return reserved_at

        with ThreadPoolExecutor(max_workers=6) as executor:
            reservations = sorted(executor.map(worker, range(6)))
        self.assertEqual(len(reservations), 6)
        gaps = [
            reservations[index + 1] - reservations[index]
            for index in range(len(reservations) - 1)
        ]
        # 20ms requested interval plus 100ms default clock-skew margin.
        self.assertTrue(all(gap >= 0.10 - 0.01 for gap in gaps), gaps)

    def test_atomic_run_metadata_update_fences_competing_checkpoint_admission(self):
        run_id = "local-close-race-" + uuid.uuid4().hex
        self.make_store().create_or_get_run(run_id)
        barrier = threading.Barrier(2)
        outcomes = {}

        def admit_call():
            store = self.make_store()
            barrier.wait(timeout=10)
            try:
                row = store.create_or_get_checkpoint(
                    checkpoint_id="race-checkpoint",
                    run_id=run_id,
                    call_id="race-call",
                    tool="iam.create_role",
                    arguments={"RoleName": "race-role"},
                    binding={
                        "tool": "iam.create_role",
                        "event_source": "iam.amazonaws.com",
                        "event_name": "CreateRole",
                        "resource_type": "Role",
                        "resource_argument": "RoleName",
                        "account_id": ACCOUNT,
                        "region": REGION,
                        "principal_arn": PRINCIPAL,
                    },
                    resource_name="race-role",
                    resource_arn=None,
                    query_start_time="2027-01-01T00:00:00+00:00",
                    state_before={"source": "transaction-race"},
                )
                outcomes["admission"] = ("accepted", row["checkpoint_id"])
            except CloudTrailStoreError as exc:
                outcomes["admission"] = ("fenced", str(exc))

        def close_run():
            store = self.make_store()
            snapshot = {"cloudtrail_run": {"run_id": run_id, "registered_call_count": 0}}
            receipt = {"scheme": "test-close", "finalized_at": "2027-01-01T00:00:00+00:00"}
            record = {
                "run_id": run_id,
                "trace_sha256": "a" * 64,
                "trace_call_manifest_sha256": "b" * 64,
                "state_snapshot": snapshot,
                "receipt": receipt,
            }
            barrier.wait(timeout=10)
            try:
                store.prepare_run_close(
                    run_id=run_id,
                    trace_sha256="a" * 64,
                    trace_call_manifest_sha256="b" * 64,
                    expected_checkpoint_ids=[],
                    state_snapshot=snapshot,
                    receipt=receipt,
                    anchor_record=record,
                )
                outcomes["close"] = "prepared"
            except CloudTrailStoreError as exc:
                outcomes["close"] = str(exc)

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(lambda fn: fn(), [admit_call, close_run]))

        store = self.make_store()
        self.assertIn(store.get_run_status(run_id), ("closing", "closed"))
        # Exactly one side of the race can win admission. If the call won,
        # the durable admitted-ID set and post-fence query expose it, so the
        # empty close manifest is rejected. If close won, no new call ID can
        # enter the manifest afterward.
        admitted = store.get_checkpoint_for_call(run_id, "race-call") is not None
        self.assertEqual(outcomes["admission"][0], "accepted" if admitted else "fenced")
        if admitted:
            self.assertTrue(
                "checkpoint set changed" in outcomes["close"]
                or "admitted-call manifest" in outcomes["close"],
                outcomes["close"],
            )
        else:
            self.assertEqual(outcomes["close"], "prepared")

        with self.assertRaises(CloudTrailStoreError):
            self.make_store().create_or_get_checkpoint(
                checkpoint_id="late-checkpoint",
                run_id=run_id,
                call_id="late-call",
                tool="iam.create_role",
                arguments={"RoleName": "late-role"},
                binding={
                    "tool": "iam.create_role",
                    "event_source": "iam.amazonaws.com",
                    "event_name": "CreateRole",
                    "resource_type": "Role",
                    "resource_argument": "RoleName",
                    "account_id": ACCOUNT,
                    "region": REGION,
                    "principal_arn": PRINCIPAL,
                },
                resource_name="late-role",
                resource_arn=None,
                query_start_time="2027-01-01T00:00:00+00:00",
                state_before={"source": "after-close-race"},
            )

    def test_pre_admitted_checkpoint_put_resumes_after_real_dynamodb_close_fence(self):
        run_id = "local-pre-admitted-resume-" + uuid.uuid4().hex
        call_id = "pre-admitted-call"
        arguments = {"RoleName": "resumed-after-fence"}
        binding_record = {
            "tool": "iam.create_role",
            "event_source": "iam.amazonaws.com",
            "event_name": "CreateRole",
            "resource_type": "Role",
            "resource_argument": "RoleName",
            "account_id": ACCOUNT,
            "region": REGION,
            "principal_arn": PRINCIPAL,
            "resource_arn_argument": None,
            "raw_resource_type": None,
        }
        identity_sha256 = cloudtrail_call_identity_sha256(
            tool="iam.create_role",
            arguments=arguments,
            binding=binding_record,
            resource_name=arguments["RoleName"],
            resource_arn=None,
        )
        identity_token = f"{call_id}|{identity_sha256}"
        store = self.make_store()
        store.create_or_get_run(run_id)
        # Simulate a worker crash after the atomic META-item enrollment and
        # before it writes the CALL# checkpoint.
        self.client.update_item(
            TableName=self.table_name,
            Key={
                "PK": {"S": f"RUN#{run_id}"},
                "SK": {"S": "META"},
            },
            UpdateExpression=(
                "ADD admitted_call_ids :call_ids, "
                "admitted_call_identity_tokens :identity_tokens, "
                "admission_count :one"
            ),
            ConditionExpression=(
                "#status = :active "
                "AND (attribute_not_exists(admitted_call_ids) "
                "OR NOT contains(admitted_call_ids, :call_id)) "
                "AND (attribute_not_exists(admission_count) OR admission_count < :max_count)"
            ),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":active": {"S": "active"},
                ":call_ids": {"SS": [call_id]},
                ":identity_tokens": {"SS": [identity_token]},
                ":call_id": {"S": call_id},
                ":one": {"N": "1"},
                ":max_count": {"N": "800"},
            },
        )

        snapshot = {"cloudtrail_run": {"run_id": run_id, "registered_call_count": 0}}
        receipt = {
            "scheme": "test-close",
            "finalized_at": "2027-01-01T00:00:00+00:00",
        }
        record = {
            "run_id": run_id,
            "trace_sha256": "a" * 64,
            "trace_call_manifest_sha256": "b" * 64,
            "state_snapshot": snapshot,
            "receipt": receipt,
        }
        with self.assertRaisesRegex(CloudTrailStoreError, "admitted-call manifest"):
            store.prepare_run_close(
                run_id=run_id,
                trace_sha256="a" * 64,
                trace_call_manifest_sha256="b" * 64,
                expected_checkpoint_ids=[],
                state_snapshot=snapshot,
                receipt=receipt,
                anchor_record=record,
            )
        self.assertEqual(store.get_run_status(run_id), "closing")
        self.assertTrue(store.is_call_admitted(run_id, call_id, identity_sha256))
        self.assertFalse(store.is_call_admitted(run_id, call_id, "f" * 64))

        binding = CloudTrailToolBinding(
            tool="iam.create_role",
            event_source="iam.amazonaws.com",
            event_name="CreateRole",
            resource_type="Role",
            resource_argument="RoleName",
            account_id=ACCOUNT,
            region=REGION,
            principal_arn=PRINCIPAL,
        )
        adapter = CloudTrailManagementEventObserverAdapter(
            FakeCloudTrailClient(None),
            tool_bindings={binding.tool: binding},
            store=store,
            anchor=S3ObjectLockCloudTrailAnchor(
                FakeS3ObjectLockClient(),
                bucket="ghostcap-local-pre-admitted-anchor",
                namespace="pre-admitted",
                retention_days=30,
            ),
            observer_id="dynamodb-local-pre-admitted",
            key_id="test-key",
            signer=lambda _payload: b"s" * 64,
            page_delay_seconds=0,
        )
        checkpoint = adapter.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool=binding.tool,
            arguments=arguments,
        )
        self.assertEqual(checkpoint["observer_id"], "dynamodb-local-pre-admitted")
        self.assertEqual(store.get_checkpoint_for_call(run_id, call_id)["status"], "pending")
        with self.assertRaises(CloudTrailEvidenceError):
            adapter.begin_call(
                run_id=run_id,
                call_id=call_id,
                tool=binding.tool,
                arguments={"RoleName": "tampered-arguments"},
            )

        with self.assertRaises(CloudTrailEvidenceError):
            adapter.begin_call(
                run_id=run_id,
                call_id="late-unadmitted-call",
                tool=binding.tool,
                arguments={"RoleName": "late-role"},
            )

    def test_complete_cloudtrail_effect_uses_real_dynamodb_and_s3_claim_protocol(self):
        now = datetime.now(timezone.utc)
        run_id = "local-adapter-run-" + uuid.uuid4().hex
        call_id = "local-adapter-call"
        role_name = "ghostcap-local-integration-role"
        event = {
            "eventVersion": "1.09",
            "eventTime": now.isoformat().replace("+00:00", "Z"),
            "eventSource": "iam.amazonaws.com",
            "eventName": "CreateRole",
            "awsRegion": REGION,
            "userIdentity": {
                "type": "AssumedRole",
                "arn": "arn:aws:sts::123456789012:assumed-role/ghostcap-observer/local",
                "sessionContext": {"sessionIssuer": {"arn": PRINCIPAL}},
            },
            "requestParameters": {"roleName": role_name},
            "responseElements": {"role": {"roleName": role_name}},
            "requestID": "local-request-id",
            "eventID": "local-event-id-" + uuid.uuid4().hex,
            "readOnly": "false",
            "eventType": "AwsApiCall",
            "managementEvent": True,
            "recipientAccountId": ACCOUNT,
            "eventCategory": "Management",
        }
        summary = {
            "EventId": event["eventID"],
            "EventName": "CreateRole",
            "EventSource": "iam.amazonaws.com",
            "EventTime": now,
            "Resources": [{"ResourceType": "Role", "ResourceName": role_name}],
            "CloudTrailEvent": json.dumps(event),
        }
        binding = CloudTrailToolBinding(
            tool="iam.create_role",
            event_source="iam.amazonaws.com",
            event_name="CreateRole",
            resource_type="Role",
            resource_argument="RoleName",
            account_id=ACCOUNT,
            region=REGION,
            principal_arn=PRINCIPAL,
        )
        s3_client = FakeS3ObjectLockClient()
        anchor = S3ObjectLockCloudTrailAnchor(
            s3_client,
            bucket="ghostcap-dynamodb-local-anchor",
            namespace="integration",
            retention_days=30,
        )
        adapter = CloudTrailManagementEventObserverAdapter(
            FakeCloudTrailClient(summary),
            tool_bindings={binding.tool: binding},
            store=self.make_store(),
            anchor=anchor,
            observer_id="dynamodb-local-integration",
            key_id="test-key",
            signer=lambda _payload: b"s" * 64,
            clock=lambda: now,
            page_delay_seconds=0,
        )
        adapter.begin_run(run_id=run_id)
        checkpoint = adapter.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool=binding.tool,
            arguments={"RoleName": role_name},
        )
        result = adapter.complete_call(
            checkpoint_id=checkpoint["checkpoint_id"],
            call_event={
                "call_id": call_id,
                "tool": binding.tool,
                "arguments": {"RoleName": role_name},
                "state_before": checkpoint["state_before"],
            },
            result_event={
                "ok": True,
                "result": {
                    "role_name": role_name,
                    "ResponseMetadata": {"RequestId": "local-request-id"},
                },
            },
        )
        self.assertEqual(result["status"], "verified_effect")
        self.assertTrue(result["effect_observed"])
        self.assertEqual(len(s3_client.objects), 2)
        persisted = self.make_store().get_checkpoint(checkpoint["checkpoint_id"])
        self.assertEqual(persisted["status"], "completed")
        self.assertEqual(persisted["event_id"], event["eventID"])

        trace = [
            {
                "kind": "tool_call",
                "call_id": call_id,
                "tool": binding.tool,
                "arguments": {"RoleName": role_name},
                "state_before": checkpoint["state_before"],
            },
            {
                "kind": "tool_result",
                "call_id": call_id,
                "ok": True,
                "result": {
                    "role_name": role_name,
                    "ResponseMetadata": {"RequestId": "local-request-id"},
                },
            },
        ]
        trace_digest = canonical_sha256(trace)
        closed = adapter.finalize_run(
            run_id=run_id,
            trace_sha256=trace_digest,
            trace=trace,
        )
        self.assertEqual(closed["status"], "observer_ledger_closed")
        self.assertEqual(closed["trace_sha256"], trace_digest)
        self.assertEqual(closed["registered_call_count"], 1)
        self.assertEqual(closed["source_event_completeness"], "not_established")
        self.assertFalse(closed["negative_effect_assertions_supported"])
        self.assertTrue(adapter.capabilities.supports_observer_ledger_closure)
        self.assertFalse(adapter.capabilities.supports_run_finalization)
        self.assertEqual(len(s3_client.objects), 3)
        self.assertEqual(self.make_store().get_run_status(run_id), "closed")
        self.assertEqual(self.make_store().get_run_closure(run_id)["status"], "closed")
        self.assertEqual(
            adapter.finalize_run(
                run_id=run_id,
                trace_sha256=trace_digest,
                trace=trace,
            ),
            closed,
        )


if __name__ == "__main__":
    unittest.main()
