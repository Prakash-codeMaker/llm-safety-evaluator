terraform {
  required_version = ">= 1.11.0"

  # Production/staging state must use a separately protected S3 backend.
  backend "s3" {}

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.75.0, < 7.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}


locals {
  observer_role_name = element(reverse(split("/", var.observer_role_arn)), 0)
}

resource "aws_dynamodb_table" "cloudtrail_control_plane" {
  name                        = var.control_plane_table_name
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "PK"
  range_key                   = "SK"
  deletion_protection_enabled = true

  attribute {
    name = "PK"
    type = "S"
  }

  attribute {
    name = "SK"
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled = true
  }

  tags = {
    ManagedBy = "Terraform"
    Purpose   = "GHOSTCAP shared CloudTrail checkpoints and rate reservations"
  }

  lifecycle {
    prevent_destroy = true
  }
}

data "aws_iam_policy_document" "cloudtrail_control_plane" {
  statement {
    sid    = "AllowObserverSharedCheckpointsAndRateSlots"
    effect = "Allow"

    actions = [
      "dynamodb:DescribeTable",
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:Scan",
    ]

    resources = [aws_dynamodb_table.cloudtrail_control_plane.arn]
  }

  # LookupEvents is a read-only CloudTrail API action. AWS does not define
  # a resource type for this action, so IAM requires Resource = "*".
  statement {
    sid       = "AllowObserverCloudTrailEventHistoryRead"
    effect    = "Allow"
    actions   = ["cloudtrail:LookupEvents"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [var.aws_region]
    }
  }
}

resource "aws_iam_role_policy" "cloudtrail_control_plane" {
  name   = "ghostcap-cloudtrail-shared-control-plane"
  role   = local.observer_role_name
  policy = data.aws_iam_policy_document.cloudtrail_control_plane.json
}

resource "aws_s3_bucket" "cloudtrail_anchor" {
  bucket        = var.bucket_name
  force_destroy = false

  tags = {
    ManagedBy = "Terraform"
    Purpose   = "GHOSTCAP CloudTrail immutable event and call claims"
  }
}

resource "aws_s3_bucket_public_access_block" "cloudtrail_anchor" {
  bucket                  = aws_s3_bucket.cloudtrail_anchor.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "cloudtrail_anchor" {
  bucket = aws_s3_bucket.cloudtrail_anchor.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_object_lock_configuration" "cloudtrail_anchor" {
  bucket              = aws_s3_bucket.cloudtrail_anchor.id
  object_lock_enabled = "Enabled"

  rule {
    default_retention {
      mode = "COMPLIANCE"
      days = var.object_lock_retention_days
    }
  }

  depends_on = [aws_s3_bucket_versioning.cloudtrail_anchor]
}

resource "aws_s3_bucket_server_side_encryption_configuration" "cloudtrail_anchor" {
  bucket = aws_s3_bucket.cloudtrail_anchor.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

data "aws_iam_policy_document" "cloudtrail_anchor" {
  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    actions = ["s3:*"]

    resources = [
      aws_s3_bucket.cloudtrail_anchor.arn,
      "${aws_s3_bucket.cloudtrail_anchor.arn}/*",
    ]

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  statement {
    sid    = "DenyObjectDeletion"
    effect = "Deny"

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    actions = [
      "s3:DeleteObject",
      "s3:DeleteObjectVersion",
    ]

    resources = ["${aws_s3_bucket.cloudtrail_anchor.arn}/${var.object_prefix}/*"]
  }

  statement {
    sid    = "DenyUnconditionalAnchorWrites"
    effect = "Deny"

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.cloudtrail_anchor.arn}/${var.object_prefix}/*"]

    condition {
      test     = "Null"
      variable = "s3:if-none-match"
      values   = ["true"]
    }
  }

  statement {
    sid    = "AllowObserverReadAndWriteClaims"
    effect = "Allow"

    principals {
      type        = "AWS"
      identifiers = [var.observer_role_arn]
    }

    actions = [
      "s3:PutObject",
      "s3:GetObject",
      "s3:GetObjectRetention",
      "s3:PutObjectRetention",
    ]

    resources = ["${aws_s3_bucket.cloudtrail_anchor.arn}/${var.object_prefix}/*"]
  }
}

resource "aws_s3_bucket_policy" "cloudtrail_anchor" {
  bucket = aws_s3_bucket.cloudtrail_anchor.id
  policy = data.aws_iam_policy_document.cloudtrail_anchor.json

  depends_on = [
    aws_s3_bucket_public_access_block.cloudtrail_anchor,
    aws_s3_bucket_object_lock_configuration.cloudtrail_anchor,
  ]
}
