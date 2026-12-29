output "database_host" {
  value = module.database.endpoint
}
output "raw_bucket" {
  value = module.raw.bucket_name
}
output "digest_bucket" {
  value = module.digest.bucket_name
}
output "queue_url" {
  value = module.queue.url
}
output "alert_topic_arn" {
  value = var.alarm_topic_arn
}
output "workload_role_arns" {
  value = { for k, r in aws_iam_role.workload : k => r.arn }
}
