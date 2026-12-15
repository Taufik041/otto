variable "region" {
  description = "Where Otto's server, bucket and alarms live"
  type        = string
  default     = "ap-south-1"
}

variable "github_repo" {
  description = "owner/name of the repo whose Actions may run terraform plan (OIDC)"
  type        = string
  default     = "Taufik041/otto"
}

# The server and its network were made by hand on launch day (docs/deploy.md) and are imported
# (imports.tf), not created: these are their IDs.
variable "instance_id" {
  description = "otto-prod"
  type        = string
}

variable "subnet_id" {
  description = "otto-prod's subnet (the default VPC's)"
  type        = string
}

variable "vpc_id" {
  description = "otto-prod's VPC (the default one)"
  type        = string
}

variable "security_group_id" {
  description = "otto-no-inbound"
  type        = string
}

variable "backup_bucket" {
  description = "The nightly pg_dump bucket (deploy/backup)"
  type        = string
}

variable "alert_email" {
  description = "Where alarms and budget alerts go (SNS asks this address to confirm once)"
  type        = string
}

variable "budget_amount_usd" {
  description = "The otto-monthly budget, in USD"
  type        = number
  default     = 20
}

variable "log_retention_days" {
  description = "How long CloudWatch keeps the stack's logs"
  type        = number
  default     = 14
}

variable "account_id" {
  description = "The AWS account (import IDs need it as a plain value, known before any API call)"
  type        = string
}

variable "grafana_external_id" {
  description = "The Grafana Cloud stack's ID (its CloudWatch data source page shows it as the external ID); empty: no Grafana role"
  type        = string
  default     = ""
}

variable "grafana_aws_account_id" {
  description = "The AWS account Grafana Cloud assumes roles from (shown on the same page)"
  type        = string
  default     = "008923505280"
}
