"""Tests for durable CloudTrail SQLite state and S3 Object Lock claims."""
from __future__ import annotations

import copy
import io
import tempfile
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
            "version_id": f"v{self.put_count}",
            "etag": '"fake-etag-" + str(self.put_count) + '"',
        }
        return {"VersionId": f"v{self.put_count}"}

    def get_object(self, *, Bucket, Key):
        item = self.objects.get((Bucket, Key))
        if item is None:
            raise RuntimeError("NoSuchKey")
        body = item["body"] + (b"tampered" if self.tamper else b"")
        response = {
            "Body": io.BytesIO(body),
            "VersionId": item["version_id"],
            "ETag": item["etag"],
            "ObjectLockMode": item["mode"],
            "ObjectLockRetainUntilDate": item["retain_until"],
        }
        if self.omit_lock_metadata:
            response.pop("ObjectLockMode")
        return response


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
        with self.assertRaises(CloudTrailStoreError):
            self.make_prepared_claim(event_sha256="9" * 64)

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

    def test_identical_claim_retry_is_idempotent(self):
        first = self.anchor.claim(self.record)
        second = self.anchor.claim(self.record)
        self.assertEqual(first["claim_sha256"], second["claim_sha256"])
        self.assertEqual(len(self.client.objects), 2)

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
