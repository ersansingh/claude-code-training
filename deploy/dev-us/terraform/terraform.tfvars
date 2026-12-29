# dev-us. TODO(platform): replace the placeholder account IDs, role ARNs and e-mail addresses.
region                      = "us-east-1"
account_id                  = "111111111111"
env                         = "dev"
name_prefix                 = "ma"
github_repository           = "ersansingh/claude-code-training"
kubernetes_version          = "1.34"
vpc_cidr                    = "10.110.0.0/16"
azs                         = ["us-east-1a", "us-east-1b"]
single_nat_gateway          = true
enable_egress_firewall      = true
egress_allowed_domains      = ["api.anthropic.com", "sso.example.com"] # TODO(platform): every IdP host (issuer, token, JWKS)
node_instance_types         = ["m7i.large"]
node_min                    = 2
node_max                    = 3
admin_role_arns             = ["arn:aws:iam::111111111111:role/aws-reserved/sso.amazonaws.com/AWSReservedSSO_PlatformAdmin_0000000000000000"]
viewer_role_arns            = []
ecr                         = { mode = "owner", replicate_to_accounts = ["222222222222"] }
create_github_oidc_provider = false
state_bucket_arn            = "arn:aws:s3:::ies-tfstate-111111111111"
alarm_emails                = [] # TODO(platform): steward and on-call addresses.
log_retention_days          = 400

# apps: deploy/<app>/dev/infra.yaml with platform: us (read by main.tf).
