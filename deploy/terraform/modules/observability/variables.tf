variable "name" {
  type = string
}
variable "cluster_name" {
  type = string
}
variable "kms_key_arn" {
  type = string
}
variable "alarm_emails" {
  type    = list(string)
  default = []
}
variable "log_retention_days" {
  description = "Application and audit log retention (SC-26, NFR-15)."
  type        = number
  default     = 400
}
variable "data_event_bucket_arns" {
  description = "Buckets whose object reads and writes CloudTrail records (SC-31). Empty records none."
  type        = list(string)
  default     = []
}
variable "trail_bucket_name" {
  type = string
}
