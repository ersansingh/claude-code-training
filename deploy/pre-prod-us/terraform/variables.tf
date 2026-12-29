variable "region" {
  type = string
}
variable "account_id" {
  type = string
}
variable "env" {
  type = string
}
variable "name_prefix" {
  description = "Short prefix for every resource name, e.g. ies -> ies-dev-..."
  type        = string
}
variable "github_repository" {
  type = string
}
variable "kubernetes_version" {
  type = string
}
variable "vpc_cidr" {
  type = string
}
variable "azs" {
  type = list(string)
}
variable "single_nat_gateway" {
  type    = bool
  default = false
}
variable "enable_egress_firewall" {
  type    = bool
  default = true
}
variable "egress_allowed_domains" {
  type    = list(string)
  default = ["api.anthropic.com"]
}
variable "node_instance_types" {
  type    = list(string)
  default = ["m7i.large"]
}
variable "node_min" {
  type    = number
  default = 2
}
variable "node_max" {
  type    = number
  default = 4
}
variable "admin_role_arns" {
  type    = list(string)
  default = []
}
variable "viewer_role_arns" {
  type    = list(string)
  default = []
}
variable "ecr" {
  description = "ECR in this account: owner = build registry (replicates out), replica = receives replication, none."
  type = object({
    mode                  = string
    replicate_to_accounts = optional(list(string), [])
    replicate_from        = optional(list(string), [])
  })
  default = { mode = "none" }
  validation {
    condition     = contains(["owner", "replica", "none"], var.ecr.mode)
    error_message = "ecr.mode must be owner, replica or none."
  }
}
variable "create_github_oidc_provider" {
  description = "The GitHub OIDC provider exists once per account: create it in one environment per account."
  type        = bool
}
variable "state_bucket_arn" {
  type = string
}
variable "alarm_emails" {
  description = "Recipients of every alarm and steward alert (FR-DQ-06, NFR-13)."
  type        = list(string)
  default     = []
  validation {
    condition     = length(var.alarm_emails) > 0
    error_message = "alarm_emails is empty: every alarm would go to a topic with no subscriber."
  }
}
variable "log_retention_days" {
  type    = number
  default = 400
}
