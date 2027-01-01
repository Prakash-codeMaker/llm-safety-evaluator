# GHOSTCAP CloudTrail external claim anchor infrastructure

This Terraform module provisions a dedicated general-purpose S3 bucket for the immutable event and run/call claims used by the S3ObjectLockCloudTrailAnchor.

It configures:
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

## Runtime configuration

Pass the Terraform outputs to the observer deployment. Set S3ObjectLockCloudTrailAnchor.retention_days to exactly the same retention value as object_lock_retention_days, and use the same object_prefix as the prefix argument. The anchor implementation writes explicit per-object COMPLIANCE retention and conditional If-None-Match: * puts.

## Important limitations

- This is infrastructure-as-code only; it has not been applied to an AWS account in this repository workflow.
- The S3 anchor creates two immutable objects per claim, not one cross-object atomic transaction. A process failure between writes leaves a partial reservation; retrying the identical claim can finish it, while a different claim fails closed.
- External claims reserve only the exact account/Region/EventId and account/Region/run_id/call_id identities. This is claim-level rollback resistance, not a global monotonic manifest proving that an entire local database has never been restored.
- Evidence is considered verifiable only while both object versions are readable and their COMPLIANCE retention has not expired.
