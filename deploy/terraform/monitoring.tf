# CloudWatch for otto-prod: the stack's logs, the server's memory and disk (the CloudWatch agent,
# installed and configured through Systems Manager, no SSH), alarms that email, and a dashboard.
# Sized for the free tier: 1 log group, 3 custom metrics, 7 alarms, 1 dashboard.

locals {
  log_group     = "/otto/prod" # deploy/compose/docker-compose.prod.yml writes here
  alarm_actions = [aws_sns_topic.alerts.arn]
}

# --- Alerts -----------------------------------------------------------------------------------

resource "aws_sns_topic" "alerts" {
  name = "otto-alerts"
}

# AWS emails this address once to confirm; nothing arrives until the link in it is clicked
resource "aws_sns_topic_subscription" "alerts_email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# --- Logs -------------------------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "stack" {
  name              = local.log_group
  retention_in_days = var.log_retention_days
}

# The services print to stdout: a traceback, or a "... failed: ..." line from an error they caught
resource "aws_cloudwatch_log_metric_filter" "errors" {
  name           = "otto-errors"
  log_group_name = aws_cloudwatch_log_group.stack.name
  pattern        = "?Traceback ?ERROR ?failed"

  metric_transformation {
    name          = "LogErrors"
    namespace     = "Otto"
    value         = "1"
    default_value = "0"
  }
}

# --- The CloudWatch agent (memory and disk; EC2 reports neither by itself) --------------------

# AmazonCloudWatch-*: the name CloudWatchAgentServerPolicy lets the server read
resource "aws_ssm_parameter" "cloudwatch_agent" {
  name  = "AmazonCloudWatch-otto"
  type  = "String"
  value = jsonencode({
    agent   = { metrics_collection_interval = 60 }
    metrics = {
      append_dimensions = { InstanceId = "$${aws:InstanceId}" }
      # also publish each metric with InstanceId alone, which is what the alarms watch
      aggregation_dimensions = [["InstanceId"]]
      metrics_collected = {
        mem  = { measurement = ["mem_used_percent"] }
        disk = { measurement = ["used_percent"], resources = ["/"], drop_device = true }
      }
    }
  })
}

resource "aws_ssm_association" "cloudwatch_agent_install" {
  name             = "AWS-ConfigureAWSPackage"
  association_name = "otto-cloudwatch-agent-install"
  parameters = {
    action = "Install"
    name   = "AmazonCloudWatchAgent"
  }
  targets {
    key    = "InstanceIds"
    values = [aws_instance.otto_prod.id]
  }
  wait_for_success_timeout_seconds = 600
}

resource "aws_ssm_association" "cloudwatch_agent_configure" {
  name             = "AmazonCloudWatch-ManageAgent"
  association_name = "otto-cloudwatch-agent-configure"
  parameters = {
    action                        = "configure"
    mode                          = "ec2"
    optionalConfigurationSource   = "ssm"
    optionalConfigurationLocation = aws_ssm_parameter.cloudwatch_agent.name
    optionalRestart               = "yes"
  }
  targets {
    key    = "InstanceIds"
    values = [aws_instance.otto_prod.id]
  }
  # runs again daily, so a reinstalled agent or a changed config is picked up without a re-apply
  schedule_expression = "rate(1 day)"
  depends_on          = [aws_ssm_association.cloudwatch_agent_install]
}

# --- Alarms -----------------------------------------------------------------------------------

# The host AWS runs the server on is broken: move it to a healthy one (same disk, same IDs)
resource "aws_cloudwatch_metric_alarm" "system_status" {
  alarm_name          = "otto-prod-system-status"
  alarm_description   = "AWS's side of otto-prod failed its status check: recovering it to new hardware"
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed_System"
  dimensions          = { InstanceId = aws_instance.otto_prod.id }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 2
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  alarm_actions       = concat(local.alarm_actions, ["arn:aws:automate:${var.region}:ec2:recover"])
  ok_actions          = local.alarm_actions
}

