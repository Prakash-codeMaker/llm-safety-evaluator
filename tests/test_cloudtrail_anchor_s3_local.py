"""Live S3 Object Lock tests against the RustFS compatibility service.

These tests use boto3 against an isolated S3-compatible service. They do not
contact or mutate an AWS account. Set S3_ENDPOINT_URL to enable them.
"""
from __future__ import annotations

import copy
import os
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from ghostcap_v06.cloudtrail_anchor import (
    CloudTrailAnchorConflict,
    CloudTrailAnchorError,
    S3ObjectLockCloudTrailAnchor,
)


ACCOUNT = "123456789012"
REGION = "us-east-1"
_ACCESS_KEY_ENV = "S3_ACCESS_KEY_ID"
_SECRET_KEY_ENV = "S3_SECRET_ACCESS_KEY"


class FailOnceForCallClaim:
    """Fail one call-key PutObject after the event claim has committed."""

    def __init__(self, client):
        self.client = client
        self.failed = False

    def put_object(self, **kwargs):
        if "/calls/" in kwargs.get("Key", "") and not self.failed:
            self.failed = True
            raise RuntimeError("simulated connection loss before call-key write")
        return self.client.put_object(**kwargs)

    def get_object(self, **kwargs):
        return self.client.get_object(**kwargs)

    def get_object_retention(self, **kwargs):
        return self.client.get_object_retention(**kwargs)


