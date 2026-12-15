# The nightly pg_dump bucket, and the IAM user the backup container signs in as (its access keys
# live in the server's .env, not here: keys in Terraform would put their secret in the state).

resource "aws_s3_bucket" "backups" {
  bucket = var.backup_bucket

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_public_access_block" "backups" {
  bucket                  = aws_s3_bucket.backups.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
    bucket_key_enabled = true
  }
}

resource "aws_iam_user" "backup" {
  name = "otto-backup"
}

# PutObject uploads the dumps, ListBucket and DeleteObject prune old ones, GetObject restores
data "aws_iam_policy_document" "backup_bucket" {
  statement {
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.backups.arn]
  }
  statement {
    actions   = ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.backups.arn}/*"]
  }
}

resource "aws_iam_policy" "backup_bucket" {
  name   = "otto-backup-bucket"
  policy = data.aws_iam_policy_document.backup_bucket.json
}

resource "aws_iam_user_policy_attachment" "backup_bucket" {
  user       = aws_iam_user.backup.name
  policy_arn = aws_iam_policy.backup_bucket.arn
}
