# GHOSTCAP v1.8 — AWS OIDC read-only EC2 preflight

## Purpose and safety boundary

This optional, manually dispatched GitHub Actions workflow runs the existing
GHOSTCAP EC2 live-drill CLI in its default **read-only** mode. It uses GitHub
OIDC to assume a short-lived AWS role; it does not use long-lived AWS access
keys or require storing AWS secrets in the repository.

The workflow does not provision an instance and never passes `--execute-stop`.
Its IAM policy is limited to identity lookup and EC2 Describe operations.
It cannot stop, start, reboot, terminate, modify, promote, or open writes.

The report includes AWS account, instance and EBS volume identifiers. The
workflow uploads it as a one-day GitHub Actions artifact, which is accessible
to people who can access repository Actions artifacts. Treat it as
infrastructure metadata.

## Prerequisites in the AWS test account

1. An EC2 test instance must already exist. This workflow does not create one.
2. The instance must meet the requirements in
   [the v1.8 live-drill runbook](GHOSTCAP_AWS_EC2_LIVE_FENCE_DRILL_V18.md):
   dedicated GHOSTCAP test tags, EBS root, a single non-Multi-Attach EBS
   attachment, no Auto Scaling ownership, and EC2 API stop protection disabled.
3. In IAM, create the GitHub Actions OIDC identity provider if it does not
   already exist:
   - Provider URL: `https://token.actions.githubusercontent.com`
   - Audience: `sts.amazonaws.com`

   Do not create a duplicate provider if it already exists.

## Create a narrowly scoped read-only IAM role

Use the AWS account ID of the disposable test account in the provider ARN.
GitHub can issue either the legacy repository-name subject or the newer
immutable owner/repository-ID subject. The newer format applies to repositories
created after July 15, 2026, repositories that opted in, and some rename or
transfer cases. GitHub reports the identifiers for this repository as:

- Owner ID: `192812176`
- Repository ID: `1100274539`

Use the following exact allowlist. It accepts either supported format, but both
values are pinned to this repository and the exact v1.8 branch; it does not
allow other branches or repositories:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {
      "Federated": "arn:aws:iam::<AWS_ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com"
    },
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {
      "StringEquals": {
        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
        "token.actions.githubusercontent.com:sub": [
          "repo:Prakash-codeMaker/llm-safety-evaluator:ref:refs/heads/ghostcap/v1.8-aws-live-fence-drill",
          "repo:Prakash-codeMaker@192812176/llm-safety-evaluator@1100274539:ref:refs/heads/ghostcap/v1.8-aws-live-fence-drill"
        ]
      }
    }
  }]
}
```

Replace only `<AWS_ACCOUNT_ID>` with the 12-digit disposable test account ID.
Do not broaden the subject condition to a wildcard. The array is an exact
two-value allowlist for this repository and branch. If GitHub later changes
the owner/repository identity or the trust policy still rejects the token,
inspect the actual OIDC subject and update the condition to the single exact
subject in use; do not relax it to `*`.

Attach only this permissions policy to the role:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ReadOnlyGhostcapEc2Preflight",
      "Effect": "Allow",
      "Action": [
        "ec2:DescribeInstances",
        "ec2:DescribeInstanceAttribute",
        "ec2:DescribeVolumes"
      ],
      "Resource": "*"
    },
    {
      "Sid": "ReadCallerIdentity",
      "Effect": "Allow",
      "Action": "sts:GetCallerIdentity",
      "Resource": "*"
    }
  ]
}
```

This role has no EC2 state-changing permissions. Do not attach
`AmazonEC2FullAccess`, `PowerUserAccess`, or administrator permissions.

## Configure GitHub

In repository Settings → Secrets and variables → Actions → Variables, create:

- Name: `GHOSTCAP_AWS_DRILL_ROLE_ARN`
- Value: the ARN of the narrowly scoped read-only IAM role.

This is a non-secret role identifier; do not store access keys or secret keys.

## Dispatch the preflight

The workflow is named **GHOSTCAP AWS read-only EC2 preflight**. Dispatch it
from branch `ghostcap/v1.8-aws-live-fence-drill` and provide the exact
instance ID, expected 12-digit account ID, Region and tag values.

Important: GitHub requires a `workflow_dispatch` workflow file to exist on
the repository's default branch before it can be dispatched. This feature
branch is part of the current draft PR stack, so the dispatch becomes available
after the workflow file reaches the default branch through the normal reviewed
merge sequence. Do not bypass the existing PR dependency chain just to enable
this workflow.

Download the one-day artifact named
`ghostcap-aws-read-only-preflight-<run-id>` and review the JSON report.

## What a successful preflight proves

It proves that, at the time of the read-only checks, the configured AWS role
could establish its caller identity and the target EC2 instance met the
adapter's preconditions for a dedicated drill target.

It does not stop the instance and does not prove a live fence. A separate
operator-approved execution step, with the exact instance/account confirmations
and a separately scoped permission grant, would be required for that. This
workflow intentionally does not contain that step.

## Local alternative

Before the workflow is merged and enabled, use the existing Moto suite for
free local API-path testing:

```bash
python -m pip install -r requirements-aws-ha-adapter.txt
python -m pip install -r requirements-aws-ha-adapter-test.txt
python -m unittest tests.test_aws_ec2_fencing_moto -v
```

## References

- [GitHub: Configuring OpenID Connect in AWS](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws)
- [AWS IAM: Configure a role for GitHub OIDC](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_create_for-idp_oidc.html)
- [AWS credentials GitHub Action](https://github.com/aws-actions/configure-aws-credentials)
