# GHOSTCAP v1.8: Controlled AWS EC2 live-fencing drill kit

**Status:** guarded operator CLI and deterministic mocked-API tests.  
**Depends on:** v1.6 HA recovery controller and v1.7 AWS EC2 compute-fencing adapter.  
**Not:** an automated production failover or a live AWS test already executed.

## Safety defaults

The tool is `tools/ghostcap_aws_ec2_live_fence_drill.py`.

- Without `--execute-stop`, it performs read-only STS/EC2 preflight.
- A state-changing stop requires both `--confirm-instance-id` and `--confirm-account-id` to exactly match the specified target/account.
- The target must have `GhostcapDrillAllowed=true` and `GhostcapEnvironment=test`, in addition to the normal GHOSTCAP source/leader tags.
- Auto Scaling-managed instances, spot instances, instance-store roots, stop-protected instances, Multi-Attach volumes, and ambiguous EBS attachments are rejected.
- The AWS adapter rechecks the drill-only tags and stop-protection state immediately before the stop request.
- The tool never launches, starts, reboots, terminates, force-stops, modifies IAM, changes security groups, or opens a write gate.
- It does not automatically restart the instance. Restart is a separate operator action after evidence review.

Do not point the command at any production, shared-service, or unauthorized instance.

## 1. Prepare one disposable test instance

Use an isolated AWS test account and disposable VPC. Create a small EBS-backed EC2 instance manually through your approved provisioning process. Do not place it in an Auto Scaling group. Do not attach Multi-Attach EBS volumes or shared storage. Do not run business data on it.

Apply these tags:

| Tag | Value |
|---|---|
| `GhostcapManaged` | `true` |
| `GhostcapRole` | `primary` |
| `GhostcapSourceSystemId` | `ghostcap-postgres-pgoutput:aws-drill` |
| `GhostcapLeaderId` | `primary-drill-a` |
| `GhostcapDrillAllowed` | `true` |
| `GhostcapEnvironment` | `test` |

Leave API stop protection disabled for this disposable target. The tool checks this setting but does not change it.

## 2. Create a restricted drill role

Use an assumed role or instance profile. Avoid long-lived user access keys. Attach a narrowly scoped policy, substituting your account, Region and exact test instance ID:

    {
      "Version": "2012-10-17",
      "Statement": [
        {
          "Sid": "ReadOnlyPreflight",
          "Effect": "Allow",
          "Action": [
            "ec2:DescribeInstances",
            "ec2:DescribeInstanceAttribute",
            "ec2:DescribeVolumes"
          ],
          "Resource": "*"
        },
        {
          "Sid": "StopOnlyTaggedDrillInstance",
          "Effect": "Allow",
          "Action": "ec2:StopInstances",
          "Resource": "arn:aws:ec2:ap-south-1:123456789012:instance/i-0123456789abcdef0",
          "Condition": {
            "StringEquals": {
              "aws:ResourceTag/GhostcapDrillAllowed": "true",
              "aws:ResourceTag/GhostcapEnvironment": "test"
            }
          }
        },
        {
          "Sid": "ReadRegionalManagementEvents",
          "Effect": "Allow",
          "Action": "cloudtrail:LookupEvents",
          "Resource": "*"
        }
      ]
    }

