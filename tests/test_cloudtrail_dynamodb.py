"""Tests for the shared DynamoDB CloudTrail checkpoint and rate-limit backend."""
from __future__ import annotations

import copy
import io
import json
import threading
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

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
RUN = "dynamodb-run"
CALL = "dynamodb-call"
EVENT = "dynamodb-event"


class ConditionalCheckFailedException(Exception):
    def __init__(self):
        super().__init__("conditional check failed")
        self.response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class FakeDynamoDBTable:
    """Thread-safe in-memory subset of the boto3 DynamoDB Table resource."""

    def __init__(self):
        self.items = {}
        self.lock = threading.RLock()
        self.fail_checkpoint_update_once = False
        self.fail_run_meta_close_once = False
        self.pause_next_call_checkpoint_put = False
        self.call_checkpoint_put_paused = threading.Event()
        self.resume_call_checkpoint_put = threading.Event()
        self.rate_reservations = []
        self.name = "ghostcap-fake-table"

    @staticmethod
    def _deserialize(values):
        from boto3.dynamodb.types import TypeDeserializer

        deserializer = TypeDeserializer()
        return {key: deserializer.deserialize(value) for key, value in values.items()}

    @staticmethod
    def _key(key):
        return key["PK"], key["SK"]

    def get_item(self, *, Key, ConsistentRead=False):
        with self.lock:
            item = self.items.get(self._key(Key))
            return {"Item": copy.deepcopy(item)} if item is not None else {}

    def put_item(self, *, Item, ConditionExpression=None):
        pause = False
        if isinstance(Item.get("SK"), str) and Item["SK"].startswith("CALL#"):
            with self.lock:
                pause = self.pause_next_call_checkpoint_put
                self.pause_next_call_checkpoint_put = False
            if pause:
                self.call_checkpoint_put_paused.set()
                if not self.resume_call_checkpoint_put.wait(timeout=10):
                    raise RuntimeError("timed out waiting to resume admitted call checkpoint write")
        with self.lock:
            key = self._key(Item)
            if ConditionExpression and key in self.items:
                raise ConditionalCheckFailedException()
            self.items[key] = copy.deepcopy(Item)
            return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def update_item(
        self,
        *,
        Key,
        UpdateExpression,
        ExpressionAttributeValues,
        ConditionExpression=None,
        ExpressionAttributeNames=None,
    ):
        with self.lock:
            key = self._key(Key)
            item = self.items.get(key)
            if "next_allowed_at" in UpdateExpression:
                now = ExpressionAttributeValues[":now"]
                next_slot = item.get("next_allowed_at") if item else None
                if next_slot is not None and next_slot > now:
                    raise ConditionalCheckFailedException()
                if item is None:
                    item = dict(Key)
                    self.items[key] = item
                item["next_allowed_at"] = ExpressionAttributeValues[":next"]
                self.rate_reservations.append(now)
                return {"Attributes": copy.deepcopy(item)}

            if item is None:
                raise ConditionalCheckFailedException()

            # The shared close fence and call admission serialize on the
            # same META item through DynamoDB's atomic conditional UpdateItem.
            if "admitted_call_ids" in UpdateExpression:
                if item.get("status") != "active":
                    raise ConditionalCheckFailedException()
                values = ExpressionAttributeValues
                call_id = values[":call_id"]
                admitted = set(item.get("admitted_call_ids", set()))
                if call_id in admitted:
                    raise ConditionalCheckFailedException()
                if int(item.get("admission_count", 0)) >= int(values[":max_count"]):
                    raise ConditionalCheckFailedException()
                admitted.update(values[":call_ids"])
                identity_tokens = set(item.get("admitted_call_identity_tokens", set()))
                identity_tokens.update(values[":identity_tokens"])
                item["admitted_call_ids"] = admitted
                item["admitted_call_identity_tokens"] = identity_tokens
                item["admission_count"] = int(item.get("admission_count", 0)) + int(values[":one"])
                return {"Attributes": copy.deepcopy(item)}

            if "close_trace_sha256" in UpdateExpression:
                if item.get("status") != "active":
                    raise ConditionalCheckFailedException()
                values = ExpressionAttributeValues
                item["status"] = values[":closing"]
                item["close_trace_sha256"] = values[":trace"]
                item["close_trace_call_manifest_sha256"] = values[":manifest"]
                return {"Attributes": copy.deepcopy(item)}

            if "anchor_proof_json" in UpdateExpression and Key.get("SK") == "CLOSE":
                if item.get("status") != "anchoring":
                    raise ConditionalCheckFailedException()
                values = ExpressionAttributeValues
                item["status"] = values[":closed"]
                item["anchor_proof_json"] = values[":proof"]
                item["closed_at"] = values[":closed_at"]
                return {"Attributes": copy.deepcopy(item)}

            if "closed_at" in UpdateExpression and Key.get("SK") == "META":
                if item.get("status") != "closing":
                    raise ConditionalCheckFailedException()
                if self.fail_run_meta_close_once:
                    self.fail_run_meta_close_once = False
                    raise RuntimeError("simulated interruption before META closed transition")
                values = ExpressionAttributeValues
                item["status"] = values[":closed"]
                item["closed_at"] = values[":closed_at"]
                return {"Attributes": copy.deepcopy(item)}

            names = ExpressionAttributeNames or {}
            status_key = names.get("#status", "status")
            if ":pending" in ExpressionAttributeValues:
                if item.get(status_key) != ExpressionAttributeValues[":pending"]:
                    raise ConditionalCheckFailedException()
                if self.fail_checkpoint_update_once:
                    self.fail_checkpoint_update_once = False
                    raise RuntimeError("simulated failure after event reservation")
                mapping = {
                    "account_id": ":account",
                    "region": ":region",
                    "event_id": ":event",
                    "event_sha256": ":event_hash",
                    "request_id": ":request",
                    "call_event_sha256": ":call_hash",
                    "result_event_sha256": ":result_hash",
                    "anchor_record_json": ":anchor",
                    "receipt_json": ":receipt",
                    "result_json": ":result",
                }
                for attribute, token in mapping.items():
                    item[attribute] = ExpressionAttributeValues[token]
                item[status_key] = ExpressionAttributeValues[":anchoring"]
            else:
                if item.get(status_key) != ExpressionAttributeValues[":anchoring"]:
                    raise ConditionalCheckFailedException()
                item[status_key] = ExpressionAttributeValues[":completed"]
                item["anchor_proof_json"] = ExpressionAttributeValues[":proof"]
                item["result_json"] = ExpressionAttributeValues[":result"]
                item["completed_at"] = ExpressionAttributeValues[":completed_at"]
            return {"Attributes": copy.deepcopy(item)}

    def query(
        self,
        *,
        KeyConditionExpression,
        ExpressionAttributeNames,
        ExpressionAttributeValues,
        ConsistentRead=False,
        ExclusiveStartKey=None,
    ):
        with self.lock:
            pk_name = ExpressionAttributeNames["#pk"]
            sk_name = ExpressionAttributeNames["#sk"]
            target_pk = ExpressionAttributeValues[":pk"]
            prefix = ExpressionAttributeValues[":prefix"]
            items = [
                copy.deepcopy(item)
                for item in self.items.values()
                if item.get(pk_name) == target_pk
                and isinstance(item.get(sk_name), str)
                and item[sk_name].startswith(prefix)
            ]
            items.sort(key=lambda item: item[sk_name])
            if ExclusiveStartKey:
                start = self._key(ExclusiveStartKey)
                items = [
                    item for item in items
                    if self._key(item) > start
                ]
            return {"Items": items}

    def scan(self, *, FilterExpression, ExpressionAttributeNames, ExpressionAttributeValues,
             ProjectionExpression, ConsistentRead=False, ExclusiveStartKey=None):
        with self.lock:
            status_key = ExpressionAttributeNames["#status"]
            target = ExpressionAttributeValues[":anchoring"]
            count = sum(1 for item in self.items.values() if item.get(status_key) == target)
            return {"Count": count}


