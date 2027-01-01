#!/usr/bin/env python3
"""Reject an existing inline IAM policy name before Terraform applies a staging stack.

The Terraform aws_iam_role_policy resource ultimately calls PutRolePolicy,
which adds or updates the named inline policy. This check prevents an ordinary
name collision from overwriting a policy that was already attached to the
observer role. The preflight fails closed on incomplete or malformed output.
"""
from __future__ import annotations

import argparse
import json
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy-name", required=True)
    args = parser.parse_args()

    if not args.policy_name or args.policy_name.strip() != args.policy_name:
        print("FAIL expected inline policy name must be non-empty and trimmed", file=sys.stderr)
        return 1

    try:
        response = json.load(sys.stdin)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        print(f"FAIL IAM ListRolePolicies output is not valid JSON: {exc}", file=sys.stderr)
        return 1

    if not isinstance(response, dict):
        print("FAIL IAM ListRolePolicies response must be a JSON object", file=sys.stderr)
        return 1

    names = response.get("PolicyNames")
    if not isinstance(names, list) or any(
        not isinstance(name, str) or not name for name in names
    ):
        print("FAIL IAM ListRolePolicies response must contain a valid PolicyNames list", file=sys.stderr)
        return 1

    if response.get("IsTruncated") is True or response.get("Marker"):
        print("FAIL IAM ListRolePolicies response is incomplete; refusing to assume the name is unused", file=sys.stderr)
        return 1

    if args.policy_name in names:
        print(
            f"FAIL inline policy {args.policy_name!r} already exists on the observer role; "
            "refusing a staging plan that could update it",
            file=sys.stderr,
        )
        return 1

    print(f"PASS inline policy name {args.policy_name!r} is not currently attached to the observer role")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
