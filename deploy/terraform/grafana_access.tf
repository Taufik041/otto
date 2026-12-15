# A read-only role Grafana Cloud assumes to query CloudWatch metrics and logs (deploy/grafana).
# Grafana's own AWS account assumes it, bound to this stack's ID as the external ID, so no AWS
# keys are stored in Grafana. Made only once grafana_external_id is set.

locals {
  grafana_enabled = var.grafana_external_id != ""
}

data "aws_iam_policy_document" "grafana_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${var.grafana_aws_account_id}:root"]
    }
    condition {
      test     = "StringEquals"
      variable = "sts:ExternalId"
      values   = [var.grafana_external_id]
    }
  }
}

resource "aws_iam_role" "grafana" {
  count              = local.grafana_enabled ? 1 : 0
  name               = "otto-grafana-cloudwatch"
  description        = "Grafana Cloud reads CloudWatch metrics and logs (read-only)"
  assume_role_policy = data.aws_iam_policy_document.grafana_assume.json
}

# what Grafana's CloudWatch data source needs, and nothing more
data "aws_iam_policy_document" "grafana_read" {
  statement {
    sid     = "Metrics"
    actions = [
      "cloudwatch:DescribeAlarmsForMetric",
      "cloudwatch:DescribeAlarmHistory",
      "cloudwatch:DescribeAlarms",
      "cloudwatch:ListMetrics",
      "cloudwatch:GetMetricData",
      "cloudwatch:GetInsightRuleReport",
    ]
    resources = ["*"]
  }
  statement {
    sid     = "Logs"
    actions = [
      "logs:DescribeLogGroups",
      "logs:GetLogGroupFields",
      "logs:StartQuery",
      "logs:StopQuery",
      "logs:GetQueryResults",
      "logs:GetLogEvents",
    ]
    resources = ["*"]
  }
  statement {
    sid       = "Lookups"
    actions   = ["ec2:DescribeTags", "ec2:DescribeInstances", "ec2:DescribeRegions", "tag:GetResources"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "grafana_read" {
  count  = local.grafana_enabled ? 1 : 0
  name   = "cloudwatch-read"
  role   = aws_iam_role.grafana[0].id
  policy = data.aws_iam_policy_document.grafana_read.json
}
