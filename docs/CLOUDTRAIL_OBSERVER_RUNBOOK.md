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
A positive match also requires the raw event's `eventCategory` to be exactly `Management` and its `readOnly` flag to be explicitly false (the boolean `false` or exact string `"false"`). Missing categories, `Data` categories, read-only events and malformed flag values are rejected as evidence. This is intentionally stricter than inferring event type from the other fields. See the [AWS CloudTrail event record field definitions](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-event-reference-record-contents.html).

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

For an ongoing record, data events, or records beyond 90 days, configure and independently validate a CloudTrail trail or event data store. The per-call Event History adapter still does not establish run-wide completeness. A separate, bounded signed-digest verifier is now available for validating delivered log-file integrity; it does not turn the absence of a matching event into proof that no effect occurred.


## Trace-bound observer-ledger closure

The adapter exposes a deliberately narrower close operation through:

~~~python
from ghostcap_v06.cloudtrail_store import canonical_sha256

trace = recorder.to_list()
closed = observer.finalize_run(
    run_id=run_id,
    trace_sha256=canonical_sha256(trace),
    trace=trace,
)
~~~

The trace must be the exact sealed trace whose digest is supplied. For every tool call whose name is present in the observer's trusted `tool_bindings`, the adapter:
1. requires exactly one matching tool result in the trace;
2. reconstructs normalized call/result records and compares their canonical hashes with the durable observer checkpoint;
3. requires a completed positive CloudTrail effect for each registered call;
4. re-reads and verifies each event/call Object Lock claim;
5. fences new call admissions: SQLite uses `BEGIN IMMEDIATE`; DynamoDB conditionally transitions the run META item from `active` to `closing`;
6. verifies that the durable admitted-call manifest exactly matches a strongly consistent DynamoDB `CALL#` partition query (or the SQLite transaction snapshot);
7. writes a third S3 Object Lock COMPLIANCE object containing the trace-bound close receipt and exact call-ledger snapshot; and
8. persists and reads back the immutable run-close proof.

On success, the result is `observer_ledger_closed`, not a generic source-system `finalized` or run PASS. The signed receipt states that coverage is complete **only for the registered CloudTrail-bound calls present in the supplied sealed trace**. It includes the exact trace digest and normalized call-manifest digest. The consumer must independently validate the signed receipt against the same sealed trace and trusted observer key.

### Shared DynamoDB admission and close fence

The DynamoDB META item is the single serialization point for call admission and close:

- A new call ID is admitted with one conditional `UpdateItem` that atomically adds the ID to `admitted_call_ids`, adds a `call_id|identity_sha256` token to `admitted_call_identity_tokens`, and increments `admission_count`. The condition requires `status = active`, the ID not already present, and the count below the configured 800-call limit.
- The call checkpoint is then written to its `CALL#` item with conditional `PutItem`.
- Closing conditionally updates that same META item from `active` to `closing`. DynamoDB serializes updates to this item: either the call ID is durably enrolled before close, or its admission condition fails after the close fence.
- A pre-admitted call may finish its checkpoint write after the fence only when the retry presents the exact same identity digest. The digest binds the tool name, canonical arguments, trusted tool binding, resource name and optional resource ARN; timing snapshots are excluded because a crash before checkpoint persistence may require a fresh query-start timestamp. This recovers a worker that crashed between META enrollment and `CALL#` persistence without allowing the call ID to be rebound. New call IDs are rejected while closing.
- The closer strongly consistently reads both META String Sets, validates their one-to-one correspondence and counter, and queries the complete `CALL#` partition. It recomputes every checkpoint's stable identity digest and rejects mismatches, missing rows, unadmitted rows, or any checkpoint not completed. The run stays `closing`/UNKNOWN until an already-admitted call resumes with the same identity and the close is retried.

