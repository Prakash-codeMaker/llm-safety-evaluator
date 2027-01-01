output "bucket_name" {
  description = "S3 Object Lock bucket used by the GHOSTCAP external claim anchor."
  value       = aws_s3_bucket.cloudtrail_anchor.bucket
}

output "bucket_arn" {
  description = "S3 bucket ARN."
  value       = aws_s3_bucket.cloudtrail_anchor.arn
}

output "object_prefix" {
  description = "Prefix the observer is permitted to access."
  value       = var.object_prefix
}

output "retention_days" {
  description = "COMPLIANCE retention in days."
  value       = var.object_lock_retention_days
}
