# AWS CloudTrail observer runbook

Status: durable reference implementation and deployment procedure. This is not a completed AWS staging run or production deployment.

## What this connector does

The GHOSTCAP CloudTrail adapter verifies one configured AWS management event for one tool call and resource. It uses:
- CloudTrail Event History LookupEvents for the provider-side event;
- SQLite WAL with synchronous FULL for durable run and call checkpoints;
- an S3 Object Lock COMPLIANCE bucket for independent immutable event and call claims;
- an Ed25519 observer receipt whose public key must be pinned outside the agent process.

A verified result is returned only after both external S3 claims are written and read back. One object reserves the account/Region/EventId. The other reserves the account/Region/run_id/call_id. This prevents a previously claimed event from being rebound to another call and a previously claimed call from being rebound to another event, including after an older SQLite backup is restored.

The adapter is intentionally positive-only. No matching event, an API error, delayed event visibility, ambiguous matches, incomplete pagination or unavailable/unverifiable S3 claims returns UNKNOWN. It never treats an empty CloudTrail query as proof that no effect happened.

## Provider limits that matter

CloudTrail Event History:
- covers management events, not data events or a complete record of every AWS activity type;
- is limited to the last 90 days;
- returns events for one AWS account and one Region per lookup;
- accepts only one lookup attribute plus a time range;
- returns up to 50 events per page and uses NextToken for pagination;
- is rate-limited to two lookup requests per second per account and Region;
- may not yet show a recent event because CloudTrail event visibility is eventually consistent.