The DynamoDB admission manifest is bounded to 800 unique IDs of at most 128 characters. The serialized close item is preflight-bounded to 350,000 JSON bytes before the close fence, avoiding a stranded run whose close record could not fit the DynamoDB item limit. The required IAM actions are `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem`, and `dynamodb:Query`; no transaction or ConditionCheck permission is needed.

After the S3 close claim is written, the DynamoDB close item is moved from `anchoring` to `closed`, then the META item is moved from `closing` to `closed`. These two updates are independently recoverable, not presented as a multi-item atomic transaction. If a process stops between them, an identical close retry finishes the META transition before returning success.

The adapter advertises this separately as `supports_observer_ledger_closure`. It deliberately keeps `supports_run_finalization = false` because CloudTrail has no per-agent-run source watermark.

**Assurance boundary:** this is an observer-ledger closure, not a CloudTrail source-side run watermark. It does not establish that all AWS effects were captured, that delayed/backfill events have arrived, or that an absent event did not occur. `cloudtrail_event_completeness` remains `not_established`; negative-effect assertions remain unsupported. The separate digest-chain validator proves integrity of digest-referenced delivered log files only.

A run with a missing result, trace/checkpoint mismatch, incomplete admitted-call manifest, pending/anchoring checkpoint, tampered per-call claim, or conflicting S3 close object remains UNKNOWN. If the run-close S3 write is interrupted, the durable SQLite close intent or DynamoDB `closing` META item fences new call IDs and an identical retry resumes the same immutable claim.

## Bounded CloudTrail signed digest-chain integrity validation

The optional `CloudTrailDigestChainValidator` validates the AWS-signed digest chain for one configured, non-organization, single-Region trail. It verifies the current digest's RSA signature, walks the previous-digest hash/signature links back to the requested delivery-time interval, and fetches every referenced log file to verify its SHA-256 hash over the uncompressed content. It checks the configured trail's logging status and basic management-event selectors before accepting the chain.

AWS creates a digest containing the log files delivered during the preceding hour; the digest signature is stored in S3 object metadata, and the digest includes the previous digest's signature. The `digestStartTime` and `digestEndTime` fields refer to the time CloudTrail delivered log files, not the `eventTime` inside an API event. See the [AWS digest structure](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-log-file-validation-digest-file-structure.html), [custom validation algorithm](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-log-file-custom-validation.html), and [digest integrity overview](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-log-file-validation-intro.html).

The validator also checks the signing-key validity metadata returned by CloudTrail `ListPublicKeys`: for every digest in the chain, the matched fingerprint's validity interval must contain that digest's `digestEndTime`. Missing, malformed, reversed or conflicting key metadata fails closed. Different fingerprints may have overlapping validity windows; the digest's exact `digestPublicKeyFingerprint` selects the key. The returned report lists each signing-key fingerprint and its validated validity interval so reviewers can inspect which key windows were used.

The validator is deliberately constrained:
- It supports a single-Region, non-organization trail with log-file validation enabled and basic event selectors. Advanced event selectors are currently rejected rather than approximated.
- Each required event source must be included for management write events by the configured selector set.
- If any backfill digest file is present in the trail's digest prefix, the validator returns an error. Backfill digests use a separate chain and are not silently ignored.
- It validates a bounded *delivery-time* interval of at most 31 days. This is not an event-time interval, a source-side run-end fence, or proof that no late event will arrive.
- Empty digest files are valid integrity evidence for a delivery interval, but they do not prove absence of a particular business effect.
- The report explicitly sets `event_completeness = not_established` and `negative_effect_assertions_supported = false`. `CloudTrailManagementEventObserverAdapter.finalize_run()` remains UNKNOWN.

### Optional IAM configuration

The Terraform module accepts an optional `cloudtrail_digest_source` object. Uncomment and populate the example in `infra/cloudtrail-anchor/terraform.tfvars.example` to grant the observer read-only access to:
- the configured trail's `DescribeTrails`, `GetTrailStatus` and `GetEventSelectors` metadata;
- regional CloudTrail `ListPublicKeys` and `DescribeTrails` calls;
- `s3:ListBucket` for only the configured digest/log prefixes;
- `s3:GetObject` for only those digest/log prefixes.

