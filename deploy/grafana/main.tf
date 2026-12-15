# Otto's Grafana: a Grafana Cloud stack with a CloudWatch data source and the otto-prod dashboard,
# all as code. It reads what deploy/terraform creates (the instance, the log group, the role
# Grafana assumes) from that state, so the two never drift apart.

terraform {
  required_version = ">= 1.10"

  required_providers {
    grafana = {
      source  = "grafana/grafana"
      version = "~> 4.0"
    }
  }

  backend "s3" {
    bucket       = "taufi-otto-tfstate"
    key          = "prod/grafana.tfstate"
    region       = "ap-south-1"
    encrypt      = true
    use_lockfile = true
  }
}

# GRAFANA_AUTH: a service account token (Administration -> Users and access -> Service accounts,
# role Editor). Never in a file.
provider "grafana" {
  url = var.grafana_url
}

data "terraform_remote_state" "aws" {
  backend = "s3"
  config  = {
    bucket = "taufi-otto-tfstate"
    key    = "prod/terraform.tfstate"
    region = "ap-south-1"
  }
}

locals {
  aws = data.terraform_remote_state.aws.outputs
}

resource "grafana_data_source" "cloudwatch" {
  type = "cloudwatch"
  name = "CloudWatch (otto-prod)"
  uid  = "otto-cloudwatch"

  # Grafana Cloud assumes the role from its own AWS account: no keys stored here
  json_data_encoded = jsonencode({
    authType      = "grafana_assume_role"
    assumeRoleArn = local.aws.grafana_role_arn
    defaultRegion = var.region
  })

  lifecycle {
    precondition {
      condition     = local.aws.grafana_role_arn != null
      error_message = "Set grafana_external_id in deploy/terraform and apply it first: it creates the role Grafana assumes."
    }
  }
}

resource "grafana_folder" "otto" {
  title = "Otto"
  uid   = "otto"
}

resource "grafana_dashboard" "otto_prod" {
  folder      = grafana_folder.otto.uid
  config_json = templatefile("${path.module}/dashboards/otto-prod.json.tftpl", {
    datasource_uid = grafana_data_source.cloudwatch.uid
    instance_id    = local.aws.instance_id
    log_group_name = local.aws.log_group_name
    log_group_arn  = local.aws.log_group_arn
  })
}

output "dashboard_url" {
  value = grafana_dashboard.otto_prod.url
}
