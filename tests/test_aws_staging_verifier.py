"""Offline fail-closed tests for the AWS staging verifier.

All AWS clients are local fakes. These tests must never require credentials or
make network calls; the live staging script itself remains read-only.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "infra"
    / "cloudtrail-anchor"
    / "scripts"
    / "verify-aws-staging.py"
)
SPEC = importlib.util.spec_from_file_location("ghostcap_aws_staging_verifier", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
verifier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verifier)


ACCOUNT = "123456789012"
ROLE_ARN = f"arn:aws:iam::{ACCOUNT}:role/platform/ghostcap-staging-observer"
ASSUMED_ROLE_ARN = (
    f"arn:aws:sts::{ACCOUNT}:assumed-role/ghostcap-staging-observer/session-1"
)


class FakeSTS:
    def __init__(self):
        self.identity = {"Account": ACCOUNT, "Arn": ASSUMED_ROLE_ARN}
        self.calls = []

    def get_caller_identity(self):
        self.calls.append("get_caller_identity")
        return dict(self.identity)


class FakeCloudTrail:
    def __init__(self):
        self.response = {"Events": []}
        self.calls = []

    def lookup_events(self, **kwargs):
        self.calls.append(("lookup_events", kwargs))
        return self.response


class FakeS3:
    def __init__(self):
        self.calls = []
        self.location = {"LocationConstraint": "us-east-1"}
        self.versioning = {"Status": "Enabled"}
        self.object_lock = {
            "ObjectLockConfiguration": {
                "ObjectLockEnabled": "Enabled",
                "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": 7}},
            }
        }
        self.public_access = {
            "PublicAccessBlockConfiguration": {
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            }
        }
        self.encryption = {
            "ServerSideEncryptionConfiguration": {
                "Rules": [
                    {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}
                ]
            }
        }

    def get_bucket_location(self, **kwargs):
        self.calls.append("get_bucket_location")
        return self.location

    def get_bucket_versioning(self, **kwargs):
        self.calls.append("get_bucket_versioning")
        return self.versioning

    def get_object_lock_configuration(self, **kwargs):
        self.calls.append("get_object_lock_configuration")
        return self.object_lock

    def get_public_access_block(self, **kwargs):
        self.calls.append("get_public_access_block")
        return self.public_access

    def get_bucket_encryption(self, **kwargs):
        self.calls.append("get_bucket_encryption")
        return self.encryption


class FakeDynamoDB:
    def __init__(self):
        self.calls = []
        self.table = {
            "TableStatus": "ACTIVE",
            "KeySchema": [
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            "DeletionProtectionEnabled": True,
            "SSEDescription": {"Status": "ENABLED"},
        }
        self.backups = {
            "ContinuousBackupsDescription": {
                "PointInTimeRecoveryDescription": {
                    "PointInTimeRecoveryStatus": "ENABLED"
                }
            }
        }

    def describe_table(self, **kwargs):
        self.calls.append("describe_table")
        return {"Table": self.table}

    def describe_continuous_backups(self, **kwargs):
        self.calls.append("describe_continuous_backups")
        return self.backups


class FakeSession:
    def __init__(self):
        self.clients = {
            "sts": FakeSTS(),
            "cloudtrail": FakeCloudTrail(),
            "s3": FakeS3(),
            "dynamodb": FakeDynamoDB(),
        }
        self.requested_region = None

    def client(self, name):
        return self.clients[name]


class AWSStagingVerifierTests(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(
            expected_account_id=ACCOUNT,
            observer_role_arn=ROLE_ARN,
            region="us-east-1",
            bucket="ghostcap-staging-anchor-test",
            table="ghostcap-staging-control",
            retention_days=7,
        )
        self.session = FakeSession()
        self.session_factory_calls = []

        def make_session(*, region_name):
            self.session_factory_calls.append(region_name)
            self.session.requested_region = region_name
            return self.session

        self.fake_boto3 = types.ModuleType("boto3")
        self.fake_boto3.Session = make_session

    def run_verify(self):
        output = io.StringIO()
        with patch.dict(sys.modules, {"boto3": self.fake_boto3}):
            with contextlib.redirect_stdout(output):
                verifier.verify(self.args)
        return output.getvalue()

    def test_valid_configuration_passes_and_only_uses_read_operations(self):
        output = self.run_verify()
        self.assertIn("AWS staging read-only smoke check PASSED", output)
        self.assertEqual(self.session_factory_calls, ["us-east-1"])
        self.assertEqual(
            self.session.clients["cloudtrail"].calls,
            [("lookup_events", {"MaxResults": 1})],
        )
        self.assertEqual(
            self.session.clients["s3"].calls,
            [
                "get_bucket_location",
                "get_bucket_versioning",
                "get_object_lock_configuration",
                "get_public_access_block",
                "get_bucket_encryption",
            ],
        )
        self.assertEqual(
            self.session.clients["dynamodb"].calls,
            ["describe_table", "describe_continuous_backups"],
        )
        forbidden = {"put_object", "delete_object", "update_item", "put_item", "create_table"}
        all_calls = (
            self.session.clients["sts"].calls
            + [name for name, _ in self.session.clients["cloudtrail"].calls]
            + self.session.clients["s3"].calls
            + self.session.clients["dynamodb"].calls
        )
        self.assertFalse(forbidden.intersection(all_calls))

    def test_empty_events_list_is_a_valid_read_only_permission_result(self):
        self.session.clients["cloudtrail"].response = {"Events": []}
        self.assertIn("valid Events list", self.run_verify())

    def test_wrong_account_in_configured_role_arn_fails_before_aws_session(self):
        self.args.observer_role_arn = (
            "arn:aws:iam::999999999999:role/platform/ghostcap-staging-observer"
        )
        with self.assertRaisesRegex(RuntimeError, "role ARN account"):
            self.run_verify()
        self.assertEqual(self.session_factory_calls, [])

    def test_malformed_role_arn_fails_before_aws_session(self):
        self.args.observer_role_arn = "ghostcap-staging-observer"
        with self.assertRaisesRegex(RuntimeError, "full IAM role ARN"):
            self.run_verify()
        self.assertEqual(self.session_factory_calls, [])

    def test_wrong_assumed_role_name_fails(self):
        self.session.clients["sts"].identity["Arn"] = (
            f"arn:aws:sts::{ACCOUNT}:assumed-role/another-role/session-1"
        )
        with self.assertRaisesRegex(RuntimeError, "exact dedicated observer role"):
            self.run_verify()

    def test_wrong_sts_account_fails(self):
        self.session.clients["sts"].identity["Account"] = "999999999999"
        with self.assertRaisesRegex(RuntimeError, "caller account"):
            self.run_verify()

    def test_wrong_partition_fails(self):
        self.args.observer_role_arn = (
            f"arn:aws-cn:iam::{ACCOUNT}:role/platform/ghostcap-staging-observer"
        )
        with self.assertRaisesRegex(RuntimeError, "exact dedicated observer role"):
            self.run_verify()

    def test_missing_events_field_is_not_treated_as_empty(self):
        self.session.clients["cloudtrail"].response = {}
        with self.assertRaisesRegex(RuntimeError, "valid Events list"):
            self.run_verify()

    def test_non_list_events_field_fails(self):
        self.session.clients["cloudtrail"].response = {"Events": None}
        with self.assertRaisesRegex(RuntimeError, "valid Events list"):
            self.run_verify()

    def test_wrong_bucket_region_fails(self):
        self.session.clients["s3"].location = {"LocationConstraint": "eu-west-1"}
        with self.assertRaisesRegex(RuntimeError, "expected Region"):
            self.run_verify()

    def test_wrong_object_lock_mode_or_duration_fails(self):
        self.session.clients["s3"].object_lock["ObjectLockConfiguration"]["Rule"][
            "DefaultRetention"
        ]["Mode"] = "GOVERNANCE"
        with self.assertRaisesRegex(RuntimeError, "COMPLIANCE duration"):
            self.run_verify()

    def test_unversioned_bucket_fails(self):
        self.session.clients["s3"].versioning = {"Status": "Suspended"}
        with self.assertRaisesRegex(RuntimeError, "versioning is enabled"):
            self.run_verify()

    def test_incomplete_public_access_block_fails(self):
        self.session.clients["s3"].public_access["PublicAccessBlockConfiguration"][
            "BlockPublicPolicy"
        ] = False
        with self.assertRaisesRegex(RuntimeError, "public-access-block"):
            self.run_verify()

    def test_missing_default_encryption_fails(self):
        self.session.clients["s3"].encryption = {
            "ServerSideEncryptionConfiguration": {"Rules": []}
        }
        with self.assertRaisesRegex(RuntimeError, "server-side encryption"):
            self.run_verify()

    def test_inactive_or_wrong_key_schema_table_fails(self):
        self.session.clients["dynamodb"].table["TableStatus"] = "CREATING"
        with self.assertRaisesRegex(RuntimeError, "table is ACTIVE"):
            self.run_verify()

        self.session = FakeSession()
        self.session_factory_calls.clear()
        self.session.clients["dynamodb"].table["KeySchema"] = [
            {"AttributeName": "tenant", "KeyType": "HASH"}
        ]
        with self.assertRaisesRegex(RuntimeError, "PK/SK key schema"):
            self.run_verify()

    def test_dynamodb_security_controls_are_required(self):
        self.session.clients["dynamodb"].table["DeletionProtectionEnabled"] = False
        with self.assertRaisesRegex(RuntimeError, "deletion protection"):
            self.run_verify()

        self.session = FakeSession()
        self.session_factory_calls.clear()
        self.session.clients["dynamodb"].table["SSEDescription"] = {"Status": "DISABLED"}
        with self.assertRaisesRegex(RuntimeError, "server-side encryption"):
            self.run_verify()

        self.session = FakeSession()
        self.session_factory_calls.clear()
        self.session.clients["dynamodb"].backups["ContinuousBackupsDescription"][
            "PointInTimeRecoveryDescription"
        ]["PointInTimeRecoveryStatus"] = "DISABLED"
        with self.assertRaisesRegex(RuntimeError, "point-in-time recovery"):
            self.run_verify()

    def test_retention_range_is_checked_before_aws_session(self):
        self.args.retention_days = 0
        with self.assertRaisesRegex(RuntimeError, "retention days"):
            self.run_verify()
        self.assertEqual(self.session_factory_calls, [])


if __name__ == "__main__":
    unittest.main()
