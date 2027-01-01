"""Keep the read-only AWS staging verifier and observer IAM policy in sync.

This is a static, credential-free contract test. It parses the verifier's
boto3 client calls and the relevant Terraform policy statements; it never
contacts AWS or evaluates/applies Terraform.
"""
from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TERRAFORM = ROOT / "infra" / "cloudtrail-anchor" / "main.tf"
VERIFIER = (
    ROOT
    / "infra"
    / "cloudtrail-anchor"
    / "scripts"
    / "verify-aws-staging.py"
)


def _matching_brace(source: str, opening_brace: int) -> int:
    """Return the closing brace, ignoring braces inside HCL strings/comments."""
    depth = 0
    in_string = False
    escaped = False
    line_comment = False
    block_comment = False
    index = opening_brace

    while index < len(source):
        char = source[index]
        following = source[index + 1] if index + 1 < len(source) else ""

        if line_comment:
            if char == "\n":
                line_comment = False
        elif block_comment:
            if char == "*" and following == "/":
                block_comment = False
                index += 1
        elif in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == "#":
            line_comment = True
        elif char == "/" and following == "/":
            line_comment = True
            index += 1
        elif char == "/" and following == "*":
            block_comment = True
            index += 1
        elif char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index

        index += 1

    raise AssertionError("unterminated Terraform block")


def _policy_document(source: str) -> str:
    match = re.search(
        r'(?m)^data\s+"aws_iam_policy_document"\s+"cloudtrail_control_plane"\s*\{',
        source,
    )
    if match is None:
        raise AssertionError("cloudtrail_control_plane IAM policy document is missing")
    opening = source.index("{", match.start(), match.end())
    return source[match.start() : _matching_brace(source, opening) + 1]


def _statement(policy: str, sid: str) -> str:
    for match in re.finditer(r"(?m)^[ \t]*statement[ \t]*\{", policy):
        opening = policy.index("{", match.start(), match.end())
        body = policy[match.start() : _matching_brace(policy, opening) + 1]
        sid_match = re.search(r'\bsid\s*=\s*"([^"]+)"', body)
        if sid_match is not None and sid_match.group(1) == sid:
            return body
    raise AssertionError(f"Terraform IAM statement {sid!r} is missing")


def _array_values(block: str, attribute: str) -> set[str]:
    match = re.search(
        rf"\b{re.escape(attribute)}\s*=\s*\[(.*?)\]",
        block,
        re.DOTALL,
    )
    if match is None:
        raise AssertionError(f"{attribute} array is missing")
    return set(re.findall(r'"([^"]+)"', match.group(1)))


def _normalise(block: str) -> str:
    return re.sub(r"\s+", " ", block).strip()


def _verifier_client_calls(source: str) -> set[tuple[str, str]]:
    """Find boto3 service-client method calls in the verifier using Python AST."""
    tree = ast.parse(source)
    client_names: dict[str, str] = {}

    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = node.value
        if not (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and value.func.attr == "client"
            and value.args
            and isinstance(value.args[0], ast.Constant)
            and isinstance(value.args[0].value, str)
        ):
            continue

        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                client_names[target.id] = value.args[0].value

    calls: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in client_names
        ):
            calls.add((client_names[node.func.value.id], node.func.attr))
    return calls


class AWSStagingIAMContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.terraform_source = TERRAFORM.read_text(encoding="utf-8")
        cls.verifier_source = VERIFIER.read_text(encoding="utf-8")
        cls.policy = _policy_document(cls.terraform_source)

    def test_verifier_sdk_calls_are_explicit_and_mapped_to_iam_actions(self):
        expected_calls = {
            ("sts", "get_caller_identity"),
            ("cloudtrail", "lookup_events"),
            ("s3", "get_bucket_location"),
            ("s3", "get_bucket_versioning"),
            ("s3", "get_object_lock_configuration"),
            ("s3", "get_public_access_block"),
            ("s3", "get_bucket_encryption"),
            ("dynamodb", "describe_table"),
            ("dynamodb", "describe_continuous_backups"),
        }
        calls = _verifier_client_calls(self.verifier_source)
        self.assertEqual(calls, expected_calls)

        api_to_iam = {
            ("cloudtrail", "lookup_events"): "cloudtrail:LookupEvents",
            ("s3", "get_bucket_location"): "s3:GetBucketLocation",
            ("s3", "get_bucket_versioning"): "s3:GetBucketVersioning",
            ("s3", "get_object_lock_configuration"): (
                "s3:GetBucketObjectLockConfiguration"
            ),
            ("s3", "get_public_access_block"): "s3:GetBucketPublicAccessBlock",
            ("s3", "get_bucket_encryption"): "s3:GetEncryptionConfiguration",
            ("dynamodb", "describe_table"): "dynamodb:DescribeTable",
            ("dynamodb", "describe_continuous_backups"): (
                "dynamodb:DescribeContinuousBackups"
            ),
        }
        self.assertEqual(set(calls) - {("sts", "get_caller_identity")}, set(api_to_iam))
        required_actions = set(api_to_iam.values())

        bucket_read = _statement(
            self.policy,
            "AllowObserverReadAnchorBucketSecurityConfiguration",
        )
        bucket_actions = _array_values(bucket_read, "actions")
        expected_bucket_actions = {
            "s3:GetBucketLocation",
            "s3:GetBucketVersioning",
            "s3:GetBucketObjectLockConfiguration",
            "s3:GetBucketPublicAccessBlock",
            "s3:GetEncryptionConfiguration",
        }
        self.assertEqual(bucket_actions, expected_bucket_actions)
        self.assertRegex(bucket_read, r'\beffect\s*=\s*"Allow"')
        self.assertIn(
            "resources = [aws_s3_bucket.cloudtrail_anchor.arn]",
            _normalise(bucket_read),
        )

        table_read = _statement(
            self.policy,
            "AllowObserverSharedCheckpointsAndRateSlots",
        )
        table_actions = _array_values(table_read, "actions")
        self.assertTrue(
            {"dynamodb:DescribeTable", "dynamodb:DescribeContinuousBackups"}
            <= table_actions
        )
        self.assertRegex(table_read, r'\beffect\s*=\s*"Allow"')
        self.assertIn(
            "resources = [aws_dynamodb_table.cloudtrail_control_plane.arn]",
            _normalise(table_read),
        )

        history_read = _statement(
            self.policy,
            "AllowObserverCloudTrailEventHistoryRead",
        )
        self.assertEqual(
            _array_values(history_read, "actions"),
            {"cloudtrail:LookupEvents"},
        )
        self.assertIn('resources = ["*"]', _normalise(history_read))
        self.assertIn('variable = "aws:RequestedRegion"', _normalise(history_read))
        self.assertIn("values = [var.aws_region]", _normalise(history_read))

        granted_actions = set(
            action
            for match in re.finditer(
                r"\bactions\s*=\s*\[(.*?)\]",
                self.policy,
                re.DOTALL,
            )
            for action in re.findall(r'"([^"]+)"', match.group(1))
        )
        self.assertTrue(required_actions <= granted_actions)

    def test_observer_control_plane_policy_has_no_admin_or_delete_grants(self):
        granted_actions = {
            action
            for match in re.finditer(
                r"\bactions\s*=\s*\[(.*?)\]",
                self.policy,
                re.DOTALL,
            )
            for action in re.findall(r'"([^"]+)"', match.group(1))
        }
        forbidden = {
            "*",
            "s3:*",
            "dynamodb:*",
            "iam:*",
            "cloudtrail:*",
            "s3:DeleteObject",
            "s3:DeleteObjectVersion",
            "s3:PutBucketPolicy",
            "s3:PutBucketAcl",
            "s3:PutBucketPublicAccessBlock",
            "s3:PutBucketVersioning",
            "s3:PutBucketEncryption",
            "s3:PutBucketObjectLockConfiguration",
            "s3:BypassGovernanceRetention",
            "dynamodb:DeleteItem",
            "dynamodb:DeleteTable",
            "dynamodb:CreateTable",
            "iam:PassRole",
            "iam:PutRolePolicy",
            "iam:AttachRolePolicy",
        }
        self.assertFalse(forbidden & granted_actions)


if __name__ == "__main__":
    unittest.main()
