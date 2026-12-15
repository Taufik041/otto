# The server's instance role. It started with Session Manager's policy only; CloudWatch adds the
# agent's policy, which also lets Docker's awslogs driver write the stack's logs.

data "aws_iam_policy_document" "ec2_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "otto_prod" {
  name               = "otto-ssm"
  assume_role_policy = data.aws_iam_policy_document.ec2_assume.json

  lifecycle {
    ignore_changes = [description] # the console's default text
  }
}

resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.otto_prod.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# logs:CreateLogStream/PutLogEvents (the awslogs driver), cloudwatch:PutMetricData (the agent's
# memory and disk metrics), ssm:GetParameter on AmazonCloudWatch-* (the agent's config)
resource "aws_iam_role_policy_attachment" "cloudwatch_agent" {
  role       = aws_iam_role.otto_prod.name
  policy_arn = "arn:aws:iam::aws:policy/CloudWatchAgentServerPolicy"
}

resource "aws_iam_instance_profile" "otto_prod" {
  name = "otto-ssm"
  role = aws_iam_role.otto_prod.name
}

# The stack's Grafana (deploy/compose/docker-compose.grafana.yml) reads CloudWatch as this role:
# metrics, alarms, and Logs Insights queries. Read-only.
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
  name   = "grafana-cloudwatch-read"
  role   = aws_iam_role.otto_prod.id
  policy = data.aws_iam_policy_document.grafana_read.json
}
