# GHOSTCAP v1.7: AWS EC2 former-primary compute fencing

**Status:** concrete AWS EC2 adapter for one compute-fencing control.  
**Depends on:** the provider-neutral recovery controller in v1.6.  
**Does not provide:** a complete AWS HA deployment, network/storage fencing, PostgreSQL promotion, application traffic gating, or production certification.

## What this adapter actually does

The implementation is `integrations/source_observer/aws_ec2_fencing.py`. It implements the v1.6 `FencingAdapter` contract for the single control `aws_ec2_stop_instance`.

It:

1. Verifies the caller's AWS account with STS and verifies the EC2 client's configured region.
2. Resolves only `RecoveryPlan.former_primary_target`; that value must be an EC2 instance ID.
3. Checks exact GHOSTCAP instance tags binding the EC2 instance to the source system and former leader.
4. Requires an EBS root device, EBS-backed block-device mappings, and EBS volumes that are not Multi-Attach and are attached only to the former-primary instance.
5. Calls `StopInstances` without `Force=true`; if the request times out, it reconciles against live instance state rather than assuming the request failed.
6. Waits for the instance to reach `stopped`, then performs a new `DescribeInstances` and `DescribeVolumes` read.
7. Returns a scope-bound proof digest and short-lived evidence. `verify_fence` repeats the live AWS inspection and rejects restart, tag drift, account/region mismatch, or changed storage attachments.

The operation is idempotent through state reconciliation: retrying an already-stopped instance does not issue another stop request. EC2's `StopInstances` API does not accept the controller's idempotency key, so the adapter relies on the live state check and does not claim exactly-once API execution.

## Required resource tags

Apply these exact tags to the former primary EC2 instance:

| Tag | Required value |
|---|---|
| `GhostcapManaged` | `true` |
| `GhostcapRole` | `primary` |
| `GhostcapSourceSystemId` | Exact `RecoveryPlan.source_system_id` |
| `GhostcapLeaderId` | Exact `RecoveryPlan.former_leader_id` |

The target EC2 instance ID must be supplied as `former_primary_target`. The adapter does not discover targets by broad tag search and never stops a standby or a set of instances.

## Install and configure

Install the optional adapter dependency:

    python -m pip install -r requirements-aws-ha-adapter.txt

Create the AWS session from an assumed role, instance profile, or another supported boto3 credential provider. Do not put long-lived access keys in source files or GHOSTCAP audit records.

    import boto3
    from integrations.source_observer.aws_ec2_fencing import (
        AWS_EC2_STOP_INSTANCE,
        AwsEc2StopFence,
    )

    session = boto3.Session(region_name="ap-south-1")
    ec2_fence = AwsEc2StopFence.from_boto3_session(
        session,
        expected_account_id="123456789012",
        expected_region="ap-south-1",
    )

Register the adapter under the exact required fencing-control name:

    fencing_adapters = {
        AWS_EC2_STOP_INSTANCE: ec2_fence,
    }

The recovery plan must use the source ID and former leader ID represented by the EC2 tags, and its `required_fencing_controls` must include `aws_ec2_stop_instance`. The remaining PostgreSQL promotion, GHOSTCAP leadership grant, application write-gate and audit-sink adapters must also be supplied to the v1.6 controller before a recovery can run.

## EBS safety boundary

This adapter rejects instance-store root devices, non-EBS block mappings, EBS Multi-Attach volumes, and volumes whose attachment identity is not exactly the former-primary instance. This matters because EBS Multi-Attach allows a supported volume to be attached to multiple instances, each with read/write access; stopping one instance alone would not fence other attached writers. See [AWS EBS Multi-Attach documentation](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-volumes-multi.html).

The adapter does not inspect or fence EFS, FSx, S3-based write workflows, external databases, shared network storage, other EC2 instances with copied credentials, or application processes running elsewhere. Those write paths require their own independent fencing controls. A positive EC2 stopped-state result is not proof that all application write paths in an arbitrary deployment have been fenced.

## IAM policy guidance

The fencer role should have only:
- `ec2:DescribeInstances` and `ec2:DescribeVolumes` for inspection (AWS EC2 Describe APIs require `Resource: "*"`);
- `ec2:StopInstances` on the exact former-primary instance ARN, preferably constrained by the `GhostcapManaged=true` resource tag; and
- STS caller identity for account verification (the STS `GetCallerIdentity` operation does not require an allow statement).

Do not grant `ec2:StartInstances`, `ec2:TerminateInstances`, `ec2:ModifyInstanceAttribute`, role administration, or broad `ec2:*` permissions to the fencer. The sample policy below must be edited to the actual account, region and instance ID:

    {
      "Version": "2012-10-17",
      "Statement": [
        {
          "Effect": "Allow",
          "Action": ["ec2:DescribeInstances", "ec2:DescribeVolumes"],
          "Resource": "*"
        },
        {
          "Effect": "Allow",
          "Action": "ec2:StopInstances",
          "Resource": "arn:aws:ec2:ap-south-1:123456789012:instance/i-0123456789abcdef0",
          "Condition": {
            "StringEquals": {
              "aws:ResourceTag/GhostcapManaged": "true"
            }
          }
        }
      ]
    }

AWS notes that EC2 `Describe*` APIs do not support resource-level permissions, while `StopInstances` can be scoped to instance ARNs. See [AWS IAM policies for EC2](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/iam-policies-for-amazon-ec2.html).

## Operational behavior and failure handling

- `StopInstances` performs a normal OS shutdown by default. The adapter never sets `Force=true`, because forced stop can bypass filesystem cache and metadata flushing. See [AWS StopInstances API](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_StopInstances.html).
- The API returning a `stopping` transition is not treated as a completed fence. The adapter waits for `stopped` and re-reads live state.
- If the stop request response is ambiguous, the adapter re-queries the instance. A confirmed `stopping` or `stopped` state is reconciled; a still-running instance does not receive a successful evidence record.
- If the waiter times out, state remains transitional, the instance restarts, or the account/region/tag/storage check fails, the controller receives an exception or failed verification and blocks promotion.
- The controller re-verifies this fence after promotion and immediately before opening the new leader's write gate. The evidence TTL must be set to cover the expected recovery duration; the default is 30 minutes.
- The fencer role intentionally cannot start the old instance. Rejoining a fenced former primary requires a separate, reviewed operator process and a fresh leadership epoch.

## Tests and limitations

Run deterministic adapter tests without AWS credentials:

    python -m unittest tests.test_aws_ec2_fencing -v

The tests use injected fake EC2 and STS clients. They cover normal stop, already-stopped retries, an ambiguous stop timeout, a waiter timeout, tag/account/region mismatch, instance-store devices, Multi-Attach, attachment mismatch, restart detection and unsupported controls.

These tests do not call AWS or prove behavior in a live account. Before production, test in an isolated AWS account/VPC with a disposable EC2 primary and verify CloudTrail, account/region boundaries, instance tags, IAM conditions, EBS topology, stop/waiter timeouts, network partitions, and every non-EC2 write path. Keep human approval and manual failover enabled until independent review passes.

## AWS references

- [StopInstances API](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_StopInstances.html)
- [Boto3 stop_instances](https://docs.aws.amazon.com/boto3/latest/reference/services/ec2/client/stop_instances.html)
- [EC2 IAM policies](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/iam-policies-for-amazon-ec2.html)
- [EBS Multi-Attach](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-volumes-multi.html)
