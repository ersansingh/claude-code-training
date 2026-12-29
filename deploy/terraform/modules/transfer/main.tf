# Implements: T-142, FR-ING-02, SC-06, SC-19
# Supplier SFTP: a server reachable only inside the VPC, one user per supplier with its own key,
# allowed to write (never read, list or delete) under raw/supplier/<id>/. Disabled until suppliers
# and their network path exist (task T-150).
resource "aws_security_group" "this" {
  count       = var.enabled ? 1 : 0
  name        = "${var.name}-sftp"
  description = "SFTP from the listed supplier networks"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "sftp" {
  for_each          = var.enabled ? toset(var.allowed_cidrs) : toset([])
  security_group_id = aws_security_group.this[0].id
  cidr_ipv4         = each.value
  from_port         = 22
  to_port           = 22
  ip_protocol       = "tcp"
}

resource "aws_transfer_server" "this" {
  count                  = var.enabled ? 1 : 0
  protocols              = ["SFTP"]
  identity_provider_type = "SERVICE_MANAGED"
  endpoint_type          = "VPC"
  security_policy_name   = "TransferSecurityPolicy-2024-01"
  lifecycle {
    precondition {
      condition     = length(var.allowed_cidrs) > 0
      error_message = "intake.allowed_cidrs is empty: no supplier could reach the SFTP endpoint."
    }
  }
  endpoint_details {
    vpc_id             = var.vpc_id
    subnet_ids         = var.subnet_ids
    security_group_ids = [aws_security_group.this[0].id]
  }
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["transfer.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "supplier" {
  for_each           = var.enabled ? var.suppliers : {}
  name               = "${var.name}-sftp-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "supplier" {
  for_each = var.enabled ? var.suppliers : {}
  statement {
    sid       = "WriteOwnPrefixOnly"
    actions   = ["s3:PutObject"]
    resources = ["${var.bucket_arn}/raw/supplier/${each.key}/*"]
  }
  statement {
    sid       = "EncryptWithRawKey"
    actions   = ["kms:GenerateDataKey"]
    resources = [var.kms_key_arn]
  }
}

resource "aws_iam_role_policy" "supplier" {
  for_each = var.enabled ? var.suppliers : {}
  role     = aws_iam_role.supplier[each.key].id
  policy   = data.aws_iam_policy_document.supplier[each.key].json
}

resource "aws_transfer_user" "supplier" {
  for_each            = var.enabled ? var.suppliers : {}
  server_id           = aws_transfer_server.this[0].id
  user_name           = each.key
  role                = aws_iam_role.supplier[each.key].arn
  home_directory_type = "LOGICAL"
  home_directory_mappings {
    entry  = "/"
    target = "/${var.bucket_name}/raw/supplier/${each.key}"
  }
}

resource "aws_transfer_ssh_key" "supplier" {
  for_each  = var.enabled ? var.suppliers : {}
  server_id = aws_transfer_server.this[0].id
  user_name = aws_transfer_user.supplier[each.key].user_name
  body      = each.value.ssh_public_key
}
