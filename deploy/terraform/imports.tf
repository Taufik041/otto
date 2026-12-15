# Everything below already existed (clicked together from docs/deploy.md on launch day). These
# blocks adopt it into state on the first apply, without touching it. After that they are no-ops,
# and stay as the record of where these resources came from.
#
# Left out on purpose: otto-sandbox-test (not part of production), the other two budgets, and IAM
# access keys (Terraform would have to keep their secrets in its state).

import {
  to = aws_instance.otto_prod
  id = var.instance_id
}

import {
  to = aws_security_group.no_inbound
  id = var.security_group_id
}

import {
  to = aws_iam_role.otto_prod
  id = "otto-ssm"
}

import {
  to = aws_iam_role_policy_attachment.ssm_core
  id = "otto-ssm/arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

import {
  to = aws_iam_instance_profile.otto_prod
  id = "otto-ssm"
}

import {
  to = aws_s3_bucket.backups
  id = var.backup_bucket
}

import {
  to = aws_s3_bucket_public_access_block.backups
  id = var.backup_bucket
}

import {
  to = aws_s3_bucket_server_side_encryption_configuration.backups
  id = var.backup_bucket
}

import {
  to = aws_iam_user.backup
  id = "otto-backup"
}

import {
  to = aws_iam_policy.backup_bucket
  id = "arn:aws:iam::${var.account_id}:policy/otto-backup-bucket"
}

import {
  to = aws_iam_user_policy_attachment.backup_bucket
  id = "otto-backup/arn:aws:iam::${var.account_id}:policy/otto-backup-bucket"
}

import {
  to = aws_budgets_budget.monthly
  id = "${var.account_id}:otto-monthly"
}
