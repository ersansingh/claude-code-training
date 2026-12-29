# Implements: T-142, FR-ING-01, NFR-01, SC-27, SC-29
# Change data capture from the POS and ERP databases into raw/ as Parquet, over TLS with
# certificate verification, limited to the mapped tables. The layout and columns are what the
# worker reads (ingestion/cdc_reader.py):
#   raw/<source>/<table>/LOAD*.parquet and raw/<source>/<table>/YYYY/MM/DD/<timestamp>.parquet,
#   columns Op, commit_time (UTC) and source_position (the DMS change sequence, empty on full load).
# The source schema is renamed to the source name to give that path. DMS writes no marker file and
# the worker waits for none. Disabled until a source DBA has proved it per engine (T-150).
data "aws_region" "current" {}

# The account-level role DMS needs to create network interfaces. It must have exactly this name and
# there is one per account, so it is created only where asked (create_vpc_role); otherwise it must
# exist already and the plan fails here, not half way through the apply.
resource "aws_iam_role" "vpc" {
  count              = var.enabled && var.create_vpc_role ? 1 : 0
  name               = "dms-vpc-role"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

resource "aws_iam_role_policy_attachment" "vpc" {
  count      = var.enabled && var.create_vpc_role ? 1 : 0
  role       = aws_iam_role.vpc[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonDMSVPCManagementRole"
}

data "aws_iam_role" "vpc" {
  count = var.enabled && !var.create_vpc_role ? 1 : 0
  name  = "dms-vpc-role"
}

resource "aws_dms_replication_subnet_group" "this" {
  count                                = var.enabled ? 1 : 0
  replication_subnet_group_id          = var.name
  replication_subnet_group_description = var.name
  subnet_ids                           = var.subnet_ids
  depends_on                           = [aws_iam_role_policy_attachment.vpc, data.aws_iam_role.vpc]
}

resource "aws_security_group" "this" {
  count       = var.enabled ? 1 : 0
  name        = "${var.name}-dms"
  description = "DMS replication instance; no inbound rules"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_egress_rule" "vpc" {
  count             = var.enabled ? 1 : 0
  security_group_id = aws_security_group.this[0].id
  cidr_ipv4         = var.source_cidr
  ip_protocol       = "-1"
}

# The S3 gateway endpoint keeps S3's public address ranges, which source_cidr does not cover.
data "aws_ec2_managed_prefix_list" "s3" {
  count = var.enabled ? 1 : 0
  name  = "com.amazonaws.${data.aws_region.current.region}.s3"
}

resource "aws_vpc_security_group_egress_rule" "s3" {
  count             = var.enabled ? 1 : 0
  security_group_id = aws_security_group.this[0].id
  prefix_list_id    = data.aws_ec2_managed_prefix_list.s3[0].id
  from_port         = 443
  to_port           = 443
  ip_protocol       = "tcp"
}

resource "aws_dms_replication_instance" "this" {
  count                       = var.enabled ? 1 : 0
  replication_instance_id     = var.name
  replication_instance_class  = var.instance_class
  replication_subnet_group_id = aws_dms_replication_subnet_group.this[0].id
  vpc_security_group_ids      = [aws_security_group.this[0].id]
  kms_key_arn                 = var.kms_key_arn
  publicly_accessible         = false
  auto_minor_version_upgrade  = true
}

resource "aws_dms_endpoint" "source" {
  for_each                        = local.sources
  endpoint_id                     = "${var.name}-${each.key}-source"
  endpoint_type                   = "source"
  engine_name                     = each.value.engine
  database_name                   = each.value.database
  ssl_mode                        = "verify-full"
  secrets_manager_arn             = each.value.secret_arn
  secrets_manager_access_role_arn = each.value.secret_role
  kms_key_arn                     = var.kms_key_arn
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["dms.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "target" {
  count              = var.enabled ? 1 : 0
  name               = "${var.name}-dms-target"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "target" {
  statement {
    actions   = ["s3:PutObject", "s3:PutObjectTagging"]
    resources = ["${var.bucket_arn}/raw/*"]
  }
  statement {
    actions   = ["s3:ListBucket"]
    resources = [var.bucket_arn]
  }
  statement {
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [var.bucket_kms_key_arn]
  }
}

resource "aws_iam_role_policy" "target" {
  count  = var.enabled ? 1 : 0
  role   = aws_iam_role.target[0].id
  policy = data.aws_iam_policy_document.target.json
}

resource "aws_dms_s3_endpoint" "target" {
  count                             = var.enabled ? 1 : 0
  endpoint_id                       = "${var.name}-target"
  endpoint_type                     = "target"
  bucket_name                       = var.bucket_name
  bucket_folder                     = "raw" # the renamed schema adds /<source>/<table>/
  service_access_role_arn           = aws_iam_role.target[0].arn
  data_format                       = "parquet"
  compression_type                  = "GZIP"
  encryption_mode                   = "SSE_KMS"
  server_side_encryption_kms_key_id = var.bucket_kms_key_arn
  include_op_for_full_load          = true
  timestamp_column_name             = "commit_time"
  date_partition_enabled            = true
  date_partition_sequence           = "YYYYMMDD"
  date_partition_delimiter          = "SLASH"
  cdc_max_batch_interval            = 60
  cdc_min_file_size                 = var.max_file_kb
  max_file_size                     = var.max_file_kb # below the worker's max_file_bytes
}

locals {
  sources = var.enabled ? var.sources : {}

  # Object locators always name the source's own schema and table.
  rules = {
    for name, source in local.sources : name => concat(
      [for t in source.tables : {
        "rule-type"      = "selection"
        "rule-name"      = "include-${t.schema}-${t.table}"
        "object-locator" = { "schema-name" = t.schema, "table-name" = t.table }
        "rule-action"    = "include"
      }],
      [for schema in distinct([for t in source.tables : t.schema]) : {
        "rule-type"      = "transformation"
        "rule-name"      = "source-folder-${schema}"
        "rule-target"    = "schema"
        "object-locator" = { "schema-name" = schema }
        "rule-action"    = "rename"
        "value"          = name
      }],
      [for t in source.tables : {
        "rule-type"      = "transformation"
        "rule-name"      = "table-${t.schema}-${t.table}"
        "rule-target"    = "table"
        "object-locator" = { "schema-name" = t.schema, "table-name" = t.table }
        "rule-action"    = "rename"
        "value"          = t.rename_to
      } if t.rename_to != null],
      [for t in source.tables : {
        "rule-type"      = "transformation"
        "rule-name"      = "position-${t.schema}-${t.table}"
        "rule-target"    = "column"
        "object-locator" = { "schema-name" = t.schema, "table-name" = t.table }
        "rule-action"    = "add-column"
        "value"          = "source_position"
        "expression"     = "$AR_H_CHANGE_SEQ"
        "data-type"      = { type = "string", length = 50 }
      }],
      flatten([for t in source.tables : [for column in t.exclude : {
        "rule-type"      = "transformation"
        "rule-name"      = "drop-${t.schema}-${t.table}-${column}"
        "rule-target"    = "column"
        "object-locator" = { "schema-name" = t.schema, "table-name" = t.table, "column-name" = column }
        "rule-action"    = "remove-column"
      }]]),
    )
  }
}

resource "aws_dms_replication_task" "this" {
  for_each                 = local.sources
  replication_task_id      = "${var.name}-${each.key}"
  replication_instance_arn = aws_dms_replication_instance.this[0].replication_instance_arn
  source_endpoint_arn      = aws_dms_endpoint.source[each.key].endpoint_arn
  target_endpoint_arn      = aws_dms_s3_endpoint.target[0].endpoint_arn
  migration_type           = "full-load-and-cdc"
  table_mappings = jsonencode({
    rules = [for i, rule in local.rules[each.key] : merge(rule, { "rule-id" = tostring(i + 1) })]
  })
}
