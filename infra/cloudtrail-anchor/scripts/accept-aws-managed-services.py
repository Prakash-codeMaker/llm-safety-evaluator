#!/usr/bin/env python3
"""Opt-in live acceptance checks for GHOSTCAP's managed AWS anchor services.

This script intentionally creates durable test artifacts:
- two S3 Object Lock COMPLIANCE objects, which cannot be deleted before their
  configured retention expires; and
- one synthetic DynamoDB rate-slot item, which is retained in the control table.

Run only in a dedicated non-production account after reviewing AWS_STAGING.md.
The read-only staging verifier runs first. No resource provisioning or cleanup
is attempted by this script.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re

import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any


_SYNTHETIC_RATE_ACCOUNT = "000000000001"
_RATE_CLOCK_SKEW_MARGIN = 0.15


def rate_slots_are_serialized(
    reserved_times: list[float],
    *,
    minimum_gap_seconds: float,
) -> bool:
    """Check local observations of reservations from the shared DynamoDB item."""
    if len(reserved_times) < 2 or any(
        not isinstance(value, (int, float)) for value in reserved_times
    ):
        return False
    ordered = sorted(float(value) for value in reserved_times)
    return all(
        right - left >= minimum_gap_seconds
        for left, right in zip(ordered, ordered[1:])
    )


def _run_read_only_verifier(args: argparse.Namespace) -> None:
    verifier = Path(__file__).with_name("verify-aws-staging.py")
    command = [
        sys.executable,
        str(verifier),
        "--expected-account-id",
        args.expected_account_id,
        "--observer-role-arn",
        args.observer_role_arn,
        "--region",
        args.region,
        "--bucket",
        args.bucket,
        "--table",
        args.table,
        "--retention-days",
        str(args.retention_days),
    ]
    completed = subprocess.run(command, check=False)
    if completed.returncode != 0:
        raise RuntimeError("read-only AWS staging verifier failed; no acceptance writes were attempted")


def _accept_s3_claims(args: argparse.Namespace, session: Any, account_id: str) -> dict[str, Any]:
    from ghostcap_v06 import CloudTrailAnchorConflict, S3ObjectLockCloudTrailAnchor

    client = session.client("s3")
    anchor = S3ObjectLockCloudTrailAnchor(
        client,
        bucket=args.bucket,
        namespace=args.namespace,
        retention_days=args.retention_days,
    )
    run_id = f"aws-acceptance-{uuid.uuid4().hex}"
    call_id = f"call-{uuid.uuid4().hex}"
    event_id = f"event-{uuid.uuid4().hex}"
    event_sha = hashlib.sha256(f"event:{event_id}".encode()).hexdigest()
    call_sha = hashlib.sha256(f"call:{call_id}".encode()).hexdigest()
    result_sha = hashlib.sha256(f"result:{call_id}".encode()).hexdigest()
    request_id = f"gca-{uuid.uuid4().hex}"

    record = {
        "account_id": account_id,
        "region": args.region,
        "event_id": event_id,
        "event_sha256": event_sha,
        "request_id": request_id,
        "run_id": run_id,
        "call_id": call_id,
        "tool": "ghostcap.aws.managed_service_acceptance",
        "call_event_sha256": call_sha,
        "result_event_sha256": result_sha,
        "receipt": {
            "scheme": "ghostcap-staging-acceptance-record-v1",
            "run_id": run_id,
            "call_id": call_id,
            "tool": "ghostcap.aws.managed_service_acceptance",
            "request_id": request_id,
        },
        "acceptance_test": True,
    }

    first = anchor.claim(record)
    anchor.verify(record, first)
    retry = anchor.claim(record)
    anchor.verify(record, retry)

    if first != retry:
        raise RuntimeError("identical S3 claim retry did not converge on the same immutable versions")

    conflict = dict(record)
    conflict["event_sha256"] = hashlib.sha256(b"deliberately-conflicting-acceptance-record").hexdigest()
    try:
        anchor.claim(conflict)
    except CloudTrailAnchorConflict:
        conflict_rejected = True
    else:
        raise RuntimeError("S3 anchor accepted a conflicting claim for an already-reserved event key")

    return {
        "status": "passed",
        "namespace": args.namespace,
        "event_object_key": first["event_object"]["key"],
        "event_object_version_id": first["event_object"]["version_id"],
        "call_object_key": first["call_object"]["key"],
        "call_object_version_id": first["call_object"]["version_id"],
        "object_lock_mode": first["event_object"]["object_lock_mode"],
        "retain_until": first["event_object"]["retain_until"],
        "identical_retry_converged": True,
        "conflicting_claim_rejected": conflict_rejected,
        "persistent_artifacts": "two COMPLIANCE-retained S3 objects; no delete attempted",
    }


def _accept_dynamodb_contention(args: argparse.Namespace) -> dict[str, Any]:
    import boto3

    from ghostcap_v06 import DynamoDBCloudTrailEvidenceStore

    def reserve_slot(_: int) -> float:
        # Use a separate boto3 Session/Resource per worker. The synthetic
        # account partition isolates this test from real account rate slots.
        session = boto3.Session(region_name=args.region)
        table = session.resource("dynamodb").Table(args.table)
        store = DynamoDBCloudTrailEvidenceStore(
            table,
            rate_limit_wait_seconds=max(15.0, args.workers * 0.5),
            rate_limit_clock_skew_margin_seconds=_RATE_CLOCK_SKEW_MARGIN,
        )
        with store.lookup_rate_slot(
            account_id=args.rate_test_account_id,
            region=args.region,
            min_interval_seconds=0,
        ) as reserved_at:
            return float(reserved_at)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        reserved = list(pool.map(reserve_slot, range(args.workers)))

    passed = rate_slots_are_serialized(
        reserved,
        minimum_gap_seconds=_RATE_CLOCK_SKEW_MARGIN - 0.02,
    )
    if not passed:
        raise RuntimeError(
            "DynamoDB shared rate-slot reservations overlapped or were closer "
            "than the configured clock-skew margin"
        )
    return {
        "status": "passed",
        "workers": args.workers,
        "synthetic_rate_test_account_id": args.rate_test_account_id,
        "minimum_observed_gap_seconds": round(
            min(b - a for a, b in zip(sorted(reserved), sorted(reserved)[1:])),
            4,
        ),
        "configured_clock_skew_margin_seconds": _RATE_CLOCK_SKEW_MARGIN,
        "reserved_at_epoch_seconds": sorted(reserved),
        "persistent_artifacts": "one synthetic DynamoDB rate-slot item; no delete attempted",
        "scope": "same-host concurrent workers; repeat simultaneously from separate NTP-synchronized hosts for multi-host acceptance",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-account-id", required=True)
    parser.add_argument("--observer-role-arn", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--table", required=True)
    parser.add_argument("--retention-days", required=True, type=int)
    parser.add_argument("--namespace", required=True, help="fresh 1-64 character S3 test namespace")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument(
        "--rate-test-account-id",
        default=_SYNTHETIC_RATE_ACCOUNT,
        help="synthetic 12-digit DynamoDB partition key; never used for AWS API calls",
    )
    parser.add_argument(
        "--acknowledge-persistent-test-artifacts",
        action="store_true",
        help="required: acknowledge two locked S3 objects and one DynamoDB item will remain",
    )
    args = parser.parse_args()

    if not args.acknowledge_persistent_test_artifacts:
        parser.error(
            "pass --acknowledge-persistent-test-artifacts only after accepting that "
            "the S3 objects cannot be deleted before retention expiry"
        )
    if not re.fullmatch(r"[0-9]{12}", args.expected_account_id):
        parser.error("--expected-account-id must be 12 digits")
    if not re.fullmatch(r"[0-9]{12}", args.rate_test_account_id):
        parser.error("--rate-test-account-id must be 12 digits")
    if args.rate_test_account_id == args.expected_account_id:
        parser.error("--rate-test-account-id must differ from the real AWS account ID")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", args.namespace):
        parser.error("--namespace must be 1-64 safe characters")
    if not 1 <= args.retention_days <= 30:
        parser.error("staging retention must be between 1 and 30 days")
    if not 2 <= args.workers <= 16:
        parser.error("--workers must be between 2 and 16")
    if not re.fullmatch(r"[a-z]{2}(?:-gov)?-[a-z]+-[0-9]", args.region):
        parser.error("--region is not a supported AWS Region identifier")

    try:
        _run_read_only_verifier(args)

        import boto3

        session = boto3.Session(region_name=args.region)
        identity = session.client("sts").get_caller_identity()
        if identity.get("Account") != args.expected_account_id:
            raise RuntimeError("AWS caller account changed after the read-only verifier")

        s3_result = _accept_s3_claims(args, session, args.expected_account_id)
        print(
            "S3 ACCEPTANCE PASSED; COMPLIANCE-retained objects remain at: "
            + s3_result["event_object_key"]
            + " and "
            + s3_result["call_object_key"],
            flush=True,
        )
        ddb_result = _accept_dynamodb_contention(args)
        report = {
            "status": "passed",
            "account_id": args.expected_account_id,
            "region": args.region,
            "bucket": args.bucket,
            "table": args.table,
            "s3_object_lock_claims": s3_result,
            "dynamodb_shared_rate_slots": ddb_result,
            "explicitly_not_tested": [
                "live CloudTrail write-event capture and delayed visibility",
                "effective IAM deny behavior for administrative/destructive actions",
                "separate-host contention (this invocation only tests same-host workers)",
                "full agent-run crash/restart across multiple persistence boundaries",
            ],
        }
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        print(f"FAIL {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
