# Implements: T-142, T-143, SC-06, SC-17, SC-18, SC-19, SC-20, SC-23, SC-24, SC-32, FR-ING-02, NFR-07
# Everything one data-pipeline app needs in one environment: a raw bucket with its own key and no
# Object Lock (deletion must be able to purge versions), a locked digest store, supplier events,
# SFTP intake, DMS, a database, and one IAM role per workload. The web role has no access to the
# raw bucket or its key.
data "aws_region" "current" {}
data "aws_caller_identity" "current" {}

locals {
  account = data.aws_caller_identity.current.account_id
  region  = data.aws_region.current.region

  # Kubernetes service account, secrets and database login of each workload (chart and bootstrap.sql).
  workloads = {
    web         = { service_account = var.app, secrets = ["anthropic-api-key", "oidc-client-secret", "session-keys"], db_login = "ma_web_login" }
    worker      = { service_account = "ma-worker", secrets = ["subject-hmac-key"], db_login = "ma_worker_login" }
    maintenance = { service_account = "ma-maintenance", secrets = [], db_login = "ma_retention_login" }
    deletion    = { service_account = "ma-deletion", secrets = ["subject-hmac-key", "deletion-subject"], db_login = "ma_deletion_login" }
    migrate     = { service_account = "ma-migrate", secrets = [], db_login = "ma_migrate" }
  }
  secret_arns = {
    for k, w in local.workloads : k => [
      for s in w.secrets : "arn:aws:secretsmanager:${local.region}:${local.account}:secret:${var.env}/${var.app}/${s}-??????"
    ]
  }
}

