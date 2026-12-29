output "task_resource_ids" {
  description = "Source name => the task ID used in CloudWatch dimensions."
  value       = { for k, t in aws_dms_replication_task.this : k => element(split(":", t.replication_task_arn), 6) }
}
output "replication_instance_id" {
  value = var.enabled ? aws_dms_replication_instance.this[0].replication_instance_id : ""
}
