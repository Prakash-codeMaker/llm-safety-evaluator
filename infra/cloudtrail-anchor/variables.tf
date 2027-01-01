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
