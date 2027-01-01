# GHOSTCAP CloudTrail external claim anchor infrastructure

This Terraform module provisions a dedicated general-purpose S3 bucket for the immutable event and run/call claims used by the S3ObjectLockCloudTrailAnchor.

It configures:
- a DynamoDB on-demand shared control-plane table (PK/SK), point-in-time recovery, server-side encryption and deletion protection;
- an inline IAM policy on the supplied observer role, scoped to that DynamoDB table for checkpoint and rate-slot operations;
- S3 versioning and Object Lock;
- default COMPLIANCE retention;
- public-access blocking and server-side encryption;
- a bucket policy that denies object deletion and requires If-None-Match on uploads;
- access limited to the observer role for PutObject, GetObject, GetObjectRetention and PutObjectRetention under the configured prefix.

## Apply

Review the bucket name, AWS account/Region, IAM role and retention period before applying. COMPLIANCE retention is intentionally difficult to reverse; locked versions cannot be overwritten or deleted until their retention period expires.

~~~bash
cp terraform.tfvars.example terraform.tfvars
# Edit terraform.tfvars with your actual account, role, region and unique bucket name.
terraform init
terraform validate
terraform plan
terraform apply
~~~

Do not run terraform destroy as a cleanup shortcut. Object Lock may prevent deletion while retained objects exist. Keep Terraform state in a separately protected backend.

## Observer permissions

The bucket policy grants the dedicated observer role the exact S3 actions needed by the adapter. In particular, s3:GetObjectRetention is necessary because the adapter reads back and verifies the COMPLIANCE mode and retain-until date. Do not grant that role s3:DeleteObject, s3:DeleteObjectVersion, bucket administration or object-lock bypass permissions.

The AWS CloudTrail lookup identity and the signing key should remain separate from the agent/tool caller. The observer IAM role also needs cloudtrail:LookupEvents in the configured Region.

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

DynamoDB point-in-time recovery is enabled. The table is deletion-protected in AWS and Terraform has `prevent_destroy`; this is not a substitute for IAM separation, AWS account protection, or the external S3 Object Lock event/call claims. The observer role receives only DescribeTable, GetItem, PutItem, UpdateItem and Scan on this table. CloudTrail LookupEvents permission remains a separate read-only permission that must be granted in the configured account/Region.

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

## Runtime configuration

Pass the Terraform outputs to the observer deployment. Set S3ObjectLockCloudTrailAnchor.retention_days to exactly the same retention value as object_lock_retention_days, and use the same object_prefix as the prefix argument. The anchor implementation writes explicit per-object COMPLIANCE retention and conditional If-None-Match: * puts.

## Important limitations

- This is infrastructure-as-code only; neither the DynamoDB table nor S3 bucket has been applied to an AWS account in this repository workflow.
- The DynamoDB backend uses client UTC clocks for distributed rate reservations; observer hosts must be time-synchronized.
- The pending-anchor count currently uses a paginated table scan. Treat it as a low-frequency operational diagnostic, not a high-cardinality dashboard metric.
- The S3 anchor creates two immutable objects per claim, not one cross-object atomic transaction. A process failure between writes leaves a partial reservation; retrying the identical claim can finish it, while a different claim fails closed.
- External claims reserve only the exact account/Region/EventId and account/Region/run_id/call_id identities. This is claim-level rollback resistance, not a global monotonic manifest proving that an entire local database has never been restored.
- Evidence is considered verifiable only while both object versions are readable and their COMPLIANCE retention has not expired.
