# The launch-day budget (the console's "Monthly cost budget" template): email at 85% and 100% of
# actual spend, and when the forecast passes 100%.

resource "aws_budgets_budget" "monthly" {
  name         = "otto-monthly"
  budget_type  = "COST"
  limit_amount = format("%.1f", var.budget_amount_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 85
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }

  lifecycle {
    ignore_changes = [time_period_start] # set by AWS when the budget was made
  }
}