No CloudTrail or source-bucket write permission is added. If the source bucket belongs to another account, its bucket policy must also allow the observer role to list the specified prefixes and read the referenced objects. If the source bucket Region differs from the trail Region, set `s3_bucket_region`; it defaults to the trail Region. If the bucket uses SSE-KMS, configure the optional `kms_key_arn` in the source bucket Region and ensure the KMS key policy permits decrypt for this observer through S3. The source log bucket is distinct from the GHOSTCAP Object Lock claim-anchor bucket.

### Example

```python
import boto3
from ghostcap_v06 import CloudTrailDigestChainValidator

region = "us-east-1"
validator = CloudTrailDigestChainValidator(
    boto3.client("cloudtrail", region_name=region),
    boto3.client("s3", region_name=region),
    trail_arn="arn:aws:cloudtrail:us-east-1:123456789012:trail/ghostcap-staging-trail",
    expected_account_id="123456789012",
    region=region,
    required_event_sources=("iam.amazonaws.com",),
)

report = validator.validate_delivery_interval(
    start_time="2027-01-01T00:00:00Z",
    end_time="2027-01-01T02:00:00Z",
)
assert report["status"] == "integrity_verified"
assert report["event_completeness"] == "not_established"
assert report["negative_effect_assertions_supported"] is False
```

The `proof_sha256` is a digest of the returned report for exact report identification; it is not a GHOSTCAP signing receipt. The AWS digest signatures authenticate the delivered digest chain and the referenced log-file hashes. They do not authenticate the agent's run trace, prove every AWS event was captured, or prove that the absence of an event means the effect did not occur. The AWS CLI likewise validates only log files referenced by digest files; see [AWS CLI validate-logs](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-log-file-validation-cli.html).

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

For horizontally scaled observers, use DynamoDBCloudTrailEvidenceStore instead. Configure every worker with the same DynamoDB Table resource (same table name and AWS Region) and pass that store into CloudTrailManagementEventObserverAdapter. The table must have a String partition key named PK and a String sort key named SK. The Terraform module provisions this table, enables point-in-time recovery and deletion protection, and attaches an inline IAM policy to the configured observer role. The role gets only DescribeTable, GetItem, PutItem, UpdateItem, Scan and Query on the table; CloudTrail LookupEvents permission remains a separate read-only grant.

Run/call checkpoints use conditional puts. A second worker attempting the same run/call reads back the winning checkpoint and verifies the tool, arguments and trusted binding. Event identity is reserved with one conditional put at the account/Region/EventId key before the checkpoint is advanced to anchoring. If a process crashes between those two writes, the exact same retry recognizes the event reservation and finishes the checkpoint update; a different claim fails closed. S3 Object Lock remains the independent immutable external event/call claim and is not replaced by DynamoDB.

Distributed LookupEvents pacing uses conditional UpdateItem on one account/Region rate item. The store reserves a start slot at the requested interval plus a default 0.1-second clock-skew margin. With the adapter's default 0.5-second page delay, reservations are spaced at 0.6 seconds. All hosts must use synchronized UTC clocks (chrony/NTP), and their maximum pairwise skew must remain below the configured margin. The rate slot is reserved before the API call; the context does not hold a distributed lease during the network request.

The pending-anchor count is currently a paginated table scan; use it as a low-frequency diagnostic rather than a high-volume metrics endpoint. The table is shared coordination state, not a WORM archive. IAM separation, backups, point-in-time recovery and the independent S3 COMPLIANCE claims are still required.