The role intentionally has no `ec2:StartInstances`, `ec2:TerminateInstances`, `ec2:ModifyInstanceAttribute`, IAM administration, or broad EC2 write permissions. EC2 Describe APIs require wildcard resource scope because they do not support resource-level permissions. The stop action is restricted to the one instance ARN and test tags. AWS references: [EC2 IAM policies](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/iam-policies-for-amazon-ec2.html) and [CloudTrail LookupEvents](https://docs.aws.amazon.com/awscloudtrail/latest/APIReference/API_LookupEvents.html).

## 3. Install and authenticate

    python -m pip install -r requirements-aws-ha-adapter.txt
    aws sts get-caller-identity

Use your approved SSO or role-assumption flow. Confirm that the returned account is the disposable test account. Configure the boto3 credential chain for the same profile/role. Do not put secrets in shell history, source code or the report.

## 4. Run read-only preflight first

From the repository root:

    python tools/ghostcap_aws_ec2_live_fence_drill.py \\
      --instance-id i-0123456789abcdef0 \\
      --expected-account-id 123456789012 \\
      --region ap-south-1 \\
      --source-system-id ghostcap-postgres-pgoutput:aws-drill \\
      --former-leader-id primary-drill-a \\
      --request-id aws-live-drill-001

This mode does not call `StopInstances`. Review the JSON report and confirm the exact account, Region, instance ID, required tags, EBS volume IDs, non-ASG status and disabled stop protection.

## 5. Execute only after reviewing the preflight

The stop operation requires the same exact instance and account to be explicitly repeated:

    python tools/ghostcap_aws_ec2_live_fence_drill.py \\
      --instance-id i-0123456789abcdef0 \\
      --expected-account-id 123456789012 \\
      --region ap-south-1 \\
      --source-system-id ghostcap-postgres-pgoutput:aws-drill \\
      --former-leader-id primary-drill-a \\
      --request-id aws-live-drill-001 \\
      --execute-stop \\
      --confirm-instance-id i-0123456789abcdef0 \\
      --confirm-account-id 123456789012

The utility stops the instance through the AWS adapter, waits for and re-reads the stopped state, then polls CloudTrail for the exact `StopInstances` event affecting that instance. CloudTrail event history is regional and event visibility may lag the EC2 state transition. If the instance is verified stopped but CloudTrail does not appear before the polling limit, the report records this and the instance remains stopped. Do not rerun with a new request ID just to make the event appear.

## 6. Verify the evidence

Review `ghostcap-aws-ec2-live-fence-drill-report.json` and independently run:

    aws ec2 describe-instances --region ap-south-1 --instance-ids i-0123456789abcdef0
    aws ec2 describe-volumes --region ap-south-1 --volume-ids vol-0123456789abcdef0
    aws cloudtrail lookup-events --region ap-south-1 --lookup-attributes AttributeKey=EventName,AttributeValue=StopInstances

Confirm the account, Region and instance ID; EC2 stopped state; exact EBS volume attachments; and the CloudTrail event's instance ID and caller/assumed-role identity. Preserve the proof digest and request IDs in the report.

CloudTrail Event History supports regional management-event lookup over the recent 90-day period; it is not a substitute for an organization trail or tamper-resistant long-term audit archive. See [Viewing recent management events with AWS CLI](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/view-cloudtrail-events-cli.html).

## 7. End the drill safely

The fencer cannot start the instance. After evidence is collected and approved, a separate authorized operator may start the disposable instance through the normal AWS console or an approved recovery role. Confirm health and remove the drill resource when complete. Never grant the fencer role start/terminate permissions to make cleanup convenient.

## Failure states

| Result | Meaning | Action |
|---|---|---|
| `preflight_passed_no_changes_made` | Read-only checks passed; no stop attempted | Review target; separately approve execution |
| `fence_verified_and_cloudtrail_confirmed` | Stop and live verification succeeded; CloudTrail event found | Preserve report; operator handles restart |
| `instance_stopped_cloudtrail_event_not_yet_visible` | Stop verified, CloudTrail event not yet found | Keep instance stopped; investigate event visibility |
| `instance_stopped_cloudtrail_lookup_failed` | Stop verified; CloudTrail query failed | Keep instance stopped; verify event manually |
| `failed_closed` | Preflight, stop, or verification failed | Do not infer successful fencing; inspect actual AWS state |

## What this drill does not prove

One EC2 instance stop does not fence shared storage, other hosts with copied credentials, external databases, serverless writers, application proxies, or alternate network paths. This drill validates only the EC2 compute stop adapter for one isolated target. It does not validate PostgreSQL promotion, GHOSTCAP grant issuance, an application write gate, complete split-brain prevention, or production readiness.
