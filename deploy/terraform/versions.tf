terraform {
  required_version = ">= 1.10" # the S3 backend's own lock file (use_lockfile) needs 1.10

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # State lives in S3, locked by a lock file next to it (no DynamoDB table). The bucket is made once
  # by hand (README.md, "First run"): it can't manage itself.
  backend "s3" {
    bucket       = "taufi-otto-tfstate"
    key          = "prod/terraform.tfstate"
    region       = "ap-south-1"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project   = "otto"
      ManagedBy = "terraform"
      Repo      = var.github_repo
    }
  }
}
