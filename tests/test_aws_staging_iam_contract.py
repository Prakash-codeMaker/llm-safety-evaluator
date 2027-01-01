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


def _terraform_block(source: str, declaration: str) -> str:
    """Extract one named Terraform block without parsing HCL strings as braces."""
    match = re.search(
        r"(?m)^" + re.escape(declaration) + r"\s*\{",
        source,
    )
    if match is None:
        raise AssertionError(f"Terraform block {declaration!r} is missing")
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


class AWSAnchorBucketPolicyContractTests(unittest.TestCase):
    """Guard the WORM bucket's resource policy and encryption/lock posture."""

    @classmethod
    def setUpClass(cls):
        cls.source = TERRAFORM.read_text(encoding="utf-8")
        cls.policy = _terraform_block(
            cls.source,
            'data "aws_iam_policy_document" "cloudtrail_anchor"',
        )

    def test_bucket_policy_denies_insecure_transport_and_all_object_deletion(self):
        transport = _statement(self.policy, "DenyInsecureTransport")
        self.assertRegex(transport, r'\beffect\s*=\s*"Deny"')
        self.assertEqual(_array_values(transport, "actions"), {"s3:*"})
        self.assertIn("aws_s3_bucket.cloudtrail_anchor.arn", transport)
        self.assertIn("cloudtrail_anchor.arn}/*", transport)
        self.assertIn('test = "Bool"', _normalise(transport))
        self.assertIn('variable = "aws:SecureTransport"', _normalise(transport))
        self.assertIn('values = ["false"]', _normalise(transport))

        deletion = _statement(self.policy, "DenyObjectDeletion")
        self.assertRegex(deletion, r'\beffect\s*=\s*"Deny"')
        self.assertEqual(
            _array_values(deletion, "actions"),
            {"s3:DeleteObject", "s3:DeleteObjectVersion"},
        )
        normalized = _normalise(deletion)
        self.assertIn("cloudtrail_anchor.arn", normalized)
        self.assertIn("object_prefix", normalized)

    def test_bucket_policy_requires_conditional_anchor_puts(self):
        conditional = _statement(self.policy, "DenyUnconditionalAnchorWrites")
        self.assertRegex(conditional, r'\beffect\s*=\s*"Deny"')
        self.assertEqual(_array_values(conditional, "actions"), {"s3:PutObject"})
        normalized = _normalise(conditional)
        self.assertIn('test = "Null"', normalized)
        self.assertIn('variable = "s3:if-none-match"', normalized)
        self.assertIn('values = ["true"]', normalized)
        self.assertIn("cloudtrail_anchor.arn", normalized)
        self.assertIn("object_prefix", normalized)

    def test_bucket_policy_scopes_claim_access_to_the_observer_and_anchor_prefix(self):
        claims = _statement(self.policy, "AllowObserverReadAndWriteClaims")
        self.assertRegex(claims, r'\beffect\s*=\s*"Allow"')
        self.assertEqual(
            _array_values(claims, "actions"),
            {
                "s3:PutObject",
                "s3:GetObject",
                "s3:GetObjectRetention",
                "s3:PutObjectRetention",
            },
        )
        normalized = _normalise(claims)
        self.assertIn('type = "AWS"', normalized)
        self.assertIn("identifiers = [var.observer_role_arn]", normalized)
        self.assertIn("cloudtrail_anchor.arn", normalized)
        self.assertIn("object_prefix", normalized)

    def test_bucket_requires_versioning_compliance_lock_public_block_and_encryption(self):
        bucket = _terraform_block(
            self.source,
            'resource "aws_s3_bucket" "cloudtrail_anchor"',
        )
        self.assertIn("force_destroy = false", _normalise(bucket))

        versioning = _terraform_block(
            self.source,
            'resource "aws_s3_bucket_versioning" "cloudtrail_anchor"',
        )
        self.assertIn('status = "Enabled"', _normalise(versioning))

        object_lock = _terraform_block(
            self.source,
            'resource "aws_s3_bucket_object_lock_configuration" "cloudtrail_anchor"',
        )
        normalized_lock = _normalise(object_lock)
        self.assertIn('object_lock_enabled = "Enabled"', normalized_lock)
        self.assertIn('mode = "COMPLIANCE"', normalized_lock)
        self.assertIn("days = var.object_lock_retention_days", normalized_lock)

        public_access = _terraform_block(
            self.source,
            'resource "aws_s3_bucket_public_access_block" "cloudtrail_anchor"',
        )
        normalized_public = _normalise(public_access)
        for field in (
            "block_public_acls",
            "block_public_policy",
            "ignore_public_acls",
            "restrict_public_buckets",
        ):
            self.assertIn(f"{field} = true", normalized_public)

        encryption = _terraform_block(
            self.source,
            'resource "aws_s3_bucket_server_side_encryption_configuration" "cloudtrail_anchor"',
        )
        self.assertIn('sse_algorithm = "AES256"', _normalise(encryption))


if __name__ == "__main__":
    unittest.main()
