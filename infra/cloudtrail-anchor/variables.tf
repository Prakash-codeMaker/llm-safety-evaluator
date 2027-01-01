variable "aws_region" {
  description = "AWS Region for the Object Lock bucket."
  type        = string
}

variable "bucket_name" {
  description = "Globally unique S3 bucket name dedicated to GHOSTCAP claims."
  type        = string
}

variable "observer_role_arn" {
  description = "Dedicated observer IAM role allowed to write/read immutable claims."
  type        = string
}

variable "object_prefix" {
  description = "Only this prefix is writable by the observer."
  type        = string
  default     = "ghostcap/cloudtrail/v1"

  validation {
    condition     = length(trim(var.object_prefix, "/")) > 0 && !strcontains(var.object_prefix, "..")
    error_message = "object_prefix must be a non-empty safe relative prefix."
  }
}

variable "object_lock_retention_days" {
  description = "COMPLIANCE retention. Must match S3ObjectLockCloudTrailAnchor.retention_days."
  type        = number
  default     = 3650

  validation {
    condition     = var.object_lock_retention_days >= 1 && var.object_lock_retention_days <= 36500 && floor(var.object_lock_retention_days) == var.object_lock_retention_days
    error_message = "object_lock_retention_days must be a whole number from 1 through 36500."
  }
}


variable "control_plane_table_name" {
  description = "Regional DynamoDB table for shared CloudTrail checkpoints and account/Region rate reservations."
  type        = string
  default     = "ghostcap-cloudtrail-control"

  validation {
    condition     = length(var.control_plane_table_name) >= 3 && length(var.control_plane_table_name) <= 255 && can(regex("^[A-Za-z0-9_.-]+$", var.control_plane_table_name))
    error_message = "control_plane_table_name must be 3-255 characters and contain only letters, digits, dot, underscore or hyphen."
  }
}


variable "cloudtrail_digest_source" {
  description = "Optional, read-only source trail configuration for validating CloudTrail signed digest chains."
  type = object({
    trail_arn     = string
    account_id    = string
    region           = string
    bucket_arn       = string
    s3_bucket_region = optional(string)
    object_prefix = optional(string, "")
    kms_key_arn   = optional(string)
  })
  default = null

  validation {
    condition = var.cloudtrail_digest_source == null ? true : (
      can(regex("^[0-9]{12}$", var.cloudtrail_digest_source.account_id)) &&
      can(regex("^[a-z]{2}(-gov)?-[a-z]+-[0-9]$", var.cloudtrail_digest_source.region)) &&
      (
        var.cloudtrail_digest_source.s3_bucket_region == null ? true :
        can(regex("^[a-z]{2}(-gov)?-[a-z]+-[0-9]$", var.cloudtrail_digest_source.s3_bucket_region))
      ) &&
      can(regex(
        "^arn:[^:]+:cloudtrail:${var.cloudtrail_digest_source.region}:${var.cloudtrail_digest_source.account_id}:trail/.+$",
        var.cloudtrail_digest_source.trail_arn
      )) &&
      can(regex("^arn:[^:]+:s3:::[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", var.cloudtrail_digest_source.bucket_arn)) &&
      !startswith(var.cloudtrail_digest_source.object_prefix, "/") &&
      !strcontains(var.cloudtrail_digest_source.object_prefix, "..") &&
      (
        var.cloudtrail_digest_source.kms_key_arn == null ? true : can(regex(
          "^arn:[^:]+:kms:${var.cloudtrail_digest_source.s3_bucket_region == null ? var.cloudtrail_digest_source.region : var.cloudtrail_digest_source.s3_bucket_region}:${var.cloudtrail_digest_source.account_id}:key/[A-Fa-f0-9-]+$",
          var.cloudtrail_digest_source.kms_key_arn
        ))
      )
    )
    error_message = "cloudtrail_digest_source must contain a matching trail ARN, 12-digit account, Region, S3 bucket ARN, safe optional prefix, and an optional KMS key ARN in the same account/Region."
  }
}
