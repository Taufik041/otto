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

# read by deploy/grafana through terraform_remote_state
output "instance_id" {
  value = aws_instance.otto_prod.id
}

output "log_group_name" {
  value = aws_cloudwatch_log_group.stack.name
}

output "log_group_arn" {
  value = aws_cloudwatch_log_group.stack.arn
}

output "grafana_role_arn" {
  description = "The role Grafana's CloudWatch data source assumes (null until grafana_external_id is set)"
  value       = one(aws_iam_role.grafana[*].arn)
}