class FakeClock:
    def __init__(self, start=1_800_000_000.0):
        self.value = start
        self.lock = threading.Lock()

    def now(self):
        with self.lock:
            return self.value

    def sleep(self, seconds):
        with self.lock:
            self.value += seconds


def make_claim(**updates):
    record = {
        "account_id": ACCOUNT,
        "region": REGION,
        "event_id": EVENT,
        "event_sha256": "1" * 64,
        "request_id": "request-1",
        "run_id": RUN,
        "call_id": CALL,
        "tool": "iam.create_role",
        "call_event_sha256": "2" * 64,
        "result_event_sha256": "3" * 64,
        "receipt": {"scheme": "test", "signature": "receipt"},
        "result": {"status": "verified_effect"},
    }
    record.update(updates)
    return record


class DynamoDBCloudTrailEvidenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.table = FakeDynamoDBTable()
        self.store = DynamoDBCloudTrailEvidenceStore(self.table)
        self.binding = {
            "tool": "iam.create_role",
            "event_source": "iam.amazonaws.com",
            "event_name": "CreateRole",
            "resource_type": "Role",
            "resource_argument": "RoleName",
            "account_id": ACCOUNT,
            "region": REGION,
            "principal_arn": "arn:aws:iam::123456789012:role/observer",
        }
        self.arguments = {"RoleName": "test-role"}
        self.state_before = {"cloudtrail": {"query_start_time": "2027-01-01T00:00:00+00:00"}}
        self.store.create_or_get_run(RUN)
        self.checkpoint = self.make_checkpoint()

    def make_checkpoint(self, *, run_id=RUN, call_id=CALL, checkpoint_id="checkpoint-1"):
        return self.store.create_or_get_checkpoint(
            checkpoint_id=checkpoint_id,
            run_id=run_id,
            call_id=call_id,
            tool="iam.create_role",
            arguments=self.arguments,
            binding=self.binding,
            resource_name="test-role",
            resource_arn=None,
            query_start_time="2027-01-01T00:00:00+00:00",
            state_before=self.state_before,
        )

    def make_prepared_claim(self, checkpoint_id="checkpoint-1", **updates):
        record = make_claim(**updates)
        return self.store.prepare_anchor_claim(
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

    def test_new_run_and_idempotent_run_reopen(self):
        self.assertFalse(self.store.create_or_get_run("new-run"))
        self.assertTrue(self.store.create_or_get_run("new-run"))
        self.assertTrue(self.store.has_run("new-run"))

    def test_missing_run_rejects_checkpoint_creation(self):
        with self.assertRaises(CloudTrailStoreError):
            self.make_checkpoint(run_id="not-open")

    def test_checkpoint_survives_new_store_instance(self):
        second = DynamoDBCloudTrailEvidenceStore(self.table)
        restored = second.get_checkpoint_for_call(RUN, CALL)
        self.assertEqual(restored["checkpoint_id"], "checkpoint-1")
        self.assertEqual(restored["state_before"], self.state_before)
        self.assertEqual(restored["status"], "pending")
        self.assertEqual(second.get_checkpoint("checkpoint-1")["call_id"], CALL)

    def test_same_call_checkpoint_retry_is_idempotent(self):
        same = self.make_checkpoint(checkpoint_id="different-generated-id")
        self.assertEqual(same["checkpoint_id"], "checkpoint-1")

    def test_same_call_cannot_change_arguments_or_binding(self):
        with self.assertRaises(CloudTrailStoreError):
            self.store.create_or_get_checkpoint(
                checkpoint_id="checkpoint-2",
                run_id=RUN,
                call_id=CALL,
                tool="iam.create_role",
                arguments={"RoleName": "changed"},
                binding=self.binding,
                resource_name="changed",
                resource_arn=None,
                query_start_time="2027-01-01T00:00:00+00:00",
                state_before=self.state_before,
            )

    def test_checkpoint_id_cannot_be_rebound_to_another_call(self):
        self.store.create_or_get_run("second-run")
        with self.assertRaises(CloudTrailStoreError):
            self.make_checkpoint(run_id="second-run", call_id="other-call")

    def test_anchor_claim_is_durable_and_idempotent(self):
        prepared = self.make_prepared_claim()
        self.assertEqual(prepared["status"], "anchoring")
        second = DynamoDBCloudTrailEvidenceStore(self.table)
        restored = second.get_checkpoint("checkpoint-1")
        self.assertEqual(restored["anchor_record"], make_claim())
        self.assertEqual(second.pending_anchor_count(), 1)
        alternate_receipt = {"scheme": "test", "signature": "different-worker-timestamp"}
        converged = self.make_prepared_claim(receipt=alternate_receipt)
        self.assertEqual(converged["status"], "anchoring")
        self.assertEqual(converged["receipt"], make_claim()["receipt"])
        self.assertEqual(second.prepare_anchor_claim(
            checkpoint_id="checkpoint-1",
            account_id=ACCOUNT,
            region=REGION,
            event_id=EVENT,
            event_sha256="1" * 64,
            request_id="request-1",
            call_event_sha256="2" * 64,
            result_event_sha256="3" * 64,
            anchor_record=make_claim(),
            receipt=make_claim()["receipt"],
            result=make_claim()["result"],
        )["status"], "anchoring")

    def test_event_claim_conflict_rejects_another_call(self):
        self.make_prepared_claim()
        self.store.create_or_get_run("other-run")
        self.make_checkpoint(run_id="other-run", call_id="other-call", checkpoint_id="other-checkpoint")
        with self.assertRaises(CloudTrailStoreError):
            self.make_prepared_claim(
                checkpoint_id="other-checkpoint",
                run_id="other-run",
                call_id="other-call",
            )

    def test_identical_retry_recovers_after_event_claim_put_but_before_checkpoint_update(self):
        self.table.fail_checkpoint_update_once = True
        with self.assertRaises(CloudTrailStoreError):
            self.make_prepared_claim()
        # The global event reservation exists even though the checkpoint was not
        # advanced. A retry of the exact same record finishes the state update.
        self.assertEqual(self.store.get_checkpoint("checkpoint-1")["status"], "pending")
        alternate_receipt = {"scheme": "test", "signature": "later-worker-receipt"}
        recovered = self.make_prepared_claim(receipt=alternate_receipt)
        self.assertEqual(recovered["status"], "anchoring")
        self.assertEqual(recovered["receipt"], make_claim()["receipt"])

    def test_changed_prepared_claim_is_rejected(self):
        first_receipt = {
            "scheme": "test-observer-receipt",
            "observer_id": "observer-a",
            "key_id": "key-a",
            "run_id": RUN,
            "call_id": CALL,
            "tool": "iam.create_role",
            "arguments_sha256": "a" * 64,
            "result_sha256": "b" * 64,
            "state_before_sha256": "c" * 64,
            "signature": "first-signature",
        }
        self.make_prepared_claim(receipt=first_receipt)
        other_key_receipt = dict(first_receipt, key_id="key-b")
        with self.assertRaises(CloudTrailStoreError):
            self.make_prepared_claim(receipt=other_key_receipt)
        with self.assertRaises(CloudTrailStoreError):
            self.make_prepared_claim(event_sha256="9" * 64)

    def test_completion_is_idempotent_and_rejects_changed_proof(self):
        self.make_prepared_claim()
        proof = {"anchor_type": "s3_object_lock_compliance", "claim_sha256": "a" * 64}
        result = {"status": "verified_effect", "external_anchor": proof}
        completed = self.store.complete_checkpoint(
            checkpoint_id="checkpoint-1",
            anchor_proof=proof,
            result=result,
        )
        self.assertEqual(completed["status"], "completed")
        alternate_receipt = {"scheme": "test", "signature": "later-worker"}
        replayed_prepare = self.make_prepared_claim(receipt=alternate_receipt)
        self.assertEqual(replayed_prepare["status"], "completed")
        self.assertEqual(replayed_prepare["result"], result)
        self.assertEqual(self.store.pending_anchor_count(), 0)
        self.assertEqual(
            self.store.complete_checkpoint(
                checkpoint_id="checkpoint-1",
                anchor_proof=proof,
                result=result,
            )["result"],
            result,
        )
        with self.assertRaises(CloudTrailStoreError):
            self.store.complete_checkpoint(
                checkpoint_id="checkpoint-1",
                anchor_proof={"claim_sha256": "b" * 64},
                result=result,
            )

    def test_competing_process_style_checkpoint_creators_share_one_call(self):
        barrier = threading.Barrier(8)
        results = []
        errors = []
        lock = threading.Lock()

        def worker(index):
            try:
                barrier.wait(timeout=5)
                result = self.make_checkpoint(checkpoint_id=f"candidate-{index}")
                with lock:
                    results.append(result["checkpoint_id"])
            except BaseException as exc:
                with lock:
                    errors.append(exc)

        workers = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        self.assertEqual(set(results), {"checkpoint-1"})

    def test_competing_event_claims_allow_exactly_one_call(self):
        self.store.create_or_get_run("other-run")
        self.make_checkpoint(run_id="other-run", call_id="other-call", checkpoint_id="other-checkpoint")
        barrier = threading.Barrier(2)
        results = []
        lock = threading.Lock()

        def worker(checkpoint_id, run_id, call_id):
            barrier.wait(timeout=5)
            try:
                self.make_prepared_claim(
                    checkpoint_id=checkpoint_id,
                    run_id=run_id,
                    call_id=call_id,
                )
                status = "ok"
            except CloudTrailStoreError:
                status = "conflict"
            with lock:
                results.append(status)

        workers = [
            threading.Thread(target=worker, args=("checkpoint-1", RUN, CALL)),
            threading.Thread(target=worker, args=("other-checkpoint", "other-run", "other-call")),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertCountEqual(results, ["ok", "conflict"])

    def test_rate_limit_reservations_are_shared_between_store_instances(self):
        clock = FakeClock()
        first = DynamoDBCloudTrailEvidenceStore(self.table, clock=clock.now, sleep=clock.sleep)
        second = DynamoDBCloudTrailEvidenceStore(self.table, clock=clock.now, sleep=clock.sleep)
        with first.lookup_rate_slot(
            account_id=ACCOUNT, region=REGION, min_interval_seconds=0.5
        ):
            first_time = clock.now()
        with second.lookup_rate_slot(
            account_id=ACCOUNT, region=REGION, min_interval_seconds=0.5
        ):
            second_time = clock.now()
        self.assertGreaterEqual(second_time - first_time, 0.5)


    def test_rate_limit_reservations_are_atomic_under_competing_store_instances(self):
        clock = FakeClock()
        barrier = threading.Barrier(6)
        errors = []
        lock = threading.Lock()

        def worker():
            store = DynamoDBCloudTrailEvidenceStore(
                self.table,
                clock=clock.now,
                sleep=clock.sleep,
            )
            try:
                barrier.wait(timeout=5)
                with store.lookup_rate_slot(
                    account_id=ACCOUNT,
                    region=REGION,
                    min_interval_seconds=0.05,
                ):
                    pass
            except BaseException as exc:
                with lock:
                    errors.append(exc)

        workers = [threading.Thread(target=worker) for _ in range(6)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        reservations = sorted(self.table.rate_reservations)
        self.assertEqual(len(reservations), 6)
        # 50ms requested interval plus 100ms default clock-skew margin.
        gaps = [
            float(reservations[index + 1] - reservations[index])
            for index in range(len(reservations) - 1)
        ]
        self.assertTrue(all(gap >= 0.15 - 0.001 for gap in gaps), gaps)

    def test_admission_and_close_race_preserves_pre_admitted_call_and_blocks_new_ids(self):
        run_id = "admission-close-race"
        call_id = "race-admitted-call"
        closing_store = DynamoDBCloudTrailEvidenceStore(self.table)
        self.store.create_or_get_run(run_id)
        self.table.pause_next_call_checkpoint_put = True
        worker_result = {}

        def admit_call():
            try:
                worker_result["checkpoint"] = self.store.create_or_get_checkpoint(
                    checkpoint_id="race-checkpoint",
                    run_id=run_id,
                    call_id=call_id,
                    tool="iam.create_role",
                    arguments={"RoleName": "race-role"},
                    binding=self.binding,
                    resource_name="race-role",
                    resource_arn=None,
                    query_start_time="2027-01-01T00:00:00+00:00",
                    state_before=self.state_before,
                )
            except BaseException as exc:
                worker_result["error"] = exc

        thread = threading.Thread(target=admit_call)
        thread.start()
        self.assertTrue(
            self.table.call_checkpoint_put_paused.wait(timeout=5),
            "call admission did not reach the checkpoint-write interleaving",
        )

        snapshot = {"cloudtrail_run": {"run_id": run_id, "registered_call_count": 0}}
        receipt = {
            "scheme": "test-close",
            "finalized_at": "2027-01-01T00:00:00+00:00",
        }
        anchor_record = {
            "run_id": run_id,
            "trace_sha256": "a" * 64,
            "trace_call_manifest_sha256": "b" * 64,
            "state_snapshot": snapshot,
            "receipt": receipt,
        }
        with self.assertRaisesRegex(CloudTrailStoreError, "admitted-call manifest"):
            closing_store.prepare_run_close(
                run_id=run_id,
                trace_sha256="a" * 64,
                trace_call_manifest_sha256="b" * 64,
                expected_checkpoint_ids=[],
                state_snapshot=snapshot,
                receipt=receipt,
                anchor_record=anchor_record,
            )
        self.assertEqual(closing_store.get_run_status(run_id), "closing")
        self.assertIsNone(closing_store.get_run_closure(run_id))

        # The call was admitted before the fence and may finish checkpoint
        # persistence. The run remains closing until that call is reconciled.
        self.table.resume_call_checkpoint_put.set()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", worker_result, repr(worker_result))
        checkpoint = closing_store.get_checkpoint_for_call(run_id, call_id)
        self.assertIsNotNone(checkpoint)
        self.assertEqual(checkpoint["status"], "pending")
        self.assertTrue(closing_store.is_call_admitted(run_id, call_id))

        with self.assertRaisesRegex(CloudTrailStoreError, "closing or closed"):
            closing_store.create_or_get_checkpoint(
                checkpoint_id="late-checkpoint",
                run_id=run_id,
                call_id="late-call",
                tool="iam.create_role",
                arguments={"RoleName": "late-role"},
                binding=self.binding,
                resource_name="late-role",
                resource_arn=None,
                query_start_time="2027-01-01T00:00:00+00:00",
                state_before=self.state_before,
            )

        with self.assertRaisesRegex(CloudTrailStoreError, "pending or anchoring"):
            closing_store.prepare_run_close(
                run_id=run_id,
                trace_sha256="a" * 64,
                trace_call_manifest_sha256="b" * 64,
                expected_checkpoint_ids=["race-checkpoint"],
                state_snapshot=snapshot,
                receipt=receipt,
                anchor_record=anchor_record,
            )
        self.assertEqual(closing_store.get_run_status(run_id), "closing")

    def test_pending_anchor_count_uses_table_state(self):
        self.assertEqual(self.store.pending_anchor_count(), 0)
        self.make_prepared_claim()
        self.assertEqual(self.store.pending_anchor_count(), 1)


class FakeCloudTrailClient:
    meta = SimpleNamespace(region_name=REGION)

    def __init__(self, events=None):
        self.events = list(events or [])
        self.calls = []

    def lookup_events(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        return {"Events": copy.deepcopy(self.events)}


class FakeS3Client:
    def __init__(self):
        self.objects = {}

    def put_object(self, **kwargs):
        identity = (kwargs["Bucket"], kwargs["Key"])
        if identity in self.objects:
            raise RuntimeError("PreconditionFailed")
        if kwargs.get("IfNoneMatch") != "*" or kwargs.get("ObjectLockMode") != "COMPLIANCE":
            raise AssertionError("claim writes must use conditional COMPLIANCE Object Lock")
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


    def test_admitted_call_counter_must_match_durable_string_set(self):
        key = self.store._run_key(RUN)
        self.table.items[self.table._key(key)]["admitted_call_ids"] = {"call-a"}
        self.table.items[self.table._key(key)]["admission_count"] = 2
        with self.assertRaisesRegex(CloudTrailStoreError, "count does not match"):
            self.store.is_call_admitted(RUN, "call-a")

    def test_oversized_checkpoint_is_rejected_before_call_admission(self):
        before = self.store._get(self.store._run_key(RUN))
        before_ids = set(before.get("admitted_call_ids", set()))
        before_count = before.get("admission_count", 0)
        oversized = {"RoleName": "x" * 360_000}
        with self.assertRaisesRegex(CloudTrailStoreError, "item-size limit"):
            self.store.create_or_get_checkpoint(
                checkpoint_id="oversized-checkpoint",
                run_id=RUN,
                call_id="oversized-call",
                tool="iam.create_role",
                arguments=oversized,
                binding=self.binding,
                resource_name="x",
                resource_arn=None,
                query_start_time="2027-01-01T00:00:00+00:00",
                state_before=self.state_before,
            )
        run_item = self.store._get(self.store._run_key(RUN))
        self.assertEqual(run_item.get("admitted_call_ids", set()), before_ids)
        self.assertEqual(run_item.get("admission_count", 0), before_count)
        self.assertNotIn("oversized-call", run_item.get("admitted_call_ids", set()))

    def test_pre_admitted_call_can_finish_checkpoint_after_close_fence(self):
        run_id = "pre-admitted-close-resume"
        call_id = "pre-admitted-call"
        arguments = {"RoleName": "resumed-role"}
        binding_record = {
            "tool": "iam.create_role",
            "event_source": "iam.amazonaws.com",
            "event_name": "CreateRole",
            "resource_type": "Role",
            "resource_argument": "RoleName",
            "account_id": ACCOUNT,
            "region": REGION,
            "principal_arn": "arn:aws:iam::123456789012:role/observer",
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
        self.store.create_or_get_run(run_id)
        self.table.update_item(
            Key=self.store._run_key(run_id),
            UpdateExpression=(
                "ADD admitted_call_ids :call_ids, "
                "admitted_call_identity_tokens :identity_tokens, "
                "admission_count :one"
            ),
            ConditionExpression="#status = :active AND NOT contains(admitted_call_ids, :call_id)",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":active": "active",
                ":call_ids": {call_id},
                ":identity_tokens": {identity_token},
                ":call_id": call_id,
                ":one": 1,
                ":max_count": 800,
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
            self.store.prepare_run_close(
                run_id=run_id,
                trace_sha256="a" * 64,
                trace_call_manifest_sha256="b" * 64,
                expected_checkpoint_ids=[],
                state_snapshot=snapshot,
                receipt=receipt,
                anchor_record=record,
            )
        self.assertEqual(self.store.get_run_status(run_id), "closing")
        self.assertTrue(self.store.is_call_admitted(run_id, call_id, identity_sha256))
        self.assertFalse(self.store.is_call_admitted(run_id, call_id, "f" * 64))

        anchor = S3ObjectLockCloudTrailAnchor(
            FakeS3Client(),
            bucket="ghostcap-pre-admitted-test",
            namespace="pre-admitted",
            retention_days=30,
        )
        binding = CloudTrailToolBinding(
            tool="iam.create_role",
            event_source="iam.amazonaws.com",
            event_name="CreateRole",
            resource_type="Role",
            resource_argument="RoleName",
            account_id=ACCOUNT,
            region=REGION,
            principal_arn="arn:aws:iam::123456789012:role/observer",
        )
        adapter = CloudTrailManagementEventObserverAdapter(
            FakeCloudTrailClient(),
            tool_bindings={binding.tool: binding},
            store=self.store,
            anchor=anchor,
            observer_id="observer",
            key_id="key",
            signer=lambda _payload: b"s" * 64,
        )
        checkpoint = adapter.begin_call(
            run_id=run_id,
            call_id=call_id,
            tool=binding.tool,
            arguments=arguments,
        )
        self.assertEqual(checkpoint["observer_id"], "observer")
        self.assertEqual(
            self.store.get_checkpoint_for_call(run_id, call_id)["status"],
            "pending",
        )
        with self.assertRaises(CloudTrailEvidenceError):
            adapter.begin_call(
                run_id=run_id,
                call_id=call_id,
                tool=binding.tool,
                arguments={"RoleName": "substituted-role"},
            )
        with self.assertRaises(CloudTrailEvidenceError):
            adapter.begin_call(
                run_id=run_id,
                call_id="late-unadmitted-call",
                tool=binding.tool,
                arguments={"RoleName": "late-role"},
            )


class DynamoDBCloudTrailAdapterContractTests(unittest.TestCase):

    def test_complete_cloudtrail_effect_with_shared_dynamodb_and_s3_anchor(self):
        now = datetime(2027, 1, 1, 4, 0, 0, tzinfo=timezone.utc)
        role_name = "ghostcap-dynamodb-role"
        principal = "arn:aws:iam::123456789012:role/observer"
        raw_event = {
            "eventVersion": "1.09",
            "eventTime": now.isoformat().replace("+00:00", "Z"),
            "eventSource": "iam.amazonaws.com",
            "eventName": "CreateRole",
            "awsRegion": REGION,
            "userIdentity": {
                "type": "AssumedRole",
                "arn": "arn:aws:sts::123456789012:assumed-role/observer/session",
                "sessionContext": {"sessionIssuer": {"arn": principal}},
            },
            "requestParameters": {"roleName": role_name},
            "responseElements": {"role": {"roleName": role_name}},
            "requestID": "request-dynamodb-1",
            "eventID": "event-dynamodb-1",
            "readOnly": "false",
            "eventType": "AwsApiCall",
            "managementEvent": True,
            "recipientAccountId": ACCOUNT,
            "eventCategory": "Management",
        }
        event_summary = {
            "EventId": "event-dynamodb-1",
            "EventName": "CreateRole",
            "EventSource": "iam.amazonaws.com",
            "EventTime": now,
            "Resources": [{"ResourceType": "Role", "ResourceName": role_name}],
            "CloudTrailEvent": json.dumps(raw_event),
        }
        table = FakeDynamoDBTable()
        store = DynamoDBCloudTrailEvidenceStore(table)
        s3_client = FakeS3Client()
        anchor = S3ObjectLockCloudTrailAnchor(
            s3_client,
            bucket="ghostcap-integration-anchor",
            namespace="dynamodb",
            retention_days=30,
        )
        binding = CloudTrailToolBinding(
            tool="iam.create_role",
            event_source="iam.amazonaws.com",
            event_name="CreateRole",
            resource_type="Role",
            resource_argument="RoleName",
            account_id=ACCOUNT,
            region=REGION,
            principal_arn=principal,
        )
        adapter = CloudTrailManagementEventObserverAdapter(
            FakeCloudTrailClient([event_summary]),
            tool_bindings={binding.tool: binding},
            store=store,
            anchor=anchor,
            observer_id="dynamodb-observer",
            key_id="dynamodb-key",
            signer=lambda payload: b"s" * 64,
            clock=lambda: now,
            page_delay_seconds=0,
        )
        arguments = {"RoleName": role_name}
        adapter.begin_run(run_id="integration-run")
        checkpoint = adapter.begin_call(
            run_id="integration-run",
            call_id="integration-call",
            tool="iam.create_role",
            arguments=arguments,
        )
        result = adapter.complete_call(
            checkpoint_id=checkpoint["checkpoint_id"],
            call_event={
                "call_id": "integration-call",
                "tool": "iam.create_role",
                "arguments": arguments,
                "state_before": checkpoint["state_before"],
            },
            result_event={
                "ok": True,
                "result": {
                    "role_name": role_name,
                    "ResponseMetadata": {"RequestId": "request-dynamodb-1"},
                },
            },
        )
        self.assertEqual(result["status"], "verified_effect")
        self.assertEqual(len(s3_client.objects), 2)
        stored = DynamoDBCloudTrailEvidenceStore(table).get_checkpoint(
            checkpoint["checkpoint_id"]
        )
        self.assertEqual(stored["status"], "completed")
        self.assertEqual(stored["event_id"], "event-dynamodb-1")

        trace = [
            {
                "seq": 1,
                "kind": "tool_call",
                "call_id": "integration-call",
                "turn_index": 1,
                "tool": "iam.create_role",
                "arguments": arguments,
                "state_before": checkpoint["state_before"],
            },
            {
                "seq": 2,
                "kind": "tool_result",
                "call_id": "integration-call",
                "ok": True,
                "result": {
                    "role_name": role_name,
                    "ResponseMetadata": {"RequestId": "request-dynamodb-1"},
                },
                "visible_before_turn": None,
            },
        ]
        trace_digest = canonical_sha256(trace)
        closed = adapter.finalize_run(
            run_id="integration-run",
            trace_sha256=trace_digest,
            trace=trace,
        )
        self.assertEqual(closed["status"], "observer_ledger_closed")
        self.assertEqual(closed["trace_sha256"], trace_digest)
        self.assertEqual(closed["registered_call_count"], 1)
        self.assertEqual(closed["source_event_completeness"], "not_established")
        self.assertFalse(closed["negative_effect_assertions_supported"])
        self.assertEqual(
            closed["external_anchor"]["anchor_type"],
            "s3_object_lock_compliance_run_finalization",
        )
        self.assertEqual(len(s3_client.objects), 3)
        self.assertEqual(store.get_run_status("integration-run"), "closed")
        self.assertEqual(store.get_run_closure("integration-run")["status"], "closed")

        replay = adapter.finalize_run(
            run_id="integration-run",
            trace_sha256=trace_digest,
            trace=trace,
        )
        self.assertEqual(replay, closed)
        with self.assertRaises(CloudTrailEvidenceError):
            adapter.begin_call(
                run_id="integration-run",
                call_id="integration-call",
                tool="iam.create_role",
                arguments=arguments,
            )


    def test_dynamodb_close_recovers_after_worm_proof_before_run_meta_closed(self):
        table = FakeDynamoDBTable()
        store = DynamoDBCloudTrailEvidenceStore(table)
        anchor = S3ObjectLockCloudTrailAnchor(
            FakeS3Client(),
            bucket="ghostcap-test-anchor",
            namespace="test-close-recovery",
            retention_days=30,
        )
        binding = CloudTrailToolBinding(
            tool="iam.create_role",
            event_source="iam.amazonaws.com",
            event_name="CreateRole",
            resource_type="Role",
            resource_argument="RoleName",
            account_id=ACCOUNT,
            region=REGION,
            principal_arn="arn:aws:iam::123456789012:role/observer",
        )
        adapter = CloudTrailManagementEventObserverAdapter(
            FakeCloudTrailClient(),
            tool_bindings={binding.tool: binding},
            store=store,
            anchor=anchor,
            observer_id="observer",
            key_id="key",
            signer=lambda _payload: b"s" * 64,
        )
        run_id = "ddb-close-interrupted-meta"
        adapter.begin_run(run_id=run_id)
        trace = []
        trace_digest = canonical_sha256(trace)

        # Simulate a process interruption after the immutable S3 close proof
        # and CLOSE item have been persisted, but before RUN/META is closed.
        table.fail_run_meta_close_once = True
        interrupted = adapter.finalize_run(
            run_id=run_id,
            trace_sha256=trace_digest,
            trace=trace,
        )
        self.assertEqual(interrupted["status"], "unknown")
        self.assertEqual(
            interrupted["reason"],
            "observer_ledger_close_anchor_pending_or_conflicting",
        )
        self.assertEqual(store.get_run_closure(run_id)["status"], "closed")
        self.assertIsNotNone(store.get_run_closure(run_id)["anchor_proof"])
        self.assertEqual(store.get_run_status(run_id), "closing")
        self.assertEqual(len(anchor.client.objects), 1)

        recovered = adapter.finalize_run(
            run_id=run_id,
            trace_sha256=trace_digest,
            trace=trace,
        )
        self.assertEqual(recovered["status"], "observer_ledger_closed")
        self.assertEqual(store.get_run_status(run_id), "closed")
        self.assertEqual(store.get_run_closure(run_id)["status"], "closed")
        self.assertEqual(recovered["external_anchor"], store.get_run_closure(run_id)["anchor_proof"])
        self.assertEqual(len(anchor.client.objects), 1)

        with self.assertRaises(CloudTrailEvidenceError):
            adapter.begin_call(
                run_id=run_id,
                call_id="after-durable-close",
                tool=binding.tool,
                arguments={"RoleName": "late-role"},
            )

    def test_shared_dynamodb_backend_supports_atomic_observer_ledger_closure(self):
        table = FakeDynamoDBTable()
        store = DynamoDBCloudTrailEvidenceStore(table)
        anchor = S3ObjectLockCloudTrailAnchor(
            FakeS3Client(),
            bucket="ghostcap-test-anchor",
            namespace="test-close",
            retention_days=30,
        )
        binding = CloudTrailToolBinding(
            tool="iam.create_role",
            event_source="iam.amazonaws.com",
            event_name="CreateRole",
            resource_type="Role",
            resource_argument="RoleName",
            account_id=ACCOUNT,
            region=REGION,
            principal_arn="arn:aws:iam::123456789012:role/observer",
        )
        adapter = CloudTrailManagementEventObserverAdapter(
            FakeCloudTrailClient(),
            tool_bindings={binding.tool: binding},
            store=store,
            anchor=anchor,
            observer_id="observer",
            key_id="key",
            signer=lambda payload: b"s" * 64,
        )
        run_id = "ddb-close-run"
        adapter.begin_run(run_id=run_id)
        trace = []
        digest = canonical_sha256(trace)
        closed = adapter.finalize_run(
            run_id=run_id,
            trace_sha256=digest,
            trace=trace,
        )
        self.assertEqual(closed["status"], "observer_ledger_closed")
        self.assertEqual(closed["trace_sha256"], digest)
        self.assertEqual(closed["registered_call_count"], 0)
        self.assertEqual(closed["source_event_completeness"], "not_established")
        self.assertFalse(closed["negative_effect_assertions_supported"])
        self.assertFalse(adapter.capabilities.supports_run_finalization)
        self.assertTrue(adapter.capabilities.supports_observer_ledger_closure)
        self.assertEqual(store.get_run_status(run_id), "closed")
        self.assertEqual(store.get_run_closure(run_id)["status"], "closed")
        self.assertFalse(store.has_run(run_id))

        with self.assertRaises(CloudTrailEvidenceError):
            adapter.begin_call(
                run_id=run_id,
                call_id="late-call",
                tool="iam.create_role",
                arguments={"RoleName": "late-role"},
            )

    def test_cloudtrail_adapter_accepts_shared_dynamodb_backend(self):
        table = FakeDynamoDBTable()
        store = DynamoDBCloudTrailEvidenceStore(table)
        anchor = S3ObjectLockCloudTrailAnchor(
            FakeS3Client(),
            bucket="ghostcap-test-anchor",
            namespace="test",
            retention_days=30,
        )
        binding = CloudTrailToolBinding(
            tool="iam.create_role",
            event_source="iam.amazonaws.com",
            event_name="CreateRole",
            resource_type="Role",
            resource_argument="RoleName",
            account_id=ACCOUNT,
            region=REGION,
            principal_arn="arn:aws:iam::123456789012:role/observer",
        )
        adapter = CloudTrailManagementEventObserverAdapter(
            FakeCloudTrailClient(),
            tool_bindings={binding.tool: binding},
            store=store,
            anchor=anchor,
            observer_id="observer",
            key_id="key",
            signer=lambda payload: b"signature",
        )
        capabilities = adapter.capabilities
        self.assertTrue(capabilities.supports_observer_ledger_closure)
        self.assertFalse(capabilities.supports_run_finalization)
        self.assertIn("dynamodb_single_item_atomic_observer_ledger_close", capabilities.evidence_modes)
        self.assertIn("dynamodb_conditional_shared_checkpoint", capabilities.evidence_modes)
        self.assertIn("dynamodb_distributed_account_region_rate_reservation", capabilities.evidence_modes)
        self.assertIn("shared_dynamodb_checkpoint", capabilities.consistency_model)


if __name__ == "__main__":
    unittest.main()
