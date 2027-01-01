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


output "control_plane_table_name" {
  description = "DynamoDB table used by DynamoDBCloudTrailEvidenceStore for shared checkpoints and request slots."
  value       = aws_dynamodb_table.cloudtrail_control_plane.name
}

output "control_plane_table_arn" {
  description = "DynamoDB table ARN for the shared CloudTrail control plane."
  value       = aws_dynamodb_table.cloudtrail_control_plane.arn
}