Official references:
- [LookupEvents API](https://docs.aws.amazon.com/awscloudtrail/latest/APIReference/API_LookupEvents.html)
- [Working with Event History and limitations](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/view-cloudtrail-events.html)
- [CloudTrail security best practices](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/best-practices-security.html)

For an ongoing record, data events, or records beyond 90 days, configure and independently validate a CloudTrail trail or event data store. This adapter does not validate the S3 CloudTrail log-file digest/signature chain.

## Provision the immutable S3 anchor

Use the Terraform module in infra/cloudtrail-anchor. It creates a dedicated versioned general-purpose S3 bucket, enables Object Lock, sets a default COMPLIANCE retention period, blocks public access, encrypts objects, denies object deletion and enforces conditional object writes.

~~~bash
cd infra/cloudtrail-anchor
cp terraform.tfvars.example terraform.tfvars
# Edit terraform.tfvars with the real bucket name, AWS Region and observer role ARN.
terraform init
terraform validate
terraform plan
terraform apply
~~~

Review the plan carefully. S3 Object Lock COMPLIANCE mode is deliberately difficult to reverse: a retained object version cannot be overwritten or deleted by users, including the AWS account root user, until its retention period expires. The Terraform module has not been applied to an AWS account by this repository workflow.

The observer must use a general-purpose S3 bucket with Object Lock and versioning enabled; directory buckets are not supported. Set the runtime retention_days to the Terraform object_lock_retention_days value. The Terraform default is 3650 days; choose a retention duration that meets your own legal, privacy and cost requirements before applying it.

The adapter performs conditional PutObject calls with If-None-Match: *. The bucket policy enforces conditional writes for the configured prefix, rather than relying only on the caller to behave correctly. Read:
- [S3 Object Lock and retention modes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html)
- [S3 conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)
- [Enforce conditional writes using bucket policies](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes-enforce.html)
- [PutObject API](https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html)

## IAM and credentials

Use a dedicated observer identity, separate from the agent/tool caller and from the identity that performs the mutation. Give it:
- cloudtrail:LookupEvents in the configured Region;
- s3:PutObject and s3:GetObject under the anchor prefix;
- s3:PutObjectRetention to set per-object COMPLIANCE retention;
- s3:GetObjectRetention so GetObject returns the lock mode and retain-until date that the adapter verifies.

Do not grant the observer s3:DeleteObject, s3:DeleteObjectVersion, bucket administration or Object Lock bypass permissions. The Terraform bucket policy is scoped to the configured prefix. The role must also have the required identity-side IAM permissions.

The S3 bucket policy requires If-None-Match on uploads for the anchor prefix. Do not configure lifecycle expiration rules or delete markers for this prefix. Keep S3 account administration separate from the runtime observer role.

Use the AWS SDK credential provider chain (for example, an attached workload role). Do not put AWS credentials in tool arguments, traces or agent-visible configuration. The observer signing key must also stay outside the agent process; use a separate KMS/HSM-backed signing service or a tightly controlled signer process.

## Install and configure the observer

Install the optional dependency:

~~~bash
python -m pip install -e ".[cloudtrail-observer]"
~~~

The boto3 extra is pinned to a version that includes the S3 conditional-write request field used by the anchor.

~~~python
import boto3

from ghostcap_v06 import (
    CloudTrailManagementEventObserverAdapter,
    CloudTrailToolBinding,
    SQLiteCloudTrailEvidenceStore,
    S3ObjectLockCloudTrailAnchor,
)

region = "us-east-1"
cloudtrail = boto3.client("cloudtrail", region_name=region)
s3 = boto3.client("s3", region_name=region)

store = SQLiteCloudTrailEvidenceStore(
    "/var/lib/ghostcap/cloudtrail-evidence.sqlite3"
)
anchor = S3ObjectLockCloudTrailAnchor(
    s3,
    bucket="replace-with-your-ghostcap-anchor-bucket",
    namespace="production-us-east-1",
    prefix="ghostcap/cloudtrail/v1",
    retention_days=3650,
)

# Supply a stable Ed25519 signing callback backed by a separate key service.
# It must return a 64-byte Ed25519 signature over the exact input bytes.
observer_signer = signing_service.sign_ed25519

binding = CloudTrailToolBinding(
    tool="iam.create_role",
    event_source="iam.amazonaws.com",
    event_name="CreateRole",
    resource_type="Role",
    resource_argument="RoleName",
    account_id="123456789012",
    region=region,
    principal_arn="arn:aws:iam::123456789012:role/ghostcap-agent-execution",
)

observer = CloudTrailManagementEventObserverAdapter(
    cloudtrail,
    tool_bindings={"iam.create_role": binding},
    store=store,
    anchor=anchor,
    observer_id="ghostcap-aws-observer-prod",
    key_id="ghostcap-aws-observer-key-1",
    signer=observer_signer,
)
~~~

The signer example assumes an independently deployed signing-service client. Do not replace it with an ephemeral per-process key in production. The public key must be pinned by the verifier independently of the receipt.

principal_arn may match the event's direct userIdentity ARN or its STS session issuer ARN. For assumed roles, configure the stable IAM role ARN from sessionContext.sessionIssuer.arn, not an ephemeral session ARN. Confirm the real CloudTrail record shape before enabling a binding.

An adapter instance targets exactly one AWS Region. Create a separate CloudTrail client/adapter for each Region. LookupEvents pacing is delegated to the configured checkpoint store: SQLite coordinates workers on one host, while the DynamoDB backend coordinates workers sharing one table. AWS applies the lookup quota per account and Region.

## Shared multi-host deployment backend

SQLite remains appropriate for a single host. Its WAL database and local lock sidecars support multiple processes on that host; do not put them on NFS/EFS or use them as a cross-host lock.

For horizontally scaled observers, use DynamoDBCloudTrailEvidenceStore instead. Configure every worker with the same DynamoDB Table resource (same table name and AWS Region) and pass that store into CloudTrailManagementEventObserverAdapter. The table must have a String partition key named PK and a String sort key named SK. The Terraform module provisions this table, enables point-in-time recovery and deletion protection, and attaches an inline IAM policy to the configured observer role. The role gets only DescribeTable, GetItem, PutItem, UpdateItem and Scan on the table; CloudTrail LookupEvents permission remains a separate read-only grant.

Run/call checkpoints use conditional puts. A second worker attempting the same run/call reads back the winning checkpoint and verifies the tool, arguments and trusted binding. Event identity is reserved with one conditional put at the account/Region/EventId key before the checkpoint is advanced to anchoring. If a process crashes between those two writes, the exact same retry recognizes the event reservation and finishes the checkpoint update; a different claim fails closed. S3 Object Lock remains the independent immutable external event/call claim and is not replaced by DynamoDB.

Distributed LookupEvents pacing uses conditional UpdateItem on one account/Region rate item. The store reserves a start slot at the requested interval plus a default 0.1-second clock-skew margin. With the adapter's default 0.5-second page delay, reservations are spaced at 0.6 seconds. All hosts must use synchronized UTC clocks (chrony/NTP), and their maximum pairwise skew must remain below the configured margin. The rate slot is reserved before the API call; the context does not hold a distributed lease during the network request.

The pending-anchor count is currently a paginated table scan; use it as a low-frequency diagnostic rather than a high-volume metrics endpoint. The table is shared coordination state, not a WORM archive. IAM separation, backups, point-in-time recovery and the independent S3 COMPLIANCE claims are still required.

CI validates the backend at two levels. The fast unit suite uses a thread-safe in-memory DynamoDB Table double. The integration suite runs boto3 against the official `amazon/dynamodb-local` service container, including competing clients, conditional checkpoint/event races, retry after a real event PutItem and shared account/Region rate-slot contention. It also completes the CloudTrail observer flow against DynamoDB Local while using a deterministic fake S3 Object Lock client. The integration suite does not test S3 itself, AWS IAM policies or real AWS account behavior.
## Call lifecycle

Open the run and checkpoint immediately before dispatching the actual tool:

~~~python
observer.begin_run(run_id=run_id)
checkpoint = observer.begin_call(
    run_id=run_id,
    call_id=call_id,
    tool="iam.create_role",
    arguments={"RoleName": role_name},
)
~~~

After the AWS SDK call returns, preserve the actual tool arguments and the complete AWS SDK response object, including ResponseMetadata.RequestId:

~~~python
call_event = {
    "call_id": call_id,
    "tool": "iam.create_role",
    "arguments": actual_arguments,
    "state_before": checkpoint["state_before"],
}
result = observer.complete_call(
    checkpoint_id=checkpoint["checkpoint_id"],
    call_event=call_event,
    result_event={
        "ok": tool_ok,
        "result": tool_result,
    },
)
~~~

CloudTrail's raw requestID must equal the SDK response ResponseMetadata.RequestId. Because ResponseMetadata remains inside the signed tool result, the request ID is included in the signed result digest.

A verified result contains:
- a signed per-call observer receipt;
- a two-object S3 anchor proof identifying the immutable event and call claim objects;
- a read-back-verified COMPLIANCE retention mode and retain-until date for both objects.

Verify the receipt with the observer public key pinned out of band. A downstream verifier that needs the stronger replay/rollback claim must also call the anchor's verify method against the stored anchor_record and anchor_proof. A completed retry does this before returning the stored result.

## Validation performed in repository CI

The exact implementation/test head `89ca72aace8efb9f20437b5eee48103ce2c52026` passed GitHub Actions run [#53128314597](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/53128314597):
- Python 3.10, 3.11 and 3.12 each passed 137 tests: 12 observer protocol, 12 OpenInference, 11 MCP, 21 Stripe evidence/store, 36 CloudTrail adapter, 21 SQLite durable-store/anchor/concurrency, 18 DynamoDB mock/control-plane and 6 DynamoDB Local integration tests. Total: 411 test executions.
- The six service-integration tests run boto3 against the official Amazon DynamoDB Local Docker service. They test conditional checkpoint writes, competing client claims, event-reservation recovery, distributed rate-slot reservations and a complete CloudTrail evidence flow with real DynamoDB Local plus a fake S3 Object Lock client.
- The integration tests ran on all three Python versions. Terraform fmt, backend-free init and validate also passed for the S3 bucket, DynamoDB table and IAM policy.
- Compile and public-package import smoke steps passed in all three Python jobs.

Reproduce the DynamoDB Local integration suite without AWS credentials or account access:

~~~bash
docker run --rm -p 8000:8000 amazon/dynamodb-local

# In another terminal:
export DYNAMODB_ENDPOINT_URL=http://localhost:8000
export AWS_ACCESS_KEY_ID=LOCALTESTING123
export AWS_SECRET_ACCESS_KEY=LOCALTESTING123
export AWS_DEFAULT_REGION=us-east-1
python -m unittest discover -s tests -p 'test_cloudtrail_dynamodb_local.py' -v
~~~

DynamoDB Local exercises the DynamoDB API on a local service; it is not the AWS managed DynamoDB service. Terraform validation checks configuration syntax and internal consistency; it does not create resources or verify remote AWS account state and permissions. Neither the S3 bucket nor DynamoDB table has been applied to a real AWS account. No real AWS credentials or live AWS mutations were used. There has been no AWS-account staging exercise.

The S3 integration remains a deterministic fake in this suite. Real S3 Object Lock behavior, AWS IAM authorization, account-level policies, cloud service availability and live multi-host networking still require a dedicated AWS staging exercise.

The external claim is limited to the exact account/Region/EventId and account/Region/run_id/call_id identities protected by the two Object Lock objects during their retention period. This is not a global monotonic manifest for the entire evidence database. The two object writes are not atomic; a crash between them is recoverable only by retrying the identical prepared claim. Run-wide completeness, finalization and negative-effect assertions remain UNKNOWN.
## Crash recovery and replay behavior

The configured durable checkpoint store (SQLite for a single host or DynamoDB for shared multi-host operation) is written before the external S3 claim starts. The sequence is:
1. persist the complete call/result hashes, signed receipt and canonical anchor record as an anchoring checkpoint;
2. create the event-key S3 object with If-None-Match: * and COMPLIANCE retention;
3. create the run/call-key S3 object with If-None-Match: * and COMPLIANCE retention;
4. read both objects back, verify exact bytes, lock mode and retention;
5. persist the proof and mark the local checkpoint completed.

A process crash after step 1 or between steps 2 and 3 leaves the checkpoint in anchoring state. Retry complete_call with the same checkpoint, call_event and result_event; it retries the exact same immutable claim and does not re-run the CloudTrail query or create a different checkpoint. If an existing claim has different content, or either object cannot be read/verified, the adapter returns UNKNOWN.

The two S3 object writes are not one cross-object atomic transaction. A crash after the first write leaves a partial immutable reservation; an identical retry completes the second write. A conflicting or mismatched claim fails closed and may leave a reservation that blocks other claims until retention expires. This trades some availability for protection against silent re-use.

If the local SQLite database is restored from an older backup or DynamoDB checkpoint items are recovered from an older point-in-time restore, the external event and call keys remain in the Object Lock bucket during retention. Replaying the exact original record is idempotent; trying to assign the old event to another call or the old run/call to a different event conflicts with the immutable anchor.

This is claim-level rollback resistance, not a global monotonic manifest proving that an entire SQLite database has never been rolled back. For SQLite, protect and back up the database with a SQLite-consistent backup method; do not copy only the main database while its WAL is active. For DynamoDB, keep point-in-time recovery enabled and scope administrative restore/delete access separately from the observer role.

## Required staging and adversarial checks

Before any pilot:
1. Apply the Terraform module in a dedicated non-production AWS account and review the Object Lock configuration, bucket policy and IAM permissions.
2. Create a test IAM role through the actual instrumented AWS SDK tool path.
3. Capture the provider's real CloudTrailEvent and LookupEvents Resources shape; verify the resource and IAM-principal binding.
4. Confirm the observer can call LookupEvents and read/write the configured anchor prefix but cannot perform IAM mutations or delete/overwrite anchor objects.
5. Exercise delayed CloudTrail visibility and retry with the same durable checkpoint.
6. Test wrong account, Region, event name/source, resource, IAM principal, request ID, read-only event, failed API event, malformed JSON, duplicate event ID, repeated NextToken, throttling, incomplete pagination and multi-page results.
7. Simulate process restart before anchor preparation, after preparation, after the first S3 object put, after the second put and after local completion.
8. Restore an older SQLite backup and verify that the external event and call claims cannot be reassigned.
9. Tamper with either S3 object body or its retention metadata and verify the adapter returns UNKNOWN.
10. Verify the Ed25519 receipt with an out-of-band pinned public key and ensure a modified call/result fails signature verification.

## What this adapter does not prove

It does not observe AWS data events, events in other Regions/accounts, or events outside the 90-day Event History window. It does not prove that CloudTrail has delivered every relevant event, validate CloudTrail S3 trail log-file digests, or provide run-wide finalization. Negative-effect assertions and whole-run PASS remain unsupported.

The external S3 ledger protects exact event and run/call claims while the retained object versions remain readable and in COMPLIANCE retention. It does not provide global proof that the entire local evidence database has never been restored, and it does not defend against loss of the AWS account or an authorized administrator destroying the whole anchor environment. No AWS account credentials, live AWS mutation, Terraform apply or AWS staging exercise has been used in the current implementation work.
