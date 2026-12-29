# Deploy the GHOSTCAP read-only OIDC role with CloudFormation

This template creates one IAM role. It does **not** create an EC2 instance,
VPC, EBS volume, CloudTrail trail, or GitHub variable.

## Prerequisite: GitHub OIDC provider

In the target AWS account, verify that the IAM OIDC provider exists:

`https://token.actions.githubusercontent.com`

Its audience/client ID must include `sts.amazonaws.com`. If it is already
present, reuse it. Do not attempt to create a duplicate.

## Deploy the role

Download `infra/aws/ghostcap-read-only-preflight-role.yaml` and run:

```bash
aws cloudformation deploy \
  --template-file ghostcap-read-only-preflight-role.yaml \
  --stack-name ghostcap-read-only-preflight \
  --capabilities CAPABILITY_NAMED_IAM \
  --region <AWS_REGION>
```

This deployment creates only an IAM role with:
- A GitHub OIDC trust policy restricted to this repository and the exact
  `ghostcap/v1.8-aws-live-fence-drill` branch.
- A 1-hour maximum role session.
- `ec2:DescribeInstances`, `ec2:DescribeInstanceAttribute`,
  `ec2:DescribeVolumes`, and `sts:GetCallerIdentity` permissions only.

It has no `ec2:StopInstances`, `ec2:StartInstances`, `ec2:TerminateInstances`,
IAM-write, or other infrastructure mutation permissions.

If the stack name already exists, CloudFormation updates that stack. Review
its change set before approving an update. Use a dedicated stack name rather
than overwriting an unrelated stack.

## Get the role ARN

```bash
aws cloudformation describe-stacks \
  --stack-name ghostcap-read-only-preflight \
  --query "Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue | [0]" \
  --output text \
  --region <AWS_REGION>
```

Copy the resulting ARN (it is not a secret) into GitHub repository settings:

Settings → Secrets and variables → Actions → Variables → New repository
variable

- Name: `GHOSTCAP_AWS_DRILL_ROLE_ARN`
- Value: the returned role ARN

No AWS access keys or secret keys should be created or stored in GitHub.

## Important current rollout constraint

The manually dispatched workflow is in the GHOSTCAP feature branch. GitHub
requires a `workflow_dispatch` workflow to be present on the repository's
default branch before it can be dispatched. The GHOSTCAP PRs #124–#128 are
still a draft dependency stack. Do not bypass or merge them out of order just
to expose the workflow. After the normal reviewed merge sequence places the
workflow on the default branch, dispatch it from
`ghostcap/v1.8-aws-live-fence-drill`.

## Verify the role before dispatch

```bash
aws iam get-role --role-name ghostcap-read-only-preflight-ReadOnlyPreflight
```

The stack's role name is derived from the stack name. Confirm its trust policy
contains only the two exact OIDC subject values for this repository branch.

## Scope

This role is for the read-only preflight only. It cannot execute the GHOSTCAP
EC2 stop drill. A future stop test must be separately reviewed and use a
different role with a tightly scoped, explicit state-changing permission.
