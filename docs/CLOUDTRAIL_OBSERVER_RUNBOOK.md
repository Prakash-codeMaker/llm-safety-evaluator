# AWS CloudTrail observer runbook

Status: reference-adapter setup and test plan. This is not a completed AWS staging run or production deployment.

## What this connector does

The GHOSTCAP CloudTrail adapter looks for one configured, successful AWS management event matching one tool call and one resource. It uses the CloudTrail Event History LookupEvents API through a read-only boto3-compatible client. The adapter creates a signed per-call receipt only after it consumes every page and matches the configured event identity.

The adapter is intentionally positive-only. No matching event, an API error, delayed event visibility, ambiguous matches or incomplete pagination returns UNKNOWN. It never treats an empty result as proof that no effect happened.

## Provider limits that matter

CloudTrail Event History:
- covers management events, not data events, Insights events or network activity events;
- is limited to the last 90 days;
- returns events for one AWS account and one Region per lookup;
- accepts only one lookup attribute plus a time range;
- returns up to 50 events per page and uses NextToken for pagination;
- is rate-limited to two lookup requests per second per account and Region;
- may not yet show a recent event because CloudTrail is eventually consistent.

Official references:
- [LookupEvents API](https://docs.aws.amazon.com/awscloudtrail/latest/APIReference/API_LookupEvents.html)
- [Working with Event History and limitations](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/view-cloudtrail-events.html)
- [CloudTrail security best practices](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/best-practices-security.html)

For ongoing records or event types outside Event History, configure and independently validate a CloudTrail trail or event data store. AWS documents CloudTrail log-file integrity validation for trail log files; this adapter does not yet consume or validate that digest/signature chain.

## Install and credentials

Install the optional integration dependency:

~~~bash
python -m pip install -e ".[cloudtrail-observer]"
~~~

Create a dedicated AWS identity for the observer, separate from the agent and from the identity that performs the mutation. Give it only the ability to query the configured Region's event history. A minimal IAM policy shape is:

~~~json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["cloudtrail:LookupEvents"],
      "Resource": "*"
    }
  ]
}
~~~

Use the AWS SDK credential provider chain (for example, an attached workload role or an explicitly assumed role). Do not put AWS credentials in tool arguments, trace payloads or agent-visible configuration. Restrict the observer signing key separately; the agent must never receive it.

## Configure an exact tool binding

The binding is trusted operator configuration. Its resource argument must be an actual argument accepted by the configured AWS API and must resolve to the exact ResourceName value returned by the LookupEvents summary—not agent-supplied descriptive metadata. The summary's ResourceType/ResourceName fields differ from the raw event's optional resources entries, which use type and ARN. AWS's published CreateRole sample uses requestParameters.roleName and responseElements.role.arn but has no raw resources array; this sample therefore binds RoleName and does not require a raw ARN. For another API whose event actually includes raw resources, configure resource_arn_argument and raw_resource_type as an additional identity check. Verify the real event shape in your AWS account before enabling a binding.

~~~python
import boto3
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ghostcap_v06 import (
    CloudTrailManagementEventObserverAdapter,
    CloudTrailToolBinding,
)

region = "us-east-1"
cloudtrail = boto3.client("cloudtrail", region_name=region)
observer_key = Ed25519PrivateKey.generate()  # use an external KMS/HSM-backed signer in production

binding = CloudTrailToolBinding(
    tool="iam.create_role",
    event_source="iam.amazonaws.com",
    event_name="CreateRole",
    resource_type="Role",
    # This is the actual CreateRole API argument; do not add synthetic
    # agent-controlled metadata for the resource identity.
    resource_argument="RoleName",
    account_id="123456789012",
    region=region,
    principal_arn="arn:aws:iam::123456789012:role/ghostcap-agent-execution",
)

observer = CloudTrailManagementEventObserverAdapter(
    cloudtrail,
    tool_bindings={"iam.create_role": binding},
    observer_id="ghostcap-aws-observer-prod",
    key_id="ghostcap-aws-observer-key-1",
    signer=observer_key.sign,
)
~~~

principal_arn may match the event's direct userIdentity ARN or its STS session issuer ARN. For assumed roles, configure the stable IAM role ARN from sessionContext.sessionIssuer.arn, not an ephemeral session ARN. Confirm this against real captured CloudTrail records before rollout.

An adapter instance is restricted to one AWS Region. Create a separate observer client/instance per Region. The adapter serializes and paces requests within one process; a horizontally scaled deployment needs a shared rate limiter because AWS applies its limit per account and Region.

## Call lifecycle

Open the run and checkpoint immediately before the actual tool dispatch:

~~~python
observer.begin_run(run_id=run_id)
checkpoint = observer.begin_call(
    run_id=run_id,
    call_id=call_id,
    tool="iam.create_role",
    arguments={
        "RoleName": role_name,
    },
)
~~~

The captured call event must preserve the actual tool name, arguments and returned state_before snapshot. The captured result object must preserve the AWS SDK ResponseMetadata.RequestId field. CloudTrail's raw requestID must equal this value; without it, or when it does not match, reconciliation returns UNKNOWN. Because ResponseMetadata remains inside the signed result object, the provider request ID is cryptographically bound into the observer receipt. This prevents a different same-principal call against the same resource from being mistaken for this tool call. After the tool returns, reconcile:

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

A verified result contains a signed per-call receipt. Verify it with the observer public key pinned out of band. If the result is UNKNOWN because no event is visible yet, retry complete_call with the same checkpoint and identical captured call/result after an appropriate delay. Do not create a fresh checkpoint for the same call.

finalize_run always returns UNKNOWN for this adapter because Event History provides no GHOSTCAP run-wide source watermark. Do not convert that result into a whole-run PASS.

## Required staging and adversarial checks

Before any pilot:
1. Use a dedicated non-production AWS account and create a test resource through the actual instrumented tool path.
2. Capture the provider's real CloudTrailEvent and Resources shape; verify resource-name and IAM-principal matching before adding a binding.
3. Confirm the observer IAM identity can call LookupEvents but cannot perform the target mutation.
4. Exercise delayed visibility and repeat reconciliation without changing the checkpoint.
5. Test wrong account, Region, event name/source, resource, IAM principal, read-only event, failed API event, duplicate/malformed JSON, conflicting EventId, repeated NextToken, provider throttling, API permission failure and multi-page results.
6. Prove the receipt verifies against a pinned public key and fails if any event/call/result field is changed.
7. Test process restart explicitly: current in-memory checkpoints are lost, so the adapter must return UNKNOWN/reconciliation failure after restart. Durable checkpoint/event-claim storage is a separate required milestone.

## What this adapter does not prove

It does not observe AWS data events, events in other Regions, events outside the 90-day Event History window, or effects in other cloud accounts/providers. It does not prove that CloudTrail captured every relevant action, does not validate S3 trail log-file integrity, does not offer durable replay protection, and does not know that all events for a run have arrived. The current implementation is a bounded positive-evidence reference adapter—not a production AWS audit service.
