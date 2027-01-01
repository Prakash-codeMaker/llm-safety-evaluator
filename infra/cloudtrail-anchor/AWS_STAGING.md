# GHOSTCAP AWS staging procedure

This runbook is the controlled bridge from the local DynamoDB Local + RustFS integration tests to a dedicated, non-production AWS account. It deliberately separates **planning**, **resource application**, and **post-apply verification**. The scripts do not create or mutate the anchor bucket or DynamoDB table automatically.

## Safety boundaries

- Use a dedicated non-production AWS account and a short-lived assumed IAM role for Terraform deployment. Do not use the root user or long-lived access keys.
- Use a different, dedicated runtime IAM role for the GHOSTCAP observer. The deployer and observer roles must not be the same role.
- Keep Terraform state in a separate, pre-created S3 bucket. That bucket must have versioning, server-side encryption and all four S3 Block Public Access settings enabled. Do **not** put the GHOSTCAP Object Lock default-retention rule on the Terraform state bucket: Terraform must be able to update state and remove its temporary state lock object.
- The backend uses S3 native state locking (use_lockfile = true), so Terraform CLI 1.11 or later is required. See the [Terraform S3 backend documentation](https://developer.hashicorp.com/terraform/language/backend/s3) and [AWS backend guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/terraform-aws-provider-best-practices/backend.html).
- For the first staging deployment, set object_lock_retention_days = 7 (or another explicitly approved value from 1 to 30). S3 COMPLIANCE retention cannot be shortened or bypassed for a retained version. Do not use the module's 3,650-day default for staging by accident; the checked-in example file now starts at 7 days. See [S3 Object Lock configuration](https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock-configure.html).
- Never commit terraform.tfvars, Terraform state, backend configuration, saved plans or credentials. The repository .gitignore excludes these local artifacts.

## 1. Prepare AWS roles and state storage

Create or select the dedicated staging deployer role and observer runtime role through your normal AWS account-governance process. The observer role should be trusted only by the intended staging workload identity. The deployer role needs the Terraform deployment permissions, including `iam:GetRole` and `iam:ListRolePolicies` scoped to the observer role ARN; the observer role should not receive S3 bucket administration, IAM mutation, DynamoDB table administration, Object Lock bypass, or object deletion permissions. `ListRolePolicies` is used to check that the reserved GHOSTCAP inline-policy name is unused before planning.

Create the separate Terraform state bucket first, in the Region you specify below. Enable bucket versioning, default server-side encryption and all four Block Public Access settings. Keep state-bucket administration separate from the GHOSTCAP observer role. The staging preflight verifies these controls before Terraform initializes its backend.

The Terraform module attaches a read-only cloudtrail:LookupEvents permission to the observer role. AWS's Service Authorization Reference lists LookupEvents without a supported resource type, so the permission uses Resource = "*"; it does not grant any CloudTrail write operation. The module also scopes DynamoDB control-plane access to the one table and S3 claim access to the configured prefix. Sources: [CloudTrail service authorization reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_cloudtrail.html), [CloudTrail Event History](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/view-cloudtrail-events.html).

## 2. Configure the module

From infra/cloudtrail-anchor:

~~~
cp terraform.tfvars.example terraform.tfvars
~~~

Edit the local terraform.tfvars with the staging account's actual values. Use a globally unique, unused S3 anchor bucket name; a fresh DynamoDB table name; the exact observer role ARN; and a short COMPLIANCE retention period, for example:

~~~hcl
aws_region                  = "us-east-1"
bucket_name                 = "your-globally-unique-ghostcap-staging-bucket"
observer_role_arn           = "arn:aws:iam::123456789012:role/ghostcap-staging-observer"
object_prefix               = "ghostcap/cloudtrail/v1"
object_lock_retention_days  = 7
control_plane_table_name    = "ghostcap-staging-cloudtrail-control"
~~~

The observer role must already exist. The preflight checks its ARN and account, confirms the bucket and table names are unused in the target account/Region, and refuses to proceed when the Terraform deployer and observer are the same IAM role.

## 3. Run the non-mutating preflight and produce a saved plan

Configure the AWS CLI credential chain to use the short-lived staging deployer role. Do not paste credentials into this repository or into ChatGPT. Then set the expected identity and separate state-backend details:

~~~
export GHOSTCAP_EXPECTED_AWS_ACCOUNT_ID="123456789012"
export GHOSTCAP_EXPECTED_AWS_REGION="us-east-1"
export GHOSTCAP_TF_STATE_BUCKET="your-separate-versioned-tfstate-bucket"
export GHOSTCAP_TF_STATE_KEY="ghostcap/staging/cloudtrail-anchor.tfstate"
export GHOSTCAP_TF_STATE_REGION="us-east-1"

bash scripts/staging-preflight.sh
~~~

Optional overrides are GHOSTCAP_TFVARS_FILE, GHOSTCAP_PLAN_DIR and GHOSTCAP_PLAN_FILE. The preflight:

1. requires an assumed-role identity in the exact expected AWS account (not root or an IAM-user session);
2. verifies state-bucket Region, versioning, encryption and all four public-access-block settings;
3. initializes the versioned S3 backend with native lockfile locking;
4. runs terraform fmt -check, terraform validate and a Terraform plan;
5. verifies the configured provider Region, observer-role account/ARN and staging retention ceiling;
6. confirms the observer role exists and is distinct from the deployer role;
7. lists the observer role's inline policies and refuses to proceed if `ghostcap-cloudtrail-shared-control-plane` already exists;
8. refuses a bucket/table name already present in the staging account; and
9. saves the plan with restrictive local file permissions and rejects any plan containing a delete action.

It **never** invokes terraform apply. Review the human-readable plan locally:

~~~
terraform -chdir="infra/cloudtrail-anchor" show -no-color \
  "$(realpath infra/cloudtrail-anchor/artifacts/ghostcap-aws-staging.tfplan)"
~~~

The inline-policy check matters because AWS `PutRolePolicy` adds **or updates** an inline policy with the supplied name. A same-name collision could therefore replace an existing permission document; the preflight now fails closed rather than treating the operation as a harmless create. See the [ListRolePolicies API](https://docs.aws.amazon.com/IAM/latest/APIReference/API_ListRolePolicies.html) and [PutRolePolicy API](https://docs.aws.amazon.com/IAM/latest/APIReference/API_PutRolePolicy.html). This is a preflight snapshot, not an atomic lock on IAM policy names: freeze changes to the dedicated observer role during the reviewed apply window and verify the resulting policy afterward.

The exact saved-plan path is also printed by the script. Review every resource and permission change, then apply only that saved plan through your approved change process:

~~~
terraform -chdir="infra/cloudtrail-anchor" apply \
  "$(realpath infra/cloudtrail-anchor/artifacts/ghostcap-aws-staging.tfplan)"
~~~

Do not apply an unreviewed plan, run terraform destroy as cleanup, or apply into a production account. S3 COMPLIANCE-retained claim versions can remain undeletable until their configured retention expires.

## 4. Run the read-only AWS-managed-service smoke check

After Terraform has been applied and the table/bucket have reached their ready states, configure the AWS CLI/SDK credential chain to assume the **observer runtime role**. Then run:

~~~
python infra/cloudtrail-anchor/scripts/verify-aws-staging.py \
  --expected-account-id "$GHOSTCAP_EXPECTED_AWS_ACCOUNT_ID" \
  --observer-role-arn "arn:aws:iam::123456789012:role/ghostcap-staging-observer" \
  --region "$GHOSTCAP_EXPECTED_AWS_REGION" \
  --bucket "your-globally-unique-ghostcap-staging-bucket" \
  --table "ghostcap-staging-cloudtrail-control" \
  --retention-days 7
~~~

This read-only smoke check calls the real AWS STS, CloudTrail, S3 and DynamoDB APIs. It verifies the assumed observer role/account, LookupEvents authorization, S3 bucket Region/versioning/Object Lock/COMPLIANCE default retention/public-access block/encryption, and DynamoDB table status/key schema/deletion protection/encryption/point-in-time recovery. The observer policy includes the narrowly scoped read permissions required for these configuration checks: `s3:GetBucketLocation`, `GetBucketVersioning`, `GetBucketObjectLockConfiguration`, `GetBucketPublicAccessBlock`, `GetEncryptionConfiguration`, and `dynamodb:DescribeContinuousBackups`; it does not grant bucket or table administration. CloudTrail Event History is regional and limited to the previous 90 days; a quiet account may return no event rows while the permission check still succeeds.

The focused CI also runs `tests/test_aws_staging_iam_contract.py`. This credential-free static contract parses the verifier's boto3 client calls and the Terraform observer-role policy, then checks that each required API action is granted, the bucket and table reads stay scoped to their configured ARNs, and broad administrative/deletion grants are absent. It runs on Python 3.10, 3.11 and 3.12. This guards against source-level verifier/policy drift; it is not an AWS IAM policy simulation and does not prove the effective permissions after permission boundaries, SCPs or other account controls are applied.

The smoke check intentionally does **not** write any S3 objects or DynamoDB items. It therefore does not yet establish that the live observer role can create and read a claim, that GetObjectRetention works against Amazon S3 for a created version, or that the bucket's explicit deny rules behave as intended.

## 5. Run the opt-in S3/DynamoDB managed-service acceptance harness

Install the CloudTrail observer extra in the same environment used for the run:

~~~
python -m pip install -e ".[cloudtrail-observer]"
~~~

After the read-only verifier has passed, run the acceptance harness under the **dedicated observer runtime role**. Choose a fresh namespace for this run:

~~~
python infra/cloudtrail-anchor/scripts/accept-aws-managed-services.py \\
  --expected-account-id "$GHOSTCAP_EXPECTED_AWS_ACCOUNT_ID" \\
  --observer-role-arn "arn:aws:iam::123456789012:role/ghostcap-staging-observer" \\
  --region "$GHOSTCAP_EXPECTED_AWS_REGION" \\
  --bucket "your-globally-unique-ghostcap-staging-bucket" \\
  --table "ghostcap-staging-cloudtrail-control" \\
  --retention-days 7 \\
  --namespace "staging-2027-01-01-operator1" \\
  --acknowledge-persistent-test-artifacts
~~~

This harness runs the read-only verifier again before writing. It then:

1. Writes two deterministic S3 claims under the supplied namespace, reads both exact object versions and their COMPLIANCE retention, retries the identical claim and checks that the same versions are reused.
2. Attempts a deliberately conflicting claim for the already-reserved event identity and requires a fail-closed conflict.
3. Runs concurrent workers against the shared DynamoDB rate-slot item using the synthetic account partition `000000000001`, isolated from the real AWS account's CloudTrail lookup rate key.
4. Emits the S3 object keys/version IDs and the DynamoDB reservation timestamps as acceptance evidence.

**Persistent-write warning:** this command creates two S3 objects with COMPLIANCE retention. They cannot be deleted before the configured retention expires. It also leaves a synthetic DynamoDB rate-slot item in the table; no delete or cleanup operation is attempted. The namespace must be fresh, and the account must be dedicated non-production staging. The explicit acknowledgement flag is mandatory.

The DynamoDB worker test in one invocation is a same-host concurrency check. For a multi-host acceptance run, invoke the harness concurrently on at least two NTP/chrony-synchronized observer hosts, using the same Region, table and default synthetic rate-test account ID, but a different fresh S3 namespace per host. Combine the `reserved_at_epoch_seconds` arrays from both JSON reports and verify the global reservations remain separated by at least 0.13 seconds (the configured 0.15-second margin with a small measurement tolerance). Preserve both host logs and clock-synchronization evidence.

This harness does **not** prove live CloudTrail event capture, effective IAM denies, or the end-to-end agent-run recovery path. Continue with the separate manual acceptance tests below; do not treat this harness alone as AWS production sign-off.

## 6. Required live AWS acceptance tests after the read-only check

Run these only in the approved non-production account with a unique test namespace and a change record. Do not use production data or credentials.

1. Run one instrumented, approved management-event action with a throwaway test resource. Capture the complete AWS SDK response, including ResponseMetadata.RequestId, and verify it against the exact CloudTrail event using the observer adapter.
2. Exercise the real S3ObjectLockCloudTrailAnchor through the runtime role. Read back both deterministic claim objects, their version IDs, exact bytes and GetObjectRetention COMPLIANCE metadata. Attempt an identical retry and then a conflicting claim; the former must converge and the latter must fail closed.
3. Demonstrate that the observer role cannot delete an anchor version, shorten COMPLIANCE retention, alter the bucket policy, administer the bucket, or mutate IAM. Verify denied operations with the AWS policy simulator or an isolated test principal; do not attempt a destructive operation against a real retained claim.
4. Run two or more observer hosts against the managed DynamoDB table and Amazon S3 bucket, with NTP/chrony monitoring and a measured clock-skew budget. Repeat the eight-worker distinct-clock contention test against the real services, and verify that all workers converge on the same canonical claim.
5. Exercise delayed CloudTrail visibility, pagination, throttling, process restart after each persistence boundary, temporary S3/DynamoDB failures, and wrong account/Region/principal/event/request-ID/resource bindings. A missing or contradictory source-of-truth response must remain UNKNOWN.
6. Verify the Ed25519 receipt with a public key pinned out of band. Keep signing private-key custody separate from the agent/tool caller and the AWS observer role.

LookupEvents is limited to two lookup requests per second per account and Region. The DynamoDB rate reservations use client-supplied UTC timestamps; host clock monitoring is therefore part of staging acceptance, not an optional operational detail. Sources: [LookupEvents API reference](https://docs.aws.amazon.com/awscloudtrail/latest/APIReference/API_LookupEvents.html), [AWS CLI LookupEvents reference](https://docs.aws.amazon.com/cli/latest/reference/cloudtrail/lookup-events.html).

## Acceptance boundary

Passing the preflight proves only that the deployment identity and Terraform plan passed the local gates. Passing the read-only smoke check proves that the deployed AWS resources have the expected settings and that the observer can perform the tested read calls. Neither result is a complete AWS integration sign-off. Do not describe GHOSTCAP as AWS-staging-validated until the live claim-write/readback, IAM-denial, restart/recovery and managed multi-host contention tests above have actually passed and their logs are preserved.
