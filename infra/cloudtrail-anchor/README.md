# GHOSTCAP CloudTrail external claim anchor infrastructure

This Terraform module provisions a dedicated general-purpose S3 bucket for the immutable event and run/call claims used by the S3ObjectLockCloudTrailAnchor.

It configures:
- a DynamoDB on-demand shared control-plane table (PK/SK), point-in-time recovery, server-side encryption and deletion protection;
- an inline IAM policy on the supplied observer role, scoped to that DynamoDB table for checkpoint, rate-slot and single-item atomic observer-ledger closure operations;
- S3 versioning and Object Lock;
- default COMPLIANCE retention;
- public-access blocking and server-side encryption;
- a bucket policy that denies object deletion and requires If-None-Match on uploads;
- access limited to the observer role for PutObject, GetObject, GetObjectRetention and PutObjectRetention under the configured prefix.

## AWS staging deployment

Use [AWS_STAGING.md](AWS_STAGING.md) for the guarded non-production deployment procedure. It requires an assumed-role deployer, a separate observer role, a protected/versioned S3 state backend, an explicit account/Region match and a saved plan review. The preflight never runs `terraform apply`. Do not use an unreviewed or local-state apply path.

The S3 Object Lock anchor is intentionally difficult to reverse: COMPLIANCE-retained versions cannot be deleted or have retention shortened before expiry. Begin staging with a short approved retention (for example, 7 days), not the 3,650-day default.


## Observer permissions

The observer IAM policy also grants only the read-only bucket-configuration calls used by the staging verifier: `s3:GetBucketLocation`, `s3:GetBucketVersioning`, `s3:GetBucketObjectLockConfiguration`, `s3:GetBucketPublicAccessBlock`, and `s3:GetEncryptionConfiguration`, scoped to the anchor bucket ARN. These are not bucket-administration permissions. The bucket policy grants the dedicated observer role the exact S3 actions needed by the adapter. In particular, s3:GetObjectRetention is necessary because the adapter reads back and verifies the COMPLIANCE mode and retain-until date. Do not grant that role s3:DeleteObject, s3:DeleteObjectVersion, bucket administration or object-lock bypass permissions.

The AWS CloudTrail lookup identity and the signing key should remain separate from the agent/tool caller. The Terraform-managed observer policy grants only the read-only cloudtrail:LookupEvents action; AWS requires Resource = "*" for this action because it has no resource type.

The shared DynamoDB observer-ledger close uses strongly consistent `Query` and conditional `UpdateItem` operations. The policy includes `dynamodb:Query`, `GetItem`, `PutItem`, and `UpdateItem`. The read-only staging verifier also checks PITR, so `dynamodb:DescribeContinuousBackups` is granted on the same table. New-call admission atomically adds the call ID to the run META item's bounded `admitted_call_ids` String Set and a matching `call_id|identity_sha256` token to `admitted_call_identity_tokens`, while requiring `status = active`. The digest binds the canonical tool name, arguments, trusted binding and resource identity. Closure conditionally updates that same META item to `closing`, then verifies both admission sets against the strongly consistent checkpoint partition. A pre-admitted call can recover after that fence only with the same identity digest. The two sets are bounded to 800 calls; no separate transaction or ConditionCheck IAM action is needed.

## Optional source-trail digest verification permissions

Set the optional `cloudtrail_digest_source` object in `terraform.tfvars` to enable the bounded signed-digest verifier. It identifies one non-organization, single-Region trail and its existing S3 log bucket. Terraform then adds only:
- `cloudtrail:DescribeTrails` and `cloudtrail:ListPublicKeys` for the configured Region (these actions do not support resource-level scoping in the AWS Service Authorization Reference);
- `cloudtrail:GetEventSelectors` and `cloudtrail:GetTrailStatus` on the exact configured trail ARN;
- `s3:ListBucket` constrained to that trail's CloudTrail and CloudTrail-Digest prefixes;
- `s3:GetObject` on those same two prefixes.

An optional `kms_key_arn` adds `kms:Decrypt` scoped to that key and constrained to S3 use in the trail Region. The module does not create or modify the source trail or its source bucket. For cross-account source buckets, the bucket policy must also authorize the observer role. The observer needs no source-bucket write, delete, Object Lock bypass or trail-management permissions.

The `s3_bucket_region` field defaults to the trail Region and can be set when the existing source bucket is in another Region. For SSE-KMS, the optional key ARN must be in the source bucket Region; cross-account bucket and key policies must separately authorize the observer role.

Example:

~~~hcl
cloudtrail_digest_source = {
  trail_arn        = "arn:aws:cloudtrail:us-east-1:123456789012:trail/ghostcap-staging-trail"
  account_id       = "123456789012"
  region           = "us-east-1"
  bucket_arn       = "arn:aws:s3:::your-cloudtrail-source-bucket"
  s3_bucket_region = "us-east-1"
  object_prefix    = "audit"
  # kms_key_arn = "arn:aws:kms:us-east-1:123456789012:key/00000000-0000-0000-0000-000000000000"
}
~~~

The digest verifier only checks delivered-log integrity for a bounded delivery-time interval. It does not establish event completeness, finalization of a GHOSTCAP run or negative-effect proof. Backfill digest chains and advanced event selectors are currently unsupported and fail closed.

## Shared multi-host control plane

The DynamoDB table is the shared checkpoint and rate-reservation backend for multi-host CloudTrail observers. It uses conditional writes for run/call checkpoints and event claims, plus conditional `UpdateItem` reservations for account/Region lookup slots. Its primary key schema is exactly `PK` (String) and `SK` (String).