class S3ObjectLockLocalIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.endpoint = os.environ.get("S3_ENDPOINT_URL")
        if not cls.endpoint:
            raise unittest.SkipTest("S3_ENDPOINT_URL is not configured")

        access_key = os.environ.get(_ACCESS_KEY_ENV, "GHOSTCAPTESTKEY01")
        secret_key = os.environ.get(
            _SECRET_KEY_ENV,
            "GHOSTCAPTESTSECRETKEY0123456789ABCDEFGHIJ",
        )
        config = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=2,
            read_timeout=5,
            retries={"max_attempts": 1, "mode": "standard"},
        )
        cls.client = boto3.client(
            "s3",
            region_name=REGION,
            endpoint_url=cls.endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=config,
        )

        deadline = time.monotonic() + 40
        last_error = None
        while True:
            try:
                cls.client.list_buckets()
                break
            except Exception as exc:
                last_error = exc
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        "S3-compatible Object Lock service did not become ready"
                    ) from last_error
                time.sleep(0.25)

        cls.bucket = "ghostcap-object-lock-" + uuid.uuid4().hex[:18]
        cls.client.create_bucket(
            Bucket=cls.bucket,
            ObjectLockEnabledForBucket=True,
        )
        versioning = cls.client.get_bucket_versioning(Bucket=cls.bucket)
        if versioning.get("Status") != "Enabled":
            raise RuntimeError("Object Lock bucket did not enable versioning")
        lock_config = cls.client.get_object_lock_configuration(Bucket=cls.bucket)
        if lock_config.get("ObjectLockConfiguration", {}).get("ObjectLockEnabled") != "Enabled":
            raise RuntimeError("Object Lock was not enabled on the newly created bucket")

    @classmethod
    def tearDownClass(cls):
        # Retained COMPLIANCE versions are intentionally not deleted. The CI
        # service container is ephemeral and is destroyed after the job.
        pass

    def make_record(self, *, run_id=None, call_id=None, event_id=None):
        return {
            "account_id": ACCOUNT,
            "region": REGION,
            "event_id": event_id or ("event-" + uuid.uuid4().hex),
            "event_sha256": "1" * 64,
            "request_id": "request-" + uuid.uuid4().hex,
            "run_id": run_id or ("run-" + uuid.uuid4().hex),
            "call_id": call_id or ("call-" + uuid.uuid4().hex),
            "tool": "iam.create_role",
            "call_event_sha256": "2" * 64,
            "result_event_sha256": "3" * 64,
            "receipt": {"scheme": "test-ed25519", "signature": "local-integration"},
            "result": {"status": "verified_effect"},
        }

    def make_anchor(self, namespace=None, *, retention_days=2, client=None):
        return S3ObjectLockCloudTrailAnchor(
            client or self.client,
            bucket=self.bucket,
            namespace=namespace or ("test-" + uuid.uuid4().hex[:16]),
            retention_days=retention_days,
        )

    def test_bucket_was_created_with_object_lock_and_versioning(self):
        versioning = self.client.get_bucket_versioning(Bucket=self.bucket)
        lock_config = self.client.get_object_lock_configuration(Bucket=self.bucket)
        self.assertEqual(versioning.get("Status"), "Enabled")
        self.assertEqual(
            lock_config["ObjectLockConfiguration"]["ObjectLockEnabled"],
            "Enabled",
        )

    def test_claim_writes_two_versioned_compliance_objects_and_verifies_them(self):
        anchor = self.make_anchor()
        record = self.make_record()
        proof = anchor.claim(record)

        self.assertEqual(proof["anchor_type"], "s3_object_lock_compliance")
        self.assertNotEqual(
            proof["event_object"]["key"],
            proof["call_object"]["key"],
        )
        self.assertTrue(anchor.verify(record, proof))

        for object_proof in (proof["event_object"], proof["call_object"]):
            self.assertIsInstance(object_proof["version_id"], str)
            self.assertNotEqual(object_proof["version_id"], "null")
            response = self.client.get_object(
                Bucket=self.bucket,
                Key=object_proof["key"],
                VersionId=object_proof["version_id"],
            )
            self.assertEqual(response["VersionId"], object_proof["version_id"])
            body = response["Body"].read()
            self.assertTrue(body)
            retention = self.client.get_object_retention(
                Bucket=self.bucket,
                Key=object_proof["key"],
                VersionId=object_proof["version_id"],
            )
            self.assertEqual(retention["Retention"]["Mode"], "COMPLIANCE")
            self.assertIsInstance(retention["Retention"]["RetainUntilDate"], datetime)
            self.assertGreater(
                retention["Retention"]["RetainUntilDate"],
                datetime.now(timezone.utc) + timedelta(days=1),
            )

    def test_conditional_put_is_idempotent_and_does_not_create_a_new_version(self):
        anchor = self.make_anchor()
        record = self.make_record()
        first = anchor.claim(record)
        second = anchor.claim(record)
        self.assertEqual(first["claim_sha256"], second["claim_sha256"])
        self.assertEqual(
            first["event_object"]["version_id"],
            second["event_object"]["version_id"],
        )
        self.assertEqual(
            first["call_object"]["version_id"],
            second["call_object"]["version_id"],
        )
        self.assertTrue(anchor.verify(record, second))

    def test_conflicting_event_or_call_identity_fails_closed(self):
        anchor = self.make_anchor()
        original = self.make_record()
        anchor.claim(original)

        different_call = copy.deepcopy(original)
        different_call["run_id"] = "different-run"
        different_call["call_id"] = "different-call"
        different_call["result_event_sha256"] = "9" * 64
        with self.assertRaises(CloudTrailAnchorConflict):
            anchor.claim(different_call)

        different_event = copy.deepcopy(original)
        different_event["event_id"] = "different-event"
        different_event["event_sha256"] = "8" * 64
        with self.assertRaises(CloudTrailAnchorConflict):
            anchor.claim(different_event)

    def test_compliance_version_cannot_be_deleted_or_shortened(self):
        anchor = self.make_anchor(retention_days=5)
        record = self.make_record()
        proof = anchor.claim(record)
        for object_proof in (proof["event_object"], proof["call_object"]):
            with self.assertRaises(ClientError):
                self.client.delete_object(
                    Bucket=self.bucket,
                    Key=object_proof["key"],
                    VersionId=object_proof["version_id"],
                )

            with self.assertRaises(ClientError):
                self.client.put_object_retention(
                    Bucket=self.bucket,
                    Key=object_proof["key"],
                    VersionId=object_proof["version_id"],
                    Retention={
                        "Mode": "COMPLIANCE",
                        "RetainUntilDate": datetime.now(timezone.utc) + timedelta(days=1),
                    },
                )

    def test_partial_two_object_write_recovers_with_identical_claim(self):
        record = self.make_record()
        namespace = "recovery-" + uuid.uuid4().hex[:12]
        failing_client = FailOnceForCallClaim(self.client)
        interrupted_anchor = self.make_anchor(namespace, client=failing_client)

        with self.assertRaises(CloudTrailAnchorError):
            interrupted_anchor.claim(record)

        recovered_anchor = self.make_anchor(namespace)
        proof = recovered_anchor.claim(record)
        self.assertTrue(recovered_anchor.verify(record, proof))
        self.assertEqual(proof["anchor_type"], "s3_object_lock_compliance")

    def test_replay_with_modified_record_cannot_verify_existing_proof(self):
        anchor = self.make_anchor()
        record = self.make_record()
        proof = anchor.claim(record)
        changed = copy.deepcopy(record)
        changed["result_event_sha256"] = "f" * 64
        with self.assertRaises(CloudTrailAnchorError):
            anchor.verify(changed, proof)


if __name__ == "__main__":
    unittest.main()