CI validates the backend at two levels. The fast unit suite uses a thread-safe in-memory DynamoDB Table double. The integration suite runs boto3 against the official `amazon/dynamodb-local` service container, including competing clients, conditional checkpoint/event races, retry after a real event PutItem and shared account/Region rate-slot contention. It also completes the CloudTrail observer flow against DynamoDB Local while using a deterministic fake S3 Object Lock client. The integration suite does not test S3 itself, AWS IAM policies or real AWS account behavior.
## S3 Object Lock integration service (RustFS)

The CI workflow starts the official RustFS 1.0.3 container alongside DynamoDB Local. RustFS is used here as an S3-compatible integration service; it is not represented as Amazon S3. Version 1.0.3 includes the 1.0.2 server code, which is newer than the documented 1.0.0 COMPLIANCE bucket-deletion issue's patched version.

The integration tests use boto3 SigV4 against the service and create a fresh bucket per test process with ObjectLockEnabledForBucket=True. This enables versioning and Object Lock at bucket creation. Tests exercise the exact S3ObjectLockCloudTrailAnchor implementation:

- Two deterministic claim objects are written with If-None-Match: *, per-object COMPLIANCE retention and a version ID.
- Object bytes are read back, and the anchor separately invokes GetObjectRetention for the exact version ID. Verification fails closed unless the retention mode is COMPLIANCE and the retention date is still active and long enough.
- Exact retries must reuse the original object versions; conflicting claims must fail closed.
- The service rejects deletion of a retained object version and attempts to shorten COMPLIANCE retention.
- A simulated failure after the event-key write is recovered by retrying the exact same claim, which then completes the call-key write.

The explicit GetObjectRetention request is intentional: the verifier does not rely on optional retention headers being embedded in GetObject responses. The observer's S3 role already requires s3:GetObjectRetention.

Reproduce the suite locally with a disposable RustFS container:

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

The tests create COMPLIANCE-retained versions and intentionally do not delete them. Use the disposable container shown above, not a persistent or production bucket. This suite does not validate Amazon S3 service internals, AWS IAM, bucket policies, account-level service quotas, or the AWS account control plane.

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

