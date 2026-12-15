output "alerts_topic" {
  description = "The SNS topic alarms publish to"
  value       = aws_sns_topic.alerts.arn
}

output "dashboard_url" {
  value = "https://${var.region}.console.aws.amazon.com/cloudwatch/home?region=${var.region}#dashboards/dashboard/${aws_cloudwatch_dashboard.otto.dashboard_name}"
}

output "github_plan_role_arn" {
  description = "Set as the repo variable AWS_PLAN_ROLE_ARN (Settings -> Secrets and variables -> Actions -> Variables)"
  value       = aws_iam_role.github_plan.arn
}
