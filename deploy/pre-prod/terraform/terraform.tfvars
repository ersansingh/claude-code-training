# pre-prod. TODO(platform): replace the placeholder account IDs, role ARNs and e-mail addresses.
region                      = "eu-west-1"
account_id                  = "222222222222"
env                         = "pre-prod"
name_prefix                 = "ies"
github_repository           = "ersansingh/claude-code-training"
kubernetes_version          = "1.34"
vpc_cidr                    = "10.30.0.0/16"
azs                         = ["eu-west-1a", "eu-west-1b"]
single_nat_gateway          = false
enable_egress_firewall      = true
egress_allowed_domains      = ["api.anthropic.com"]
node_instance_types         = ["m7i.large"]
node_min                    = 2
node_max                    = 4
admin_role_arns             = ["arn:aws:iam::222222222222:role/aws-reserved/sso.amazonaws.com/AWSReservedSSO_PlatformAdmin_0000000000000000"]
viewer_role_arns            = []
ecr                         = { mode = "replica", replicate_from = ["111111111111"] }
create_github_oidc_provider = true
state_bucket_arn            = "arn:aws:s3:::ies-tfstate-222222222222"
alarm_emails                = []
log_retention_days          = 400

apps = {
  invoice-extraction-service = {
    bucket_suffix    = "invoices"
    read_prefixes    = ["inbox/"]
    write_prefixes   = ["results/", "manifests/"]
    secrets          = ["anthropic-api-key", "client-api-keys"]
    object_lock_days = 30
    expire_days      = 90
    llm_alarms       = { event = "invoice_processed", daily_cost_budget_usd = 50 }
    database         = { multi_az = false }
  }
}