The baseline implementation/test PR head 3cdec64a7893b97aaab4dde2d40f3df263190a86 passed GitHub Actions run [#53129217411](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/53129217411) with 145 tests per Python 3.10/3.11/3.12. The combined adversarial recovery suite was added and first passed on head [4dc07fe86af5b2838f72b6137614a18e543ceafb](https://github.com/Prakash-codeMaker/llm-safety-evaluator/commit/4dc07fe86af5b2838f72b6137614a18e543ceafb) in run [#53132939096](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/53132939096). The latest concurrency-hardening implementation/test head [cf9af6a84db10415a7ed232b09c6bcf5eb392689](https://github.com/Prakash-codeMaker/llm-safety-evaluator/commit/cf9af6a84db10415a7ed232b09c6bcf5eb392689) passed run [#53134379206](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/53134379206):
- Python 3.10, 3.11 and 3.12 each passed 154 tests: 12 observer protocol, 12 OpenInference, 11 MCP, 21 Stripe evidence/store, 36 CloudTrail adapter, 23 SQLite durable-store/anchor/concurrency, 18 DynamoDB control-plane, 6 DynamoDB Local integration, 7 RustFS S3 Object Lock integration and 8 combined adversarial recovery tests. Total: 462 successful test executions.
- All eight combined adversarial tests passed on all three Python versions. They exercise lost S3 call-object writes with adapter restart, DynamoDB completion-update failure after both S3 objects, retention-read interruption, proof tampering, changed replay rejection, concurrent workers completing one checkpoint, checkpoint-read outage and clock-skew timeout.
- The concurrency test synchronizes eight workers after each has read the same pending checkpoint, then gives each worker a different observer completion timestamp. All eight converge on one durable claim, and the test asserts that multiple distinct receipt timestamps were produced. Coalescing requires the same immutable event/call/result identity, observer ID, key ID, signed effect details and stable evidence scope. The first durable event claim supplies the canonical receipt/result; a different signer key, event, call, request ID or digest remains a conflict.
- Exact retry recovery after the event reservation is also tested with different worker receipt metadata; the original event reservation remains canonical. The completed checkpoint may contain the external proof, but event identity, request ID, call/result digests, signer identity and canonical anchor remain bound.
- Terraform formatting, backend-free initialization and validation passed in the same run.
- The RustFS suite uses the official rustfs/rustfs:1.0.3 service image and boto3 SigV4 against a disposable S3-compatible server. It validates real S3 HTTP calls for conditional writes, versioned Object Lock buckets, COMPLIANCE retention readback via GetObjectRetention, retained-version deletion/shortening rejection, claim conflicts and partial-write recovery.
- The CloudTrail anchor now verifies retention using the dedicated GetObjectRetention API on the exact version ID, in addition to reading and hashing the object body.
- Terraform fmt, backend-free init and validate passed for the S3 Object Lock bucket, DynamoDB table and IAM policy. Compile and public-package import smoke steps passed in all three Python jobs.

Reproduce the DynamoDB Local and RustFS suites using the run commands in the sections above. Both are local service integrations and require no AWS account credentials.

**Assurance boundary:** DynamoDB Local and RustFS are separate local S3/DynamoDB-compatible services, not Amazon's managed services. RustFS integration validates the S3 API behavior used by the anchor, but not Amazon S3's internal durability, AWS IAM, account policies or managed-service availability. Neither Terraform resource has been applied to an AWS account; no AWS credentials or live AWS mutations were used. AWS-account staging and independent security review remain required.

The external claim remains limited to the exact account/Region/EventId and account/Region/run_id/call_id identities protected by the two Object Lock objects during retention. This is not a global monotonic manifest for the entire evidence database. The two object writes are not atomic; a crash between them is recoverable only by retrying the identical prepared claim. Run-wide completeness, finalization and negative-effect assertions remain UNKNOWN.
## Crash recovery and replay behavior

The configured durable checkpoint store (SQLite for a single host or DynamoDB for shared multi-host operation) is written before the external S3 claim starts. The sequence is:
1. persist the complete call/result hashes, signed receipt and canonical anchor record as an anchoring checkpoint;
2. create the event-key S3 object with If-None-Match: * and COMPLIANCE retention;
3. create the run/call-key S3 object with If-None-Match: * and COMPLIANCE retention;
4. read both objects back, verify exact bytes, lock mode and retention;
5. persist the proof and mark the local checkpoint completed.

On every anchor read, the implementation closes the S3 streaming response body, reads the exact version's COMPLIANCE retention, and validates the configured minimum against that version's S3 `LastModified` timestamp (with a one-minute tolerance). The returned proof binds `LastModified` as well as the version ID, ETag and retention date. This makes exact claim retries remain idempotent after time has elapsed: the minimum retention is measured from object creation, not incorrectly reset to “now + retention days” on every retry. A still-active but too-short retention period remains a hard failure.

A process crash after step 1 or between steps 2 and 3 leaves the checkpoint in anchoring state. Retry complete_call with the same checkpoint, call_event and result_event; it retries the exact same immutable claim and does not re-run the CloudTrail query or create a different checkpoint. If an existing claim has different content, or either object cannot be read/verified, the adapter returns UNKNOWN.

Concurrent workers may both begin reconciliation while the checkpoint is pending. The first worker to persist an anchoring claim wins. A slower worker may have a different query-completion timestamp and therefore a different signed receipt timestamp. It can reuse the winner only when account, Region, event ID/hash, provider request ID, run/call/tool identity, call/result digests, observer ID, key ID, signed effect details and stable evidence scope match. The first durable event reservation supplies the canonical record, receipt and result. A different signing identity, event, call, request ID, digest or evidence scope remains a fail-closed conflict. If the first worker has already completed, its result is expected to include the external anchor proof; that derived field is not mistaken for a modified pre-anchor result.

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
