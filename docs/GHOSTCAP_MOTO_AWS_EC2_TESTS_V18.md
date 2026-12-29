# GHOSTCAP v1.8 — Moto-backed AWS EC2 API tests

## Purpose

The AWS EC2 fencing adapter has two complementary test layers:

1. Deterministic fake-client tests in `tests/test_aws_ec2_fencing.py`, including
   fail-closed cases that are difficult to construct through an emulator.
2. Moto-backed integration tests in `tests/test_aws_ec2_fencing_moto.py`.
   These use actual Boto3 EC2 and STS clients while Moto intercepts the API
   calls inside the test process.

The Moto suite launches a disposable simulated EBS-backed instance, applies
GHOSTCAP drill tags, checks the AWS account and Region, inspects EBS attachments,
and exercises the adapter's stop-and-verify path. Negative cases cover account
mismatch, missing drill authorization, stop protection, and a leader-tag
mismatch. Negative cases verify that the simulated instance remains running.

## Run locally — no AWS account or billable resources

Install the optional adapter and test dependencies:

```bash
python -m pip install -r requirements-aws-ha-adapter.txt
python -m pip install -r requirements-aws-ha-adapter-test.txt
```

Run the Moto-backed suite:

```bash
python -m unittest tests.test_aws_ec2_fencing_moto -v
```

Run the original deterministic adapter tests as well:

```bash
python -m unittest tests.test_aws_ec2_fencing -v
```

The test suite supplies dummy credentials to Boto3 for Moto's in-process
interceptors. They are not AWS credentials. No AWS endpoint is contacted and
no real EC2 instance, EBS volume, CloudTrail trail, or account is created.

Moto currently leaves the `MultiAttachEnabled` field unset on the default
`gp2` root volume it creates for a simulated instance. The test-only
`MotoEc2ClientCompatibility` shim maps that known non-Multi-Attach volume type
to the AWS-documented value `false`; it does not change the GHOSTCAP adapter's
fail-closed handling of an unknown value. All other EC2 and STS calls continue
through Boto3 and Moto.

## What Moto validates

- Boto3 client construction and the adapter's EC2/STS API request/response path.
- AWS account identity, expected Region, exact instance targeting, and required
  GHOSTCAP tags as represented by the emulator.
- EBS-backed instance and volume inventory handling.
- Stop-protection checks and fail-closed behaviour before a stop request.
- The adapter's stop, waiter, fresh describe, evidence creation, and evidence
  verification path against the emulated service.

## What Moto does not prove

Moto is an AWS API emulator, not AWS infrastructure. Passing these tests does
not prove real IAM policy behaviour, hardware-level or control-plane fencing,
EC2 propagation timing, the absence of alternate writers, shared-storage
isolation, real EBS attachment edge cases, CloudTrail delivery/retention, or
production account configuration.

The existing guarded live-drill CLI remains read-only by default and is the
separate route for an operator-approved test in a dedicated AWS test account.
Never treat Moto results as proof that a real former primary has been fenced.
