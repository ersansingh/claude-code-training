# Implements: T-139, T-142, T-143
# pre-prod in us-east-1, for apps whose deploy/<app>/pre-prod/infra.yaml says "platform: us". Same shared
# stack as the eu-west-1 root, with its own state, cluster, names and GitHub environment "pre-prod-us".
locals {
  app_infra_files = fileset("${path.module}/../..", "*/${var.env}/infra.yaml")
  app_infra = {
    for f in local.app_infra_files :
    split("/", f)[0] => yamldecode(file("${path.module}/../../${f}"))
  }
  pipeline_apps = { for k, v in local.app_infra : k => v if try(v.platform, "eu-west-1") == "us" }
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
  apps                        = {}
  pipeline_apps               = local.pipeline_apps
  github_environment          = "pre-prod-us"
  interface_endpoints = [
    "ecr.api", "ecr.dkr", "sts", "logs", "monitoring", "secretsmanager", "kms", "eks", "eks-auth",
    "ec2", "elasticloadbalancing", "autoscaling", "sqs", "sns",
  ]
  # The gateway endpoint reaches this environment's buckets and the ECR layer bucket, nothing else (SC-28).
  s3_endpoint_bucket_arns = [
    "arn:aws:s3:::${var.name_prefix}-${var.env}-*",
    "arn:aws:s3:::prod-${var.region}-starport-layer-bucket",
  ]
}

output "platform" {
  value = module.platform
}
