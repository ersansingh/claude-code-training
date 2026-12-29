# Implements: T-041
# pre-prod environment. Everything is in the shared stack; this root only supplies values.
# Apps are discovered: every deploy/<app>/<env>/infra.yaml is one app's cloud resources.
locals {
  app_infra_files = fileset("${path.module}/../..", "*/${var.env}/infra.yaml")
  app_infra = {
    for f in local.app_infra_files :
    split("/", f)[0] => yamldecode(file("${path.module}/../../${f}"))
  }
  # An app that names another platform belongs to that platform's roots (deploy/<env>-us), never here.
  apps = { for k, v in local.app_infra : k => v if try(v.platform, "eu-west-1") == "eu-west-1" }
}

provider "aws" {
  region              = var.region
  allowed_account_ids = [var.account_id] # refuse to run against the wrong account
  default_tags {
    tags = {
      env        = var.env
      project    = var.name_prefix
      managed-by = "terraform"
      repository = var.github_repository
    }
  }
}

module "platform" {
  source                      = "../../terraform/stacks/platform"
  env                         = var.env
  name_prefix                 = var.name_prefix
  github_repository           = var.github_repository
  kubernetes_version          = var.kubernetes_version
  vpc_cidr                    = var.vpc_cidr
  azs                         = var.azs
  single_nat_gateway          = var.single_nat_gateway
  enable_egress_firewall      = var.enable_egress_firewall
  egress_allowed_domains      = var.egress_allowed_domains
  node_instance_types         = var.node_instance_types
  node_min                    = var.node_min
  node_max                    = var.node_max
  admin_role_arns             = var.admin_role_arns
  viewer_role_arns            = var.viewer_role_arns
  ecr                         = var.ecr
  create_github_oidc_provider = var.create_github_oidc_provider
  state_bucket_arn            = var.state_bucket_arn
  alarm_emails                = var.alarm_emails
  log_retention_days          = var.log_retention_days
  apps                        = local.apps
}

output "platform" {
  value = module.platform
}
