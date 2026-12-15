# otto-prod: one t3.small running the compose stack (deploy/compose). No inbound ports at all: the
# API comes in through the Cloudflare Tunnel, deploys and SSH through Tailscale, and the console
# through Session Manager.

resource "aws_instance" "otto_prod" {
  ami                    = "ami-006f82a1d5a27da54" # Ubuntu 24.04 LTS (x86) as launched; see ignore_changes
  instance_type          = "t3.small"
  subnet_id              = var.subnet_id
  vpc_security_group_ids = [aws_security_group.no_inbound.id]
  iam_instance_profile   = aws_iam_instance_profile.otto_prod.name

  # standard credits: CPU bursts slow down instead of adding charges
  credit_specification {
    cpu_credits = "standard"
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 30
  }

  # IMDSv2 only; a hop limit of 2 lets containers (the stack's Grafana) reach the role's credentials
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  tags = {
    Name = "otto-prod"
  }

  lifecycle {
    # the server holds the database: a plan that would replace or destroy it must fail instead
    prevent_destroy = true
    # a newer AMI is not a reason to rebuild the server; it upgrades itself (unattended-upgrades)
    ignore_changes = [ami, user_data]
  }
}

resource "aws_security_group" "no_inbound" {
  name        = "otto-no-inbound"
  description = "No inbound: the tunnel, Tailscale and Session Manager all dial out"
  vpc_id      = var.vpc_id

  # no ingress blocks: nothing reaches the server from the internet

  egress {
    description = "Everything out (images, APIs, the tunnel, Tailscale, backups)"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "otto-no-inbound"
  }

  lifecycle {
    # a security group's name and description can't change in place; the console's ones stay
    ignore_changes = [name, description, egress]
  }
}
