"""Tests for durable CloudTrail SQLite state and S3 Object Lock claims."""
from __future__ import annotations

import copy
import io
import multiprocessing
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ghostcap_v06.cloudtrail_anchor import (
    CloudTrailAnchorConflict,
    CloudTrailAnchorError,
    S3ObjectLockCloudTrailAnchor,
)
from ghostcap_v06.cloudtrail_store import (
    CloudTrailStoreError,
    SQLiteCloudTrailEvidenceStore,
)


ACCOUNT = "123456789012"
REGION = "us-east-1"
RUN = "run-1"
CALL = "call-1"
EVENT = "event-1"


class FakeS3ObjectLockClient:
    def __init__(self):
        self.objects = {}
        self.fail_after_first_put = False
        self.put_count = 0
        self.tamper = False
        self.omit_lock_metadata = False
        self.clamp_retention_days = None
        self.body_streams = []

    def put_object(self, **kwargs):
        assert kwargs["IfNoneMatch"] == "*"
        assert kwargs["ObjectLockMode"] == "COMPLIANCE"
        key = kwargs["Key"]
        identity = (kwargs["Bucket"], key)
        if identity in self.objects:
            raise RuntimeError("PreconditionFailed")
        self.put_count += 1
        if self.fail_after_first_put and self.put_count > 1:
            raise RuntimeError("simulated write failure")
        self.objects[identity] = {
            "body": bytes(kwargs["Body"]),
            "retain_until": (
                datetime.now(timezone.utc) + timedelta(days=self.clamp_retention_days)
                if self.clamp_retention_days is not None
                else kwargs["ObjectLockRetainUntilDate"]
            ),
            "mode": kwargs["ObjectLockMode"],
            "last_modified": datetime.now(timezone.utc),
            "version_id": f"v{self.put_count}",
            "etag": f'"fake-etag-{self.put_count}"',
        }
        return {"VersionId": f"v{self.put_count}"}

    def get_object(self, *, Bucket, Key):
        item = self.objects.get((Bucket, Key))
        if item is None:
            raise RuntimeError("NoSuchKey")
        body = item["body"] + (b"tampered" if self.tamper else b"")
        stream = io.BytesIO(body)
        self.body_streams.append(stream)
        return {
            "Body": stream,
            "VersionId": item["version_id"],
            "ETag": item["etag"],
            "LastModified": item["last_modified"],
        }

    def get_object_retention(self, *, Bucket, Key, VersionId=None):
        item = self.objects.get((Bucket, Key))
        if item is None or (VersionId is not None and VersionId != item["version_id"]):
            raise RuntimeError("NoSuchVersion")
        if self.omit_lock_metadata:
            return {}
        return {
            "Retention": {
                "Mode": item["mode"],
                "RetainUntilDate": item["retain_until"],
            }
        }




def _process_initialize_database(path, worker_id, barrier, output):
    try:
        barrier.wait(timeout=20)
        store = SQLiteCloudTrailEvidenceStore(path)
        store.create_or_get_run("multiprocess-startup")
        store.create_or_get_checkpoint(
            checkpoint_id=f"startup-checkpoint-{worker_id}",
            run_id="multiprocess-startup",
            call_id=f"startup-call-{worker_id}",
            tool="iam.create_role",
            arguments={"RoleName": f"role-{worker_id}"},
            binding={"tool": "iam.create_role", "account_id": ACCOUNT, "region": REGION},
            resource_name=f"role-{worker_id}",
            resource_arn=None,
            query_start_time="2027-01-01T00:00:00+00:00",
            state_before={"worker": worker_id},
        )
        output.put(("ok", worker_id))
    except BaseException as exc:
        output.put(("error", worker_id, type(exc).__name__, str(exc)))


