variable "name" {
  type = string
}
variable "enabled" {
  type    = bool
  default = false
}
variable "suppliers" {
  description = "Supplier ID => public key. The ID is also the raw prefix."
  type        = map(object({ ssh_public_key = string }))
  default     = {}
}
variable "allowed_cidrs" {
  type    = list(string)
  default = []
}
variable "vpc_id" {
  type = string
}
variable "subnet_ids" {
  type = list(string)
}
variable "bucket_name" {
  type = string
}
variable "bucket_arn" {
  type = string
}
variable "kms_key_arn" {
  type = string
}