data "aws_iam_policy_document" "raw_key" {
  statement {
    sid       = "AccountAdministration"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${local.account}:root"]
    }
  }
  statement {
    sid       = "BucketEventsToTheQueue"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey*"]
    resources = ["*"]
    principals {
      type        = "Service"
      identifiers = ["s3.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }
  }
}

resource "aws_kms_key" "raw" {
  description             = "${var.name}: raw store"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.raw_key.json
}

resource "aws_kms_alias" "raw" {
  name          = "alias/${var.name}-raw"
  target_key_id = aws_kms_key.raw.key_id
}

module "raw" {
  source           = "../storage"
  bucket_name      = "${var.name}-raw"
  kms_key_arn      = aws_kms_key.raw.arn
  object_lock_days = 0
  expire_days      = var.config.raw_expire_days
}

module "digest" {
  source           = "../storage"
  bucket_name      = "${var.name}-digest"
  kms_key_arn      = var.kms_key_arn
  object_lock_days = var.config.digest_lock_days
  expire_days      = var.config.digest_lock_days + 1
}

module "queue" {
  source            = "../queue"
  name              = "${var.name}-intake"
  kms_key_arn       = aws_kms_key.raw.arn
  source_bucket_arn = module.raw.bucket_arn
}

resource "aws_s3_bucket_notification" "supplier" {
  bucket = module.raw.bucket_name
  queue {
    queue_arn     = module.queue.arn
    events        = ["s3:ObjectCreated:*"]
    filter_prefix = "raw/supplier/"
  }
  depends_on = [module.queue]
}

module "transfer" {
  source        = "../transfer"
  name          = var.name
  enabled       = var.config.intake.enabled
  suppliers     = var.config.intake.suppliers
  allowed_cidrs = var.config.intake.allowed_cidrs
  vpc_id        = var.vpc_id
  subnet_ids    = var.app_subnet_ids
  bucket_name   = module.raw.bucket_name
  bucket_arn    = module.raw.bucket_arn
  kms_key_arn   = aws_kms_key.raw.arn
}

module "dms" {
  source             = "../dms"
  name               = var.name
  enabled            = var.config.dms.enabled
  create_vpc_role    = var.config.dms.create_vpc_role
  vpc_id             = var.vpc_id
  subnet_ids         = var.app_subnet_ids
  instance_class     = var.config.dms.instance_class
  sources            = var.config.dms.sources
  bucket_name        = module.raw.bucket_name
  bucket_arn         = module.raw.bucket_arn
  bucket_kms_key_arn = aws_kms_key.raw.arn
  kms_key_arn        = var.kms_key_arn
}

module "database" {
  source                = "../database"
  name                  = var.name
  db_name               = "merchandising"
  vpc_id                = var.vpc_id
  subnet_ids            = var.database_subnet_ids
  allowed_cidrs         = var.app_subnet_cidrs
  kms_key_arn           = var.kms_key_arn
  instance_class        = var.config.database.instance_class
  multi_az              = var.config.database.multi_az
  backup_retention_days = 35
  # Statement parameters can hold personal data and questions: never log them (SC-30).
  extra_parameters = {
    log_parameter_max_length          = "0"
    log_parameter_max_length_on_error = "0"
  }
}

resource "aws_secretsmanager_secret" "this" {
  for_each                = toset(var.config.secrets)
  name                    = "${var.env}/${var.app}/${each.key}"
  kms_key_id              = var.kms_key_arn
  recovery_window_in_days = 30
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole", "sts:TagSession"]
    principals {
      type        = "Service"
      identifiers = ["pods.eks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }
  }
}

resource "aws_iam_role" "workload" {
  for_each           = local.workloads
  name               = "${var.cluster_name}-${each.value.service_account}"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "workload" {
  for_each = local.workloads

  statement {
    sid       = "DatabaseIamAuth"
    actions   = ["rds-db:connect"]
    resources = ["arn:aws:rds-db:${local.region}:${local.account}:dbuser:${module.database.resource_id}/${each.value.db_login}"]
  }
  dynamic "statement" {
    for_each = length(local.secret_arns[each.key]) == 0 ? toset([]) : toset(["secrets"])
    content {
      sid       = "OwnSecrets"
      actions   = ["secretsmanager:GetSecretValue", "secretsmanager:DescribeSecret"]
      resources = local.secret_arns[each.key]
    }
  }
  dynamic "statement" {
    for_each = contains(["web", "worker", "maintenance", "deletion"], each.key) ? [1] : []
    content {
      sid       = "EnvironmentKeyViaServices"
      actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
      resources = [var.kms_key_arn]
      condition {
        test     = "StringEquals"
        variable = "kms:ViaService"
        values   = ["s3.${local.region}.amazonaws.com", "secretsmanager.${local.region}.amazonaws.com", "sns.${local.region}.amazonaws.com"]
      }
    }
  }
  dynamic "statement" {
    for_each = contains(["web", "worker"], each.key) ? [1] : []
    content {
      sid       = "PublishAlerts"
      actions   = ["sns:Publish"]
      resources = [var.alarm_topic_arn]
    }
  }
  # --- raw: worker reads; only the deletion job rewrites and purges; nobody else ---
  dynamic "statement" {
    for_each = contains(["worker", "deletion"], each.key) ? [1] : []
    content {
      sid       = "ReadRaw"
      actions   = ["s3:GetObject"]
      resources = ["${module.raw.bucket_arn}/raw/*"]
    }
  }
  dynamic "statement" {
    for_each = contains(["worker", "deletion"], each.key) ? [1] : []
    content {
      sid       = "ListRaw"
      actions   = ["s3:ListBucket"]
      resources = [module.raw.bucket_arn]
    }
  }
  dynamic "statement" {
    for_each = contains(["worker", "deletion"], each.key) ? [1] : []
    content {
      sid       = "RawKeyViaServices"
      actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
      resources = [aws_kms_key.raw.arn]
      condition {
        test     = "StringEquals"
        variable = "kms:ViaService"
        values   = ["s3.${local.region}.amazonaws.com", "sqs.${local.region}.amazonaws.com"]
      }
    }
  }
  dynamic "statement" {
    for_each = each.key == "worker" ? [1] : []
    content {
      sid       = "SupplierEvents"
      actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]
      resources = [module.queue.arn]
    }
  }
  dynamic "statement" {
    for_each = each.key == "deletion" ? [1] : []
    content {
      sid       = "RewriteAndPurgeRaw"
      actions   = ["s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion", "s3:GetObjectVersion"]
      resources = ["${module.raw.bucket_arn}/raw/*"]
    }
  }
  dynamic "statement" {
    for_each = each.key == "deletion" ? [1] : []
    content {
      sid       = "ListRawVersions"
      actions   = ["s3:ListBucketVersions"]
      resources = [module.raw.bucket_arn]
    }
  }
  dynamic "statement" {
    for_each = each.key == "maintenance" ? [1] : []
    content {
      sid       = "ProvenanceDigests"
      actions   = ["s3:PutObject", "s3:GetObject"]
      resources = ["${module.digest.bucket_arn}/audit-digest/*"]
    }
  }
  dynamic "statement" {
    for_each = each.key == "maintenance" ? [1] : []
    content {
      sid       = "ListDigests"
      actions   = ["s3:ListBucket"]
      resources = [module.digest.bucket_arn]
    }
  }
}

resource "aws_iam_role_policy" "workload" {
  for_each = local.workloads
  role     = aws_iam_role.workload[each.key].id
  policy   = data.aws_iam_policy_document.workload[each.key].json
}

resource "aws_eks_pod_identity_association" "workload" {
  for_each        = local.workloads
  cluster_name    = var.cluster_name
  namespace       = var.app
  service_account = each.value.service_account
  role_arn        = aws_iam_role.workload[each.key].arn
}

module "alarms" {
  source                 = "../pipeline-alarms"
  name                   = var.name
  app                    = var.app
  application_log_group  = var.application_log_group
  trail_log_group        = var.trail_log_group
  alarm_topic_arn        = var.alarm_topic_arn
  budget_monthly_usd     = var.config.budget_monthly_usd
  dead_letter_queue_name = module.queue.dead_letter_name
  dms_task_ids           = module.dms.task_resource_ids
  dms_instance_id        = module.dms.replication_instance_id
  intake_queue_name      = module.queue.name
  raw_bucket_name        = module.raw.bucket_name
  raw_principals = [
    aws_iam_role.workload["worker"].name,
    aws_iam_role.workload["deletion"].name,
    "${var.name}-dms-target",
    "${var.name}-sftp-*",
  ]
}
