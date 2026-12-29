variable "name" {
  type = string
}
variable "app" {
  description = "App name = Kubernetes namespace whose logs are measured."
  type        = string
}
variable "application_log_group" {
  type = string
}
variable "freshness_minutes" {
  description = "CDC dataset => freshness_sla_minutes of its data contract; supplier files are watched by age."
  type        = map(number)
  default = {
    order_line  = 15
    product     = 15
    returns     = 15
    sales       = 15
    stock_level = 15
    store       = 15
    supplier    = 15
  }
}
variable "trail_log_group" {
  type = string
}
variable "alarm_topic_arn" {
  type = string
}
variable "budget_monthly_usd" {
  type = number
}
variable "daily_retrieval_limit" {
  description = "Matches MA_RETRIEVAL_DAILY_TOTAL."
  type        = number
  default     = 100
}
variable "dead_letter_queue_name" {
  type = string
}
variable "dms_task_ids" {
  description = "Source name => DMS task resource ID; empty while DMS is off."
  type        = map(string)
  default     = {}
}
variable "intake_queue_name" {
  type = string
}
variable "dms_instance_id" {
  type    = string
  default = ""
}
variable "raw_bucket_name" {
  type = string
}
variable "raw_principals" {
  description = "Role names (wildcards allowed) that may touch raw objects."
  type        = list(string)
}