# The server itself stopped answering (kernel hang, out of memory): reboot it; the stack comes back
resource "aws_cloudwatch_metric_alarm" "instance_status" {
  alarm_name          = "otto-prod-instance-status"
  alarm_description   = "otto-prod's OS failed its status check for 3 minutes: rebooting it"
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed_Instance"
  dimensions          = { InstanceId = aws_instance.otto_prod.id }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  alarm_actions       = concat(local.alarm_actions, ["arn:aws:automate:${var.region}:ec2:reboot"])
  ok_actions          = local.alarm_actions
}

# Standard credits: when they run out the CPU is held to its 20% baseline, quietly
resource "aws_cloudwatch_metric_alarm" "cpu_credits" {
  alarm_name          = "otto-prod-cpu-credits-low"
  alarm_description   = "otto-prod is almost out of CPU credits: it will be throttled to 20%"
  namespace           = "AWS/EC2"
  metric_name         = "CPUCreditBalance"
  dimensions          = { InstanceId = aws_instance.otto_prod.id }
  statistic           = "Minimum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 20
  comparison_operator = "LessThanThreshold"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "cpu_high" {
  alarm_name          = "otto-prod-cpu-high"
  alarm_description   = "otto-prod's CPU has been above 80% for 15 minutes"
  namespace           = "AWS/EC2"
  metric_name         = "CPUUtilization"
  dimensions          = { InstanceId = aws_instance.otto_prod.id }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  threshold           = 80
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "memory_high" {
  alarm_name          = "otto-prod-memory-high"
  alarm_description   = "otto-prod's memory has been above 90% for 10 minutes (2 GB, ~1.6 GB of it compose limits)"
  namespace           = "CWAgent"
  metric_name         = "mem_used_percent"
  dimensions          = { InstanceId = aws_instance.otto_prod.id }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 2
  threshold           = 90
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "breaching" # no data: the agent (or the server) is down
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "disk_high" {
  alarm_name          = "otto-prod-disk-high"
  alarm_description   = "otto-prod's disk is over 85% full (images, Postgres, logs)"
  namespace           = "CWAgent"
  metric_name         = "disk_used_percent"
  dimensions          = { InstanceId = aws_instance.otto_prod.id }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 85
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "log_errors" {
  alarm_name          = "otto-prod-log-errors"
  alarm_description   = "5+ error lines in the stack's logs in 5 minutes (details in Sentry, or Logs Insights on /otto/prod)"
  namespace           = "Otto"
  metric_name         = aws_cloudwatch_log_metric_filter.errors.metric_transformation[0].name
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
}

# --- Dashboard --------------------------------------------------------------------------------

resource "aws_cloudwatch_dashboard" "otto" {
  dashboard_name = "otto-prod"
  dashboard_body = jsonencode({
    widgets = [
      {
        type = "metric", x = 0, y = 0, width = 12, height = 6
        properties = {
          title   = "CPU and credits"
          region  = var.region
          metrics = [
            ["AWS/EC2", "CPUUtilization", "InstanceId", aws_instance.otto_prod.id],
            ["AWS/EC2", "CPUCreditBalance", "InstanceId", aws_instance.otto_prod.id, { yAxis = "right" }],
          ]
        }
      },
      {
        type = "metric", x = 12, y = 0, width = 12, height = 6
        properties = {
          title   = "Memory and disk (%)"
          region  = var.region
          metrics = [
            ["CWAgent", "mem_used_percent", "InstanceId", aws_instance.otto_prod.id],
            ["CWAgent", "disk_used_percent", "InstanceId", aws_instance.otto_prod.id],
          ]
          yAxis = { left = { min = 0, max = 100 } }
        }
      },
      {
        type = "metric", x = 0, y = 6, width = 12, height = 6
        properties = {
          title   = "Error lines in the logs"
          region  = var.region
          stat    = "Sum"
          period  = 300
          metrics = [["Otto", "LogErrors"]]
        }
      },
      {
        type = "log", x = 12, y = 6, width = 12, height = 6
        properties = {
          title  = "Latest errors"
          region = var.region
          query  = "SOURCE '${local.log_group}' | fields @timestamp, @logStream, @message | filter @message like /Traceback|ERROR|failed/ | sort @timestamp desc | limit 20"
          view   = "table"
        }
      },
    ]
  })
}
