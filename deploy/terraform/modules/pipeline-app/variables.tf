variable "name" {
  type = string
}
variable "app" {
  description = "App name, also the Kubernetes namespace."
  type        = string
}
variable "env" {
  type = string
}
variable "config" {
  description = "Content of deploy/<app>/<env>/infra.yaml (typed by the stack's pipeline_apps)."
  type        = any
}
variable "cluster_name" {
  type = string
}
variable "kms_key_arn" {
  type = string
}
variable "vpc_id" {
  type = string
}
variable "app_subnet_ids" {
  type = list(string)
}
variable "app_subnet_cidrs" {
  type = list(string)
}
variable "database_subnet_ids" {
  type = list(string)
}
variable "alarm_topic_arn" {
  type = string
}
variable "application_log_group" {
  type = string
}
variable "trail_log_group" {
  type = string
}
