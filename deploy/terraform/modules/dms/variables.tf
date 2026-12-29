variable "name" {
  type = string
}
variable "enabled" {
  type    = bool
  default = false
}
variable "create_vpc_role" {
  description = "Create the account-level dms-vpc-role. True in at most one environment per account, and only where none exists."
  type        = bool
  default     = false
}
variable "vpc_id" {
  type = string
}
variable "subnet_ids" {
  type = list(string)
}
variable "source_cidr" {
  description = "Network of the source database and of the AWS endpoints."
  type        = string
  default     = "10.0.0.0/8"
}
variable "instance_class" {
  type    = string
  default = "dms.t3.medium"
}
variable "sources" {
  description = "Source databases, keyed by the raw folder of each: pos or erp."
  type = map(object({
    engine      = string
    database    = string
    secret_arn  = string
    secret_role = string
    tables = list(object({
      schema    = string
      table     = string
      rename_to = optional(string) # the contract's table name, where the source's differs
      exclude   = optional(list(string), [])
    }))
  }))
  default = {}
  validation {
    condition     = alltrue([for name in keys(var.sources) : contains(["pos", "erp"], name)])
    error_message = "a source is named pos or erp: it is the raw folder the worker reads."
  }
}
variable "max_file_kb" {
  description = "Largest file DMS writes, in KB. Keep below max_file_bytes of thresholds.yaml."
  type        = number
  default     = 32000
}
variable "bucket_name" {
  type = string
}
variable "bucket_arn" {
  type = string
}
variable "bucket_kms_key_arn" {
  type = string
}
variable "kms_key_arn" {
  type = string
}