Install the existing `cloudtrail-observer` extra (which includes boto3), then construct the backend from the table resource:

~~~python
import boto3
from ghostcap_v06 import DynamoDBCloudTrailEvidenceStore

dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
store = DynamoDBCloudTrailEvidenceStore(
    dynamodb.Table("ghostcap-cloudtrail-control")
)
~~~

Pass this `store` to `CloudTrailManagementEventObserverAdapter` in place of `SQLiteCloudTrailEvidenceStore`. All observer hosts must use the same table and keep their clocks synchronized with NTP/chrony. The default adapter pacing is 0.5 seconds per request; the DynamoDB backend adds a default 0.1-second safety margin and reserves at 0.6-second intervals. Reservations use client-supplied UTC timestamps, so keep pairwise host clock skew below the configured margin. For deployments requiring strict time authority under arbitrary host clock failures, use a server-side rate-limiter service instead.

DynamoDB point-in-time recovery is enabled. The table is deletion-protected in AWS and Terraform has `prevent_destroy`; this is not a substitute for IAM separation, AWS account protection, or the external S3 Object Lock event/call claims. The observer role receives only DescribeTable, GetItem, PutItem, UpdateItem, Scan and Query on this table. CloudTrail LookupEvents permission remains a separate read-only permission that must be granted in the configured account/Region.

## DynamoDB Local integration testing

The repository CI runs the shared control-plane integration tests against the official Amazon DynamoDB Local Docker image using boto3. This exercises the real DynamoDB HTTP API locally and does not require an AWS account or billable AWS resources.

To reproduce the integration suite:

~~~bash
docker run --rm -p 8000:8000 amazon/dynamodb-local

# In a second terminal:
export DYNAMODB_ENDPOINT_URL=http://localhost:8000
export AWS_ACCESS_KEY_ID=LOCALTESTING123
export AWS_SECRET_ACCESS_KEY=LOCALTESTING123
export AWS_DEFAULT_REGION=us-east-1
python -m unittest discover -s tests -p 'test_cloudtrail_dynamodb_local.py' -v
~~~

The six integration tests cover conditional checkpoints, competing client claims, exact-retry recovery after a real event reservation, shared rate reservations and a full CloudTrail-to-DynamoDB-to-S3-claim flow. The final flow uses DynamoDB Local but a fake S3 Object Lock client; it does not test S3, AWS IAM or real AWS account behavior. DynamoDB Local is an API-compatible local implementation for development and testing, not a substitute for staging against the managed AWS service.

## S3 Object Lock integration testing with RustFS

CI also runs the exact S3 anchor against the official rustfs/rustfs:1.0.3 image using boto3 and SigV4. The suite creates an Object-Lock-enabled bucket for the test process and verifies versioned COMPLIANCE objects, conditional idempotent writes, explicit GetObjectRetention readback, refusal to delete retained versions or shorten retention, conflicting claim rejection and recovery after a partial two-object write.

Run it locally with a disposable container:

~~~bash
docker run --rm -p 9000:9000 \
  -e RUSTFS_VOLUMES=/data \
  -e RUSTFS_ADDRESS=0.0.0.0:9000 \
  -e RUSTFS_CONSOLE_ENABLE=false \
  -e RUSTFS_ACCESS_KEY=GHOSTCAPTESTKEY01 \
  -e RUSTFS_SECRET_KEY=GHOSTCAPTESTSECRETKEY0123456789ABCDEFGHIJ \
  rustfs/rustfs:1.0.3

# In a second terminal:
export S3_ENDPOINT_URL=http://localhost:9000
export S3_ACCESS_KEY_ID=GHOSTCAPTESTKEY01
export S3_SECRET_ACCESS_KEY=GHOSTCAPTESTSECRETKEY0123456789ABCDEFGHIJ
export AWS_DEFAULT_REGION=us-east-1
python -m unittest discover -s tests -p 'test_cloudtrail_anchor_s3_local.py' -v
~~~

The tests deliberately leave COMPLIANCE-retained versions behind, so use the disposable service container and not a persistent bucket. RustFS is an S3-compatible integration service, not Amazon S3. The test does not prove AWS IAM/bucket-policy behavior or managed S3 durability. The CI image is pinned to 1.0.3; that release includes the 1.0.2 server code, which is patched for the documented 1.0.0 force-delete issue.

## Runtime configuration

Pass the Terraform outputs to the observer deployment. Set S3ObjectLockCloudTrailAnchor.retention_days to exactly the same retention value as object_lock_retention_days, and use the same object_prefix as the prefix argument. The anchor implementation writes explicit per-object COMPLIANCE retention and conditional If-None-Match: * puts.

## Important limitations

- This is infrastructure-as-code only; neither the DynamoDB table nor S3 bucket has been applied to an AWS account in this repository workflow.
- The DynamoDB backend uses client UTC clocks for distributed rate reservations; observer hosts must be time-synchronized.
- The pending-anchor count currently uses a paginated table scan. Treat it as a low-frequency operational diagnostic, not a high-cardinality dashboard metric.
- The S3 anchor creates two immutable objects per claim, not one cross-object atomic transaction. A process failure between writes leaves a partial reservation; retrying the identical claim can finish it, while a different claim fails closed.
- External claims reserve only the exact account/Region/EventId and account/Region/run_id/call_id identities. This is claim-level rollback resistance, not a global monotonic manifest proving that an entire local database has never been restored.
- Evidence is considered verifiable only while both object versions are readable and their COMPLIANCE retention has not expired.
