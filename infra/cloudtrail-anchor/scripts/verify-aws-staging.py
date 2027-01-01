#!/usr/bin/env python3
"""Read-only verification of an already-applied GHOSTCAP AWS staging stack.

This check confirms AWS-managed service configuration and the observer's
CloudTrail LookupEvents permission. It does not write S3 objects or DynamoDB
items and does not prove that S3 claim writes/retention read-back succeed.
"""
from __future__ import annotations

import argparse
import re
import sys
from typing import Any


_IAM_ROLE_ARN = re.compile(
    r"^arn:(?P<partition>aws(?:-[a-z0-9-]+)?):iam::"
    r"(?P<account>[0-9]{12}):role/(?P<path>[A-Za-z0-9+=,.@_/-]+)$"
)
_ASSUMED_ROLE_ARN = re.compile(
    r"^arn:(?P<partition>aws(?:-[a-z0-9-]+)?):sts::"
    r"(?P<account>[0-9]{12}):assumed-role/(?P<role_name>[^/]+)/(?P<session>[^/]+)$"
)


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)
    print(f"PASS {message}")


def _expected_role_identity(observer_role_arn: str, expected_account_id: str) -> tuple[str, str]:
    """Parse the full IAM role ARN and bind both its partition and account."""
    if not isinstance(expected_account_id, str) or not re.fullmatch(r"[0-9]{12}", expected_account_id):
        raise RuntimeError("expected account ID must be exactly 12 digits")
    if not isinstance(observer_role_arn, str):
        raise RuntimeError("observer role ARN must be a string")
    match = _IAM_ROLE_ARN.fullmatch(observer_role_arn)
    if match is None:
        raise RuntimeError("observer role ARN must be a full IAM role ARN")
    if match.group("account") != expected_account_id:
        raise RuntimeError("observer role ARN account does not match the expected staging account")
    role_name = match.group("path").rsplit("/", 1)[-1]
    if not role_name:
        raise RuntimeError("observer role ARN must include a role name")
    return match.group("partition"), role_name


def _bucket_region(s3: Any, bucket: str) -> str:
    value = s3.get_bucket_location(Bucket=bucket).get("LocationConstraint")
    return value or "us-east-1"


def verify(args: argparse.Namespace) -> None:
    expected_partition, expected_role_name = _expected_role_identity(
        args.observer_role_arn,
        args.expected_account_id,
    )
    if not 1 <= args.retention_days <= 36500:
        raise RuntimeError("retention days must be between 1 and 36500")

    try:
        import boto3
    except ImportError as exc:  # pragma: no cover - depends on local extra installation
        raise RuntimeError('Install GHOSTCAP with: pip install -e ".[cloudtrail-observer]"') from exc

    session = boto3.Session(region_name=args.region)
    sts = session.client("sts")
    identity = sts.get_caller_identity()
    _check(identity.get("Account") == args.expected_account_id, "caller account matches the expected staging account")
    assumed_role = _ASSUMED_ROLE_ARN.fullmatch(identity.get("Arn", ""))
    _check(
        assumed_role is not None
        and assumed_role.group("partition") == expected_partition
        and assumed_role.group("account") == args.expected_account_id
        and assumed_role.group("role_name") == expected_role_name,
        "caller is an assumed session of the exact dedicated observer role",
    )

    cloudtrail = session.client("cloudtrail")
    # This is a real, read-only managed-service permission check. Event History
    # may legitimately return zero events in a quiet staging account. A missing
    # Events field is not treated as an empty result because that is malformed.
    lookup = cloudtrail.lookup_events(MaxResults=1)
    _check(
        isinstance(lookup, dict) and "Events" in lookup and isinstance(lookup["Events"], list),
        "CloudTrail LookupEvents is authorized and returned a valid Events list",
    )

    s3 = session.client("s3")
    _check(_bucket_region(s3, args.bucket) == args.region, "anchor bucket is in the expected Region")
    versioning = s3.get_bucket_versioning(Bucket=args.bucket)
    _check(versioning.get("Status") == "Enabled", "S3 bucket versioning is enabled")
    lock_cfg = s3.get_object_lock_configuration(Bucket=args.bucket).get("ObjectLockConfiguration", {})
    _check(lock_cfg.get("ObjectLockEnabled") == "Enabled", "S3 Object Lock is enabled")
    default_retention = lock_cfg.get("Rule", {}).get("DefaultRetention", {})
    _check(
        default_retention.get("Mode") == "COMPLIANCE"
        and default_retention.get("Days") == args.retention_days,
        "S3 default retention matches the expected COMPLIANCE duration",
    )
    public = s3.get_public_access_block(Bucket=args.bucket).get("PublicAccessBlockConfiguration", {})
    _check(
        all(public.get(k) is True for k in (
            "BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"
        )),
        "all four S3 public-access-block settings are enabled",
    )
    encryption = s3.get_bucket_encryption(Bucket=args.bucket).get("ServerSideEncryptionConfiguration", {})
    algorithms = {
        rule.get("ApplyServerSideEncryptionByDefault", {}).get("SSEAlgorithm")
        for rule in encryption.get("Rules", [])
    }
    _check(bool(algorithms.intersection({"AES256", "aws:kms"})), "S3 default server-side encryption is enabled")

    dynamodb = session.client("dynamodb")
    table = dynamodb.describe_table(TableName=args.table).get("Table", {})
    _check(table.get("TableStatus") == "ACTIVE", "DynamoDB control-plane table is ACTIVE")
    key_schema = {(entry.get("AttributeName"), entry.get("KeyType")) for entry in table.get("KeySchema", [])}
    _check(key_schema == {("PK", "HASH"), ("SK", "RANGE")}, "DynamoDB table has the required PK/SK key schema")
    _check(table.get("DeletionProtectionEnabled") is True, "DynamoDB deletion protection is enabled")
    sse_status = table.get("SSEDescription", {}).get("Status")
    _check(sse_status == "ENABLED", "DynamoDB server-side encryption is enabled")
    backups = dynamodb.describe_continuous_backups(TableName=args.table)
    pitr = backups.get("ContinuousBackupsDescription", {}).get("PointInTimeRecoveryDescription", {})
    _check(pitr.get("PointInTimeRecoveryStatus") == "ENABLED", "DynamoDB point-in-time recovery is enabled")

    print("\\nAWS staging read-only smoke check PASSED.")
    print("No S3 objects or DynamoDB items were written. Run the separate controlled anchor-write and multi-host contention tests before calling the AWS pilot complete.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-account-id", required=True)
    parser.add_argument("--observer-role-arn", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--table", required=True)
    parser.add_argument("--retention-days", required=True, type=int)
    args = parser.parse_args()
    if len(args.expected_account_id) != 12 or not args.expected_account_id.isdigit():
        parser.error("--expected-account-id must be exactly 12 digits")
    if not 1 <= args.retention_days <= 36500:
        parser.error("--retention-days must be between 1 and 36500")
    try:
        verify(args)
    except Exception as exc:  # preserve a concise, actionable CLI failure
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