def _process_create_same_checkpoint(path, worker_id, run_id, call_id, barrier, output):
    try:
        barrier.wait(timeout=20)
        store = SQLiteCloudTrailEvidenceStore(path)
        checkpoint = store.create_or_get_checkpoint(
            checkpoint_id=f"candidate-checkpoint-{worker_id}",
            run_id=run_id,
            call_id=call_id,
            tool="iam.create_role",
            arguments={"RoleName": "test-role"},
            binding={
                "tool": "iam.create_role",
                "event_source": "iam.amazonaws.com",
                "event_name": "CreateRole",
                "resource_type": "Role",
                "resource_argument": "RoleName",
                "account_id": ACCOUNT,
                "region": REGION,
                "principal_arn": "arn:aws:iam::123456789012:role/observer",
            },
            resource_name="test-role",
            resource_arn=None,
            query_start_time="2027-01-01T00:00:00+00:00",
            state_before={"cloudtrail": {"query_start_time": "2027-01-01T00:00:00+00:00"}},
        )
        output.put(("ok", checkpoint["checkpoint_id"]))
    except BaseException as exc:
        output.put(("error", worker_id, type(exc).__name__, str(exc)))


def _process_claim_same_event(path, run_id, call_id, checkpoint_id, barrier, output):
    try:
        barrier.wait(timeout=20)
        store = SQLiteCloudTrailEvidenceStore(path)
        record = make_claim(run_id=run_id, call_id=call_id)
        store.prepare_anchor_claim(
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
        output.put(("ok", call_id))
    except CloudTrailStoreError as exc:
        output.put(("conflict", call_id, str(exc)))
    except BaseException as exc:
        output.put(("error", call_id, type(exc).__name__, str(exc)))





def _process_take_lookup_rate_slot(path, worker_id, interval, barrier, output):
    try:
        store = SQLiteCloudTrailEvidenceStore(path)
        barrier.wait(timeout=20)
        with store.lookup_rate_slot(
            account_id=ACCOUNT,
            region=REGION,
            min_interval_seconds=interval,
        ) as reserved_at:
            output.put(("ok", worker_id, reserved_at))
            time.sleep(0.01)
    except BaseException as exc:
        output.put(("error", worker_id, type(exc).__name__, str(exc)))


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
        "receipt": {"scheme": "test-signed-receipt", "signature": "test"},
        "result": {"status": "verified_effect"},
    }
    record.update(updates)
    return record


class SQLiteCloudTrailEvidenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "cloudtrail.sqlite3"
        self.store = SQLiteCloudTrailEvidenceStore(self.path)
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

    def tearDown(self):
        self.temp.cleanup()

    def make_checkpoint(self):
        return self.store.create_or_get_checkpoint(
            checkpoint_id="checkpoint-1",
            run_id=RUN,
            call_id=CALL,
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


    def run_processes(self, target, worker_args):
        method = "fork" if "fork" in multiprocessing.get_all_start_methods() else "spawn"
        ctx = multiprocessing.get_context(method)
        barrier = ctx.Barrier(len(worker_args))
        output = ctx.Queue()
        processes = [
            ctx.Process(target=target, args=(*args, barrier, output))
            for args in worker_args
        ]
        try:
            for process in processes:
                process.start()
            results = [output.get(timeout=40) for _ in processes]
            for process in processes:
                process.join(timeout=20)
            alive = [process for process in processes if process.is_alive()]
            for process in alive:
                process.terminate()
                process.join(timeout=5)
            if alive:
                raise AssertionError("a CloudTrail store worker did not terminate")
            failures = [process.exitcode for process in processes if process.exitcode != 0]
            if failures:
                raise AssertionError(f"CloudTrail store worker exit codes: {failures}")
            return results
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
            output.close()

    def test_run_close_requires_completed_checkpoints_and_exact_checkpoint_set(self):
        snapshot = {"cloudtrail_run": {"run_id": RUN}}
        receipt = {"scheme": "test-run-close", "signature": "signed"}
        anchor_record = {
            "run_id": RUN,
            "trace_sha256": "a" * 64,
            "trace_call_manifest_sha256": "b" * 64,
            "state_snapshot": snapshot,
            "receipt": receipt,
        }
        with self.assertRaisesRegex(CloudTrailStoreError, "pending or anchoring"):
            self.store.prepare_run_close(
                run_id=RUN,
                trace_sha256="a" * 64,
                trace_call_manifest_sha256="b" * 64,
                expected_checkpoint_ids=["checkpoint-1"],
                state_snapshot=snapshot,
                receipt=receipt,
                anchor_record=anchor_record,
            )
        with self.assertRaisesRegex(CloudTrailStoreError, "checkpoint set changed"):
            self.store.prepare_run_close(
                run_id=RUN,
                trace_sha256="a" * 64,
                trace_call_manifest_sha256="b" * 64,
                expected_checkpoint_ids=[],
                state_snapshot=snapshot,
                receipt=receipt,
                anchor_record=anchor_record,
            )

    def test_run_close_atomically_fences_calls_and_survives_restart(self):
        record = make_claim()
        self.make_prepared_claim()
        proof = {
            "anchor_type": "s3_object_lock_compliance",
            "claim_sha256": "c" * 64,
        }
        self.store.complete_checkpoint(
            checkpoint_id="checkpoint-1",
            anchor_proof=proof,
            result={"status": "verified_effect"},
        )
        snapshot = {"cloudtrail_run": {"run_id": RUN, "call_count": 1}}
        receipt = {"scheme": "test-run-close", "signature": "signed"}
        anchor_record = {
            "run_id": RUN,
            "trace_sha256": "a" * 64,
            "trace_call_manifest_sha256": "b" * 64,
            "state_snapshot": snapshot,
            "receipt": receipt,
        }
        prepared = self.store.prepare_run_close(
            run_id=RUN,
            trace_sha256="a" * 64,
            trace_call_manifest_sha256="b" * 64,
            expected_checkpoint_ids=["checkpoint-1"],
            state_snapshot=snapshot,
            receipt=receipt,
            anchor_record=anchor_record,
        )
        self.assertEqual(prepared["status"], "anchoring")
        self.assertFalse(self.store.has_run(RUN))
        with self.assertRaisesRegex(CloudTrailStoreError, "closing or has already"):
            self.make_checkpoint()
        with self.assertRaisesRegex(CloudTrailStoreError, "already closed or not active"):
            self.store.create_or_get_run(RUN)

        anchor_proof = {
            "anchor_type": "s3_object_lock_compliance_run_finalization",
            "claim_sha256": "d" * 64,
        }
        closed = self.store.complete_run_close(run_id=RUN, anchor_proof=anchor_proof)
        self.assertEqual(closed["status"], "closed")
        second = SQLiteCloudTrailEvidenceStore(self.path)
        restored = second.get_run_closure(RUN)
        self.assertEqual(restored["trace_sha256"], "a" * 64)
        self.assertEqual(restored["anchor_proof"], anchor_proof)
        self.assertEqual(restored["state_snapshot"], snapshot)
        with self.assertRaisesRegex(CloudTrailStoreError, "already closed or not active"):
            second.create_or_get_run(RUN)

    def test_run_close_replay_cannot_change_trace_or_manifest(self):
        self.make_prepared_claim()
        self.store.complete_checkpoint(
            checkpoint_id="checkpoint-1",
            anchor_proof={"anchor": "proof"},
            result={"status": "verified_effect"},
        )
        snapshot = {"cloudtrail_run": {"run_id": RUN}}
        receipt = {"scheme": "test-run-close", "signature": "signed"}
        record = {
            "run_id": RUN,
            "trace_sha256": "a" * 64,
            "trace_call_manifest_sha256": "b" * 64,
            "state_snapshot": snapshot,
            "receipt": receipt,
        }
        self.store.prepare_run_close(
            run_id=RUN,
            trace_sha256="a" * 64,
            trace_call_manifest_sha256="b" * 64,
            expected_checkpoint_ids=["checkpoint-1"],
            state_snapshot=snapshot,
            receipt=receipt,
            anchor_record=record,
        )
        with self.assertRaisesRegex(CloudTrailStoreError, "replay differs"):
            self.store.prepare_run_close(
                run_id=RUN,
                trace_sha256="e" * 64,
                trace_call_manifest_sha256="b" * 64,
                expected_checkpoint_ids=["checkpoint-1"],
                state_snapshot=snapshot,
                receipt=receipt,
                anchor_record=record,
            )

    def test_simultaneous_first_start_creates_one_usable_database(self):
        startup_path = Path(self.temp.name) / "simultaneous-start.sqlite3"
        args = [(startup_path, worker_id) for worker_id in range(4)]
        results = self.run_processes(
            _process_initialize_database,
            args,
        )
        self.assertEqual(sorted(item[0] for item in results), ["ok"] * 4, repr(results))
        store = SQLiteCloudTrailEvidenceStore(startup_path)
        for worker_id in range(4):
            checkpoint = store.get_checkpoint_for_call(
                "multiprocess-startup",
                f"startup-call-{worker_id}",
            )
            self.assertIsNotNone(checkpoint)

    def test_concurrent_processes_get_one_checkpoint_for_same_run_call(self):
        race_run = "race-run"
        race_call = "race-call"
        self.store.create_or_get_run(race_run)
        args = [(self.path, worker_id, race_run, race_call) for worker_id in range(6)]
        results = self.run_processes(_process_create_same_checkpoint, args)
        self.assertEqual(sorted(item[0] for item in results), ["ok"] * 6, repr(results))
        checkpoint_ids = {item[1] for item in results}
        self.assertEqual(len(checkpoint_ids), 1)
        self.assertIsNotNone(self.store.get_checkpoint_for_call(race_run, race_call))

    def test_concurrent_processes_cannot_claim_same_cloudtrail_event_twice(self):
        self.store.create_or_get_run("parallel-run-2")
        self.store.create_or_get_checkpoint(
            checkpoint_id="parallel-checkpoint-2",
            run_id="parallel-run-2",
            call_id="parallel-call-2",
            tool="iam.create_role",
            arguments=self.arguments,
            binding=self.binding,
            resource_name="test-role",
            resource_arn=None,
            query_start_time="2027-01-01T00:00:00+00:00",
            state_before=self.state_before,
        )
        args = [
            (self.path, RUN, CALL, "checkpoint-1"),
            (self.path, "parallel-run-2", "parallel-call-2", "parallel-checkpoint-2"),
        ]
        results = self.run_processes(_process_claim_same_event, args)
        self.assertCountEqual([item[0] for item in results], ["ok", "conflict"])
        stored = [
            self.store.get_checkpoint("checkpoint-1"),
            self.store.get_checkpoint("parallel-checkpoint-2"),
        ]
        self.assertEqual(sum(item["status"] == "anchoring" for item in stored), 1)


    def test_lookup_rate_limit_is_shared_between_processes(self):
        interval = 0.06
        args = [(self.path, worker_id, interval) for worker_id in range(5)]
        results = self.run_processes(_process_take_lookup_rate_slot, args)
        self.assertEqual(sorted(item[0] for item in results), ["ok"] * 5)
        entered_times = sorted(item[2] for item in results)
        gaps = [
            entered_times[index + 1] - entered_times[index]
            for index in range(len(entered_times) - 1)
        ]
        # Scheduling jitter can shift when a worker records entry after its
        # OS lock is released; still fail if calls collapse into a burst.
        self.assertTrue(all(gap >= interval - 0.001 for gap in gaps), gaps)

    def test_checkpoint_persists_across_store_restart(self):
        second = SQLiteCloudTrailEvidenceStore(self.path)
        second.create_or_get_run(RUN)
        restored = second.get_checkpoint_for_call(RUN, CALL)
        self.assertEqual(restored["checkpoint_id"], self.checkpoint["checkpoint_id"])
        self.assertEqual(restored["state_before"], self.state_before)
        self.assertEqual(restored["status"], "pending")

    def test_same_call_cannot_change_arguments_or_trusted_binding(self):
        changed = dict(self.arguments, RoleName="different-role")
        with self.assertRaises(CloudTrailStoreError):
            self.store.create_or_get_checkpoint(
                checkpoint_id="new-checkpoint",
                run_id=RUN,
                call_id=CALL,
                tool="iam.create_role",
                arguments=changed,
                binding=self.binding,
                resource_name="different-role",
                resource_arn=None,
                query_start_time="2027-01-01T00:00:00+00:00",
                state_before=self.state_before,
            )

    def test_anchor_intent_is_durable_before_external_write(self):
        prepared = self.make_prepared_claim()
        self.assertEqual(prepared["status"], "anchoring")
        second = SQLiteCloudTrailEvidenceStore(self.path)
        restored = second.get_checkpoint(prepared["checkpoint_id"])
        self.assertEqual(restored["status"], "anchoring")
        self.assertEqual(restored["anchor_record"], make_claim())

    def test_prepared_claim_is_idempotent_but_conflicting_claim_is_rejected(self):
        self.make_prepared_claim()
        same = self.make_prepared_claim()
        self.assertEqual(same["status"], "anchoring")
        alternate_receipt = {"scheme": "test-signed-receipt", "signature": "other-worker"}
        converged = self.make_prepared_claim(receipt=alternate_receipt)
        self.assertEqual(converged["status"], "anchoring")
        self.assertEqual(converged["receipt"], make_claim()["receipt"])
        with self.assertRaises(CloudTrailStoreError):
            self.make_prepared_claim(event_sha256="9" * 64)

    def test_prepared_claim_cannot_coalesce_across_observer_key_ids(self):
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

    def test_event_can_only_be_reserved_once_in_local_store(self):
        self.make_prepared_claim()
        self.store.create_or_get_run("run-2")
        self.store.create_or_get_checkpoint(
            checkpoint_id="checkpoint-2",
            run_id="run-2",
            call_id="call-2",
            tool="iam.create_role",
            arguments=self.arguments,
            binding=self.binding,
            resource_name="test-role",
            resource_arn=None,
            query_start_time="2027-01-01T00:00:00+00:00",
            state_before=self.state_before,
        )
        with self.assertRaises(CloudTrailStoreError):
            self.store.prepare_anchor_claim(
                checkpoint_id="checkpoint-2",
                account_id=ACCOUNT,
                region=REGION,
                event_id=EVENT,
                event_sha256="1" * 64,
                request_id="request-1",
                call_event_sha256="4" * 64,
                result_event_sha256="5" * 64,
                anchor_record=make_claim(run_id="run-2", call_id="call-2"),
                receipt={"signature": "different"},
                result={"status": "verified_effect"},
            )

    def test_completion_is_idempotent_and_rejects_changed_proof(self):
        self.make_prepared_claim()
        proof = {
            "anchor_type": "s3_object_lock_compliance",
            "claim_sha256": "a" * 64,
        }
        result = {"status": "verified_effect", "external_anchor": proof}
        completed = self.store.complete_checkpoint(
            checkpoint_id="checkpoint-1",
            anchor_proof=proof,
            result=result,
        )
        self.assertEqual(completed["status"], "completed")
        alternate_receipt = {"scheme": "test-signed-receipt", "signature": "later-worker"}
        replayed_prepare = self.make_prepared_claim(receipt=alternate_receipt)
        self.assertEqual(replayed_prepare["status"], "completed")
        self.assertEqual(replayed_prepare["result"], result)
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
                anchor_proof=dict(proof, claim_sha256="b" * 64),
                result=result,
            )

    def test_database_permissions_are_restrictive(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)


class S3ObjectLockCloudTrailAnchorTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeS3ObjectLockClient()
        self.anchor = S3ObjectLockCloudTrailAnchor(
            self.client,
            bucket="ghostcap-anchor-test",
            namespace="test",
            retention_days=30,
        )
        self.record = make_claim()

    def test_claim_writes_two_compliance_locked_immutable_objects(self):
        proof = self.anchor.claim(self.record)
        self.assertEqual(proof["anchor_type"], "s3_object_lock_compliance")
        self.assertEqual(len(self.client.objects), 2)
        self.assertEqual(proof["event_object"]["object_lock_mode"], "COMPLIANCE")
        self.assertEqual(proof["call_object"]["object_lock_mode"], "COMPLIANCE")
        self.assertTrue(self.anchor.verify(self.record, proof))

    def test_s3_streaming_bodies_are_closed_after_claim_and_verification(self):
        proof = self.anchor.claim(self.record)
        self.assertTrue(self.anchor.verify(self.record, proof))
        self.assertGreater(len(self.client.body_streams), 0)
        self.assertTrue(all(stream.closed for stream in self.client.body_streams))

    def test_identical_claim_retry_is_idempotent(self):
        first = self.anchor.claim(self.record)
        second = self.anchor.claim(self.record)
        self.assertEqual(first["claim_sha256"], second["claim_sha256"])
        self.assertEqual(len(self.client.objects), 2)

    def test_identical_claim_retry_after_elapsed_time_uses_object_creation_time(self):
        first = self.anchor.claim(self.record)
        for item in self.client.objects.values():
            item["last_modified"] = datetime.now(timezone.utc) - timedelta(days=25)
            item["retain_until"] = item["last_modified"] + timedelta(days=30)
        second = self.anchor.claim(self.record)
        self.assertEqual(first["claim_sha256"], second["claim_sha256"])
        self.assertEqual(
            first["event_object"]["version_id"],
            second["event_object"]["version_id"],
        )
        self.assertTrue(self.anchor.verify(self.record, second))

    def test_active_but_too_short_retention_after_elapsed_time_fails_closed(self):
        first = self.anchor.claim(self.record)
        now = datetime.now(timezone.utc)
        for item in self.client.objects.values():
            item["last_modified"] = now - timedelta(days=25)
            item["retain_until"] = now + timedelta(days=1)
        self.assertTrue(
            all(item["retain_until"] > now for item in self.client.objects.values())
        )
        with self.assertRaisesRegex(
            CloudTrailAnchorError,
            "shorter than the configured minimum from object creation",
        ):
            self.anchor.claim(self.record)
        self.assertEqual(len(self.client.objects), 2)
        self.assertTrue(first["claim_sha256"])

    def test_same_event_cannot_be_claimed_by_another_run_or_call(self):
        self.anchor.claim(self.record)
        with self.assertRaises(CloudTrailAnchorConflict):
            self.anchor.claim(make_claim(run_id="another-run", call_id="another-call"))

    def test_same_run_call_cannot_be_bound_to_another_event(self):
        self.anchor.claim(self.record)
        with self.assertRaises(CloudTrailAnchorConflict):
            self.anchor.claim(make_claim(event_id="event-2", event_sha256="4" * 64))

    def test_partial_two_object_write_can_resume_idempotently(self):
        self.client.fail_after_first_put = True
        with self.assertRaises(CloudTrailAnchorError):
            self.anchor.claim(self.record)
        self.assertEqual(len(self.client.objects), 1)
        self.client.fail_after_first_put = False
        proof = self.anchor.claim(self.record)
        self.assertEqual(len(self.client.objects), 2)
        self.assertTrue(self.anchor.verify(self.record, proof))

    def test_tampered_object_body_fails_verification(self):
        proof = self.anchor.claim(self.record)
        self.client.tamper = True
        with self.assertRaises(CloudTrailAnchorConflict):
            self.anchor.verify(self.record, proof)

    def test_anchor_without_get_object_retention_metadata_fails_closed(self):
        self.client.omit_lock_metadata = True
        with self.assertRaises(CloudTrailAnchorError):
            self.anchor.claim(self.record)

    def test_anchor_without_compliance_retention_fails_closed(self):
        proof = self.anchor.claim(self.record)
        key = proof["event_object"]["key"]
        self.client.objects[("ghostcap-anchor-test", key)]["mode"] = "GOVERNANCE"
        with self.assertRaises(CloudTrailAnchorError):
            self.anchor.verify(self.record, proof)


    def test_shorter_than_configured_retention_fails_closed(self):
        self.client.clamp_retention_days = 1
        with self.assertRaises(CloudTrailAnchorError):
            self.anchor.claim(self.record)

    def test_modified_proof_version_metadata_fails_verification(self):
        proof = self.anchor.claim(self.record)
        proof["event_object"]["version_id"] = "substituted-version"
        with self.assertRaises(CloudTrailAnchorConflict):
            self.anchor.verify(self.record, proof)

    def test_modified_proof_last_modified_metadata_fails_verification(self):
        proof = self.anchor.claim(self.record)
        proof["event_object"]["last_modified"] = (
            datetime.now(timezone.utc) + timedelta(seconds=1)
        ).isoformat()
        with self.assertRaises(CloudTrailAnchorConflict):
            self.anchor.verify(self.record, proof)

    def test_run_finalization_claim_is_write_once_and_idempotently_verifiable(self):
        record = {
            "run_id": "run-final-close-1",
            "trace_sha256": "a" * 64,
            "trace_call_manifest_sha256": "b" * 64,
            "observer_id": "observer-1",
            "key_id": "key-1",
            "state_snapshot": {"cloudtrail_run": {"run_id": "run-final-close-1"}},
            "receipt": {"scheme": "test-run-finalization", "signature": "signed"},
        }
        proof = self.anchor.claim_run_finalization(record)
        self.assertEqual(proof["anchor_type"], "s3_object_lock_compliance_run_finalization")
        self.assertEqual(proof["run_object"]["object_lock_mode"], "COMPLIANCE")
        self.assertTrue(self.anchor.verify_run_finalization(record, proof))
        replay = self.anchor.claim_run_finalization(record)
        self.assertEqual(replay, proof)
        self.assertEqual(len(self.client.objects), 1)

    def test_run_finalization_claim_rejects_a_different_trace_for_same_run(self):
        record = {
            "run_id": "run-final-close-2",
            "trace_sha256": "a" * 64,
            "trace_call_manifest_sha256": "b" * 64,
            "observer_id": "observer-1",
            "key_id": "key-1",
            "state_snapshot": {"cloudtrail_run": {"run_id": "run-final-close-2"}},
            "receipt": {"scheme": "test-run-finalization", "signature": "signed"},
        }
        proof = self.anchor.claim_run_finalization(record)
        altered = dict(record, trace_sha256="c" * 64)
        with self.assertRaises(CloudTrailAnchorConflict):
            self.anchor.claim_run_finalization(altered)
        with self.assertRaises(CloudTrailAnchorError):
            self.anchor.verify_run_finalization(altered, proof)

    def test_expired_object_lock_retention_fails_closed(self):
        proof = self.anchor.claim(self.record)
        key = proof["event_object"]["key"]
        self.client.objects[("ghostcap-anchor-test", key)]["retain_until"] = (
            datetime.now(timezone.utc) - timedelta(days=1)
        )
        with self.assertRaises(CloudTrailAnchorError):
            self.anchor.verify(self.record, proof)


if __name__ == "__main__":
    unittest.main()
