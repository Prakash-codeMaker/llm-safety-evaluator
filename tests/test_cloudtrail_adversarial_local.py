"""Combined adversarial recovery tests against DynamoDB Local and RustFS.

These tests exercise the real boto3 HTTP APIs for the shared checkpoint store and
S3 Object Lock anchor in one end-to-end flow. Faults are injected at client
boundaries to reproduce process/network interruptions without touching AWS.
"""
from __future__ import annotations

import copy
import json
import os
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from threading import Barrier, Lock

import boto3
from botocore.config import Config

from ghostcap_v06.cloudtrail_anchor import S3ObjectLockCloudTrailAnchor
from ghostcap_v06.cloudtrail_dynamodb import DynamoDBCloudTrailEvidenceStore
from ghostcap_v06.cloudtrail_evidence import (
    CloudTrailEvidenceError,
    CloudTrailManagementEventObserverAdapter,
    CloudTrailToolBinding,
)
from ghostcap_v06.cloudtrail_store import CloudTrailStoreError


ACCOUNT = "123456789012"
REGION = "us-east-1"
PRINCIPAL = "arn:aws:iam::123456789012:role/ghostcap-observer"
DYNAMODB_ACCESS_KEY = "LOCALTESTING123"
DYNAMODB_SECRET_KEY = "LOCALTESTING123"
S3_ACCESS_KEY = "GHOSTCAPTESTKEY01"
S3_SECRET_KEY = "GHOSTCAPTESTSECRETKEY0123456789ABCDEFGHIJ"


class FakeCloudTrailClient:
    def __init__(self, event_summary):
        self.event_summary = copy.deepcopy(event_summary)
        self.meta = SimpleNamespace(region_name=REGION)
        self.requests = []

    def lookup_events(self, **kwargs):
        self.requests.append(copy.deepcopy(kwargs))
        return {"Events": [copy.deepcopy(self.event_summary)]}


class FailOnceForCallObject:
    """Lose the call-key PutObject after the event-key object has committed."""

    def __init__(self, client):
        self.client = client
        self.failed = False
        self.failed_key = None

    def put_object(self, **kwargs):
        if "/calls/" in kwargs.get("Key", "") and not self.failed:
            self.failed = True
            self.failed_key = kwargs["Key"]
            raise RuntimeError("simulated lost connection before call-key PutObject")
        return self.client.put_object(**kwargs)

    def __getattr__(self, name):
        return getattr(self.client, name)


class FailOnceCheckpointCompletion:
    """Fail the durable completed-state write after both S3 objects exist."""

    def __init__(self, table):
        self.table = table
        self.failed = False

    def update_item(self, **kwargs):
        expression = kwargs.get("UpdateExpression", "")
        values = kwargs.get("ExpressionAttributeValues", {})
        if not self.failed and ":completed" in values and "completed_at" in expression:
            self.failed = True
            raise RuntimeError("simulated DynamoDB outage during checkpoint completion")
        return self.table.update_item(**kwargs)

    def __getattr__(self, name):
        return getattr(self.table, name)


class UnavailableCheckpointReads:
    def __init__(self, table):
        self.table = table

    def get_item(self, **kwargs):
        raise RuntimeError("simulated DynamoDB read outage")

    def __getattr__(self, name):
        return getattr(self.table, name)


class FailOnceRetentionRead:
    def __init__(self, client):
        self.client = client
        self.failed = False

    def get_object_retention(self, **kwargs):
        if not self.failed:
            self.failed = True
            raise RuntimeError("simulated GetObjectRetention timeout")
        return self.client.get_object_retention(**kwargs)

    def __getattr__(self, name):
        return getattr(self.client, name)


class CapturePreparedClaims:
    """Capture prepared claims and synchronize each worker's initial checkpoint read."""

    def __init__(self, store, captured, lock, initial_read_barrier=None):
        self.store = store
        self.captured = captured
        self.lock = lock
        self.initial_read_barrier = initial_read_barrier
        self._initial_read_pending = True

    def get_checkpoint(self, checkpoint_id):
        checkpoint = self.store.get_checkpoint(checkpoint_id)
        with self.lock:
            wait = self._initial_read_pending
            self._initial_read_pending = False
        if wait and self.initial_read_barrier is not None:
            self.initial_read_barrier.wait(timeout=20)
        return checkpoint

    def prepare_anchor_claim(self, **kwargs):
        with self.lock:
            self.captured.append(copy.deepcopy(kwargs))
        return self.store.prepare_anchor_claim(**kwargs)

    def __getattr__(self, name):
        return getattr(self.store, name)


class CloudTrailAdversarialRecoveryIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ddb_endpoint = os.environ.get("DYNAMODB_ENDPOINT_URL")
        cls.s3_endpoint = os.environ.get("S3_ENDPOINT_URL")
        if not cls.ddb_endpoint or not cls.s3_endpoint:
            raise unittest.SkipTest(
                "DYNAMODB_ENDPOINT_URL and S3_ENDPOINT_URL are required"
            )

        cls.ddb_config = Config(
            connect_timeout=2,
            read_timeout=3,
            retries={"max_attempts": 1, "mode": "standard"},
        )
        cls.ddb_client = boto3.client(
            "dynamodb",
            region_name=REGION,
            endpoint_url=cls.ddb_endpoint,
            aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", DYNAMODB_ACCESS_KEY),
            aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", DYNAMODB_SECRET_KEY),
            config=cls.ddb_config,
        )
        deadline = time.monotonic() + 30
        while True:
            try:
                cls.ddb_client.list_tables()
                break
            except Exception:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.25)

        cls.table_name = "ghostcap-adversarial-" + uuid.uuid4().hex[:12]
        cls.ddb_client.create_table(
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
        table_deadline = time.monotonic() + 30
        while True:
            status = cls.ddb_client.describe_table(
                TableName=cls.table_name
            )["Table"]["TableStatus"]
            if status == "ACTIVE":
                break
            if time.monotonic() >= table_deadline:
                raise RuntimeError("DynamoDB Local table did not become ACTIVE")
            time.sleep(0.1)

        cls.s3_config = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=2,
            read_timeout=5,
            retries={"max_attempts": 1, "mode": "standard"},
        )
        cls.bucket = "ghostcap-adversarial-" + uuid.uuid4().hex[:18]
        cls.make_s3_client().create_bucket(
            Bucket=cls.bucket,
            ObjectLockEnabledForBucket=True,
        )
        cls.base_s3 = cls.make_s3_client()
        versioning = cls.base_s3.get_bucket_versioning(Bucket=cls.bucket)
        if versioning.get("Status") != "Enabled":
            raise RuntimeError("adversarial S3 bucket did not enable versioning")
        lock_config = cls.base_s3.get_object_lock_configuration(Bucket=cls.bucket)
        if lock_config.get("ObjectLockConfiguration", {}).get("ObjectLockEnabled") != "Enabled":
            raise RuntimeError("adversarial S3 bucket has Object Lock disabled")

    @classmethod
    def make_s3_client(cls):
        return boto3.client(
            "s3",
            region_name=REGION,
            endpoint_url=cls.s3_endpoint,
            aws_access_key_id=os.environ.get("S3_ACCESS_KEY_ID", S3_ACCESS_KEY),
            aws_secret_access_key=os.environ.get("S3_SECRET_ACCESS_KEY", S3_SECRET_KEY),
            config=cls.s3_config,
        )

    @classmethod
    def make_table(cls):
        resource = boto3.resource(
            "dynamodb",
            region_name=REGION,
            endpoint_url=cls.ddb_endpoint,
            aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", DYNAMODB_ACCESS_KEY),
            aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", DYNAMODB_SECRET_KEY),
            config=cls.ddb_config,
        )
        return resource.Table(cls.table_name)

    @classmethod
    def tearDownClass(cls):
        # COMPLIANCE-retained objects are intentionally left inside the
        # ephemeral RustFS service. The service container is destroyed by CI.
        if getattr(cls, "ddb_client", None) is not None:
            try:
                cls.ddb_client.delete_table(TableName=cls.table_name)
            except Exception:
                pass

    def make_store(self, table=None, **kwargs):
        return DynamoDBCloudTrailEvidenceStore(
            table or self.make_table(),
            rate_limit_wait_seconds=kwargs.pop("rate_limit_wait_seconds", 5),
            **kwargs,
        )

    def make_anchor(self, namespace, client=None):
        return S3ObjectLockCloudTrailAnchor(
            client or self.make_s3_client(),
            bucket=self.bucket,
            namespace=namespace,
            retention_days=2,
        )

    def make_scenario(self, *, table=None, s3_client=None):
        now = datetime.now(timezone.utc)
        completion_time = now + timedelta(seconds=2)
        run_id = "adversarial-run-" + uuid.uuid4().hex
        call_id = "adversarial-call-" + uuid.uuid4().hex
        role_name = "ghostcap-adversarial-" + uuid.uuid4().hex[:10]
        event_id = "adversarial-event-" + uuid.uuid4().hex
        request_id = "adversarial-request-" + uuid.uuid4().hex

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
            "requestID": request_id,
            "eventID": event_id,
            "readOnly": "false",
            "eventType": "AwsApiCall",
            "managementEvent": True,
            "recipientAccountId": ACCOUNT,
            "eventCategory": "Management",
        }
        summary = {
            "EventId": event_id,
            "EventName": "CreateRole",
            "EventSource": "iam.amazonaws.com",
            "EventTime": now,
            "Resources": [{"ResourceType": "Role", "ResourceName": role_name}],
            "CloudTrailEvent": json.dumps(event),
        }
        cloudtrail = FakeCloudTrailClient(summary)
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
        namespace = "adv-" + uuid.uuid4().hex[:24]
        store = self.make_store(table=table)
        anchor = self.make_anchor(namespace, client=s3_client)
        adapter = CloudTrailManagementEventObserverAdapter(
            cloudtrail,
            tool_bindings={binding.tool: binding},
            store=store,
            anchor=anchor,
            observer_id="ghostcap-adversarial-integration",
            key_id="integration-test-key",
            signer=lambda _payload: b"s" * 64,
            clock=lambda: completion_time,
            page_delay_seconds=0,
        )
        adapter.begin_run(run_id=run_id)
        checkpoint = adapter.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool=binding.tool,
            arguments={"RoleName": role_name},
        )
        call_event = {
            "call_id": call_id,
            "tool": binding.tool,
            "arguments": {"RoleName": role_name},
            "state_before": checkpoint["state_before"],
        }
        result_event = {
            "ok": True,
            "result": {
                "role_name": role_name,
                "ResponseMetadata": {"RequestId": request_id},
            },
        }
        return {
            "clock": completion_time,
            "run_id": run_id,
            "call_id": call_id,
            "role_name": role_name,
            "namespace": namespace,
            "cloudtrail": cloudtrail,
            "binding": binding,
            "adapter": adapter,
            "checkpoint": checkpoint,
            "call_event": call_event,
            "result_event": result_event,
        }

    def make_adapter(self, scenario, *, table=None, s3_client=None, clock=None):
        return CloudTrailManagementEventObserverAdapter(
            scenario["cloudtrail"],
            tool_bindings={scenario["binding"].tool: scenario["binding"]},
            store=self.make_store(table=table),
            anchor=self.make_anchor(scenario["namespace"], client=s3_client),
            observer_id="ghostcap-adversarial-integration",
            key_id="integration-test-key",
            signer=lambda _payload: b"s" * 64,
            clock=clock or (lambda: scenario["clock"]),
            page_delay_seconds=0,
        )

    def list_claims(self, namespace):
        prefix = f"ghostcap/cloudtrail/v1/{namespace}/"
        return self.base_s3.list_objects_v2(
            Bucket=self.bucket,
            Prefix=prefix,
        ).get("Contents", [])

    def complete(self, scenario, adapter=None, result_event=None):
        return (adapter or scenario["adapter"]).complete_call(
            checkpoint_id=scenario["checkpoint"]["checkpoint_id"],
            call_event=scenario["call_event"],
            result_event=result_event or scenario["result_event"],
        )

    def test_partial_s3_write_recovers_after_adapter_restart_from_dynamodb_checkpoint(self):
        failing_s3 = FailOnceForCallObject(self.make_s3_client())
        scenario = self.make_scenario(s3_client=failing_s3)

        first = self.complete(scenario)
        self.assertEqual(first["status"], "unknown")
        self.assertEqual(first["checkpoint_status"], "anchoring")
        self.assertTrue(failing_s3.failed)
        self.assertEqual(len(self.list_claims(scenario["namespace"])), 1)

        persisted = self.make_store().get_checkpoint(
            scenario["checkpoint"]["checkpoint_id"]
        )
        self.assertEqual(persisted["status"], "anchoring")
        requests_before_retry = len(scenario["cloudtrail"].requests)

        restarted = self.make_adapter(scenario)
        recovered = self.complete(scenario, adapter=restarted)
        self.assertEqual(recovered["status"], "verified_effect")
        self.assertEqual(len(self.list_claims(scenario["namespace"])), 2)
        self.assertEqual(
            len(scenario["cloudtrail"].requests),
            requests_before_retry,
            "anchoring recovery must not repeat the CloudTrail lookup",
        )
        self.assertTrue(
            restarted.anchor.verify(
                persisted["anchor_record"],
                recovered["external_anchor"],
            )
        )
        completed = self.make_store().get_checkpoint(
            scenario["checkpoint"]["checkpoint_id"]
        )
        self.assertEqual(completed["status"], "completed")

    def test_dynamodb_completion_outage_after_both_s3_objects_recovers_on_exact_retry(self):
        failing_table = FailOnceCheckpointCompletion(self.make_table())
        scenario = self.make_scenario(table=failing_table)

        first = self.complete(scenario)
        self.assertEqual(first["status"], "unknown")
        self.assertEqual(first["checkpoint_status"], "anchoring")
        self.assertTrue(failing_table.failed)
        self.assertEqual(len(self.list_claims(scenario["namespace"])), 2)
        self.assertEqual(
            self.make_store().get_checkpoint(
                scenario["checkpoint"]["checkpoint_id"]
            )["status"],
            "anchoring",
        )

        restarted = self.make_adapter(scenario)
        recovered = self.complete(scenario, adapter=restarted)
        self.assertEqual(recovered["status"], "verified_effect")
        self.assertEqual(len(self.list_claims(scenario["namespace"])), 2)
        self.assertEqual(
            self.make_store().get_checkpoint(
                scenario["checkpoint"]["checkpoint_id"]
            )["status"],
            "completed",
        )

    def test_retention_read_outage_on_completed_claim_returns_unknown_then_recovers(self):
        scenario = self.make_scenario()
        completed = self.complete(scenario)
        self.assertEqual(completed["status"], "verified_effect")

        failing_s3 = FailOnceRetentionRead(self.make_s3_client())
        restarted = self.make_adapter(scenario, s3_client=failing_s3)
        uncertain = self.complete(scenario, adapter=restarted)
        self.assertEqual(uncertain["status"], "unknown")
        self.assertEqual(
            uncertain["reason"],
            "external_anchor_verification_failed",
        )

        recovered = self.complete(scenario, adapter=restarted)
        self.assertEqual(recovered["status"], "verified_effect")
        self.assertTrue(failing_s3.failed)

    def test_tampered_dynamodb_anchor_proof_is_not_accepted_even_when_s3_objects_exist(self):
        scenario = self.make_scenario()
        completed = self.complete(scenario)
        self.assertEqual(completed["status"], "verified_effect")
        self.assertEqual(len(self.list_claims(scenario["namespace"])), 2)

        key = {
            "PK": f"RUN#{scenario['run_id']}",
            "SK": f"CALL#{scenario['call_id']}",
        }
        item = self.make_table().get_item(
            Key=key,
            ConsistentRead=True,
        )["Item"]
        proof = json.loads(item["anchor_proof_json"])
        proof["event_object"]["version_id"] = "forged-version-id"
        self.make_table().update_item(
            Key=key,
            UpdateExpression="SET anchor_proof_json = :proof",
            ExpressionAttributeValues={
                ":proof": json.dumps(proof, sort_keys=True, separators=(",", ":")),
            },
        )

        restarted = self.make_adapter(scenario)
        outcome = self.complete(scenario, adapter=restarted)
        self.assertEqual(outcome["status"], "unknown")
        self.assertEqual(
            outcome["reason"],
            "external_anchor_verification_failed",
        )

    def test_changed_retry_while_anchoring_is_rejected_and_exact_retry_succeeds(self):
        failing_s3 = FailOnceForCallObject(self.make_s3_client())
        scenario = self.make_scenario(s3_client=failing_s3)
        first = self.complete(scenario)
        self.assertEqual(first["status"], "unknown")

        changed_result = {
            "ok": False,
            "result": {
                "role_name": scenario["role_name"],
                "ResponseMetadata": {
                    "RequestId": scenario["result_event"]["result"]["ResponseMetadata"]["RequestId"],
                },
                "error": "replayed with a different outcome",
            },
        }
        with self.assertRaises(CloudTrailEvidenceError):
            self.complete(scenario, result_event=changed_result)

        recovered = self.complete(scenario)
        self.assertEqual(recovered["status"], "verified_effect")
        self.assertEqual(len(self.list_claims(scenario["namespace"])), 2)

    def test_eight_independently_timed_workers_converge_on_one_claim(self):
        scenario = self.make_scenario()
        worker_count = 8
        initial_read_barrier = Barrier(worker_count)
        captured = []
        capture_lock = Lock()

        def worker(index):
            # Each worker has its own observer clock. This deliberately makes
            # query_completed_at and the signed receipt differ across workers.
            worker_clock = scenario["clock"] + timedelta(milliseconds=17 * index)
            adapter = self.make_adapter(
                scenario,
                clock=lambda: worker_clock,
            )
            adapter.store = CapturePreparedClaims(
                adapter.store,
                captured,
                capture_lock,
                initial_read_barrier=initial_read_barrier,
            )
            return self.complete(scenario, adapter=adapter)

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            outcomes = list(executor.map(worker, range(worker_count)))

        self.assertEqual(
            [item["status"] for item in outcomes],
            ["verified_effect"] * worker_count,
            msg=f"independently timed worker outcomes: {outcomes!r}",
        )
        self.assertEqual(len(captured), worker_count)
        observed_end_times = {
            claim["anchor_record"]["receipt"]["coverage"]["query_end_time"]
            for claim in captured
        }
        self.assertGreater(
            len(observed_end_times),
            1,
            "the race must exercise distinct observer completion timestamps",
        )
        self.assertEqual(len(self.list_claims(scenario["namespace"])), 2)
        checkpoint = self.make_store().get_checkpoint(
            scenario["checkpoint"]["checkpoint_id"]
        )
        self.assertEqual(checkpoint["status"], "completed")
        self.assertEqual(
            checkpoint["anchor_proof"]["claim_sha256"],
            outcomes[0]["external_anchor"]["claim_sha256"],
        )
        self.assertTrue(
            all(
                item["external_anchor"]["claim_sha256"]
                == checkpoint["anchor_proof"]["claim_sha256"]
                for item in outcomes
            )
        )

    def test_checkpoint_read_outage_fails_closed_before_any_s3_claim_is_written(self):
        scenario = self.make_scenario()
        before = len(self.list_claims(scenario["namespace"]))
        unavailable_store = self.make_store(
            table=UnavailableCheckpointReads(self.make_table())
        )
        adapter = self.make_adapter(scenario)
        adapter.store = unavailable_store

        with self.assertRaises(CloudTrailStoreError):
            self.complete(scenario, adapter=adapter)

        self.assertEqual(len(self.list_claims(scenario["namespace"])), before)

    def test_peer_clock_skew_beyond_margin_times_out_the_shared_rate_slot(self):
        account_number = int(uuid.uuid4().hex[:8], 16) % 1_000_000_000
        account_id = "9" + f"{account_number:09d}" + "11"
        local_clock = time.time() - 10.0
        table = self.make_table()
        table.put_item(
            Item={
                "PK": f"RATE#{account_id}#{REGION}",
                "SK": "LOOKUP",
                "next_allowed_at": Decimal(str(time.time() + 1.0)),
            }
        )
        store = self.make_store(
            table=table,
            rate_limit_wait_seconds=1,
            rate_limit_clock_skew_margin_seconds=0.1,
            clock=lambda: local_clock,
        )

        with self.assertRaisesRegex(
            CloudTrailStoreError,
            "timed out waiting for a shared CloudTrail account/Region rate slot",
        ):
            with store.lookup_rate_slot(
                account_id=account_id,
                region=REGION,
                min_interval_seconds=0,
            ):
                self.fail("a host with skew beyond the configured budget must not obtain a slot")


if __name__ == "__main__":
    unittest.main()
