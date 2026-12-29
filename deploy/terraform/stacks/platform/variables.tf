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
  type    = list(string)
  default = []
}
variable "log_retention_days" {
  type    = number
  default = 400
}
variable "github_environment" {
  description = "Name used by GitHub environments, OIDC roles and the state prefix; empty means var.env."
  type        = string
  default     = ""
}
variable "interface_endpoints" {
  description = "Interface VPC endpoints; null keeps the network module's list."
  type        = list(string)
  default     = null
}
variable "s3_endpoint_bucket_arns" {
  type    = list(string)
  default = []
}
variable "pipeline_apps" {
  description = "Data-pipeline apps (deploy/<app>/<env>/infra.yaml with a platform key), keyed by app name."
  type = map(object({
    raw_expire_days    = number
    digest_lock_days   = number
    secrets            = list(string)
    budget_monthly_usd = number
    intake = object({
      enabled       = bool
      suppliers     = map(object({ ssh_public_key = string }))
      allowed_cidrs = optional(list(string), []) # supplier networks allowed to reach SFTP
    })
    dms = object({
      enabled        = bool
      instance_class = optional(string, "dms.t3.medium")
      # The account-level dms-vpc-role: true in one environment per account that has none.
      create_vpc_role = optional(bool, false)
      sources = optional(map(object({ # keyed pos or erp
        engine      = string
        database    = string
        secret_arn  = string
        secret_role = string
        tables = list(object({
          schema    = string
          table     = string
          rename_to = optional(string)
          exclude   = optional(list(string), [])
        }))
      })), {})
    })
    database = object({
      instance_class = optional(string, "db.t4g.medium")
      multi_az       = optional(bool, false)
    })
  }))
  default = {}
}
variable "apps" {
  description = "Apps deployed to this environment, keyed by app name (= namespace = service account)."
  type = map(object({
    bucket_suffix    = string
    read_prefixes    = list(string)
    write_prefixes   = list(string)
    secrets          = list(string)
    object_lock_days = optional(number, 0)
    expire_days      = optional(number, 90)
    llm_alarms = optional(object({ # Claude spend and API_ERROR alarms (SC-12); omit for non-LLM apps
      event                 = string
      daily_cost_budget_usd = number
    }))
    database = optional(object({
      instance_class = optional(string, "db.t4g.medium")
      multi_az       = optional(bool, false)
    }))
  }))
}
