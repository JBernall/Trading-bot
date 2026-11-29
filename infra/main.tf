terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { Project = "trading-bot" }
  }
}

locals {
  public        = var.domain != ""
  instance_type = var.instance_type != "" ? var.instance_type : (var.arch == "arm64" ? "t4g.medium" : "t3.medium")
  secret_names  = ["TWS_USERID", "TWS_PASSWORD", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "DASH_PASS_HASH"]
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

data "aws_vpc" "default" {
  default = true
}

# Instance and data volume are pinned to one AZ so a replaced instance can always re-attach the volume.
data "aws_subnet" "pinned" {
  vpc_id            = data.aws_vpc.default.id
  availability_zone = var.availability_zone
  default_for_az    = true
}

data "aws_ssm_parameter" "ami" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-${var.arch}"
}

# ---------- Secrets ----------
# SSM parameters /trading-bot/* are NOT managed by Terraform (their values would end up in the state file).
# Create them with the AWS CLI: `terraform output set_secret_commands` (see docs/deploy.md).

# ---------- IAM: SSM Session Manager + read /trading-bot/* ----------
# NOTE: AmazonSSMManagedInstanceCore itself allows ssm:GetParameter(s) on all parameters, and the
# kms:Decrypt grant below covers any SecureString using the aws/ssm key. The role can therefore read
# every parameter in this account/region: keep this bot in a dedicated account (see docs/deploy.md).
resource "aws_iam_role" "bot" {
  name = "trading-bot-instance"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "ec2.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.bot.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "secrets" {
  name = "read-trading-bot-params"
  role = aws_iam_role.bot.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath"]
        Resource = ["arn:${data.aws_partition.current.partition}:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter/trading-bot/*"]
      },
      {
        # SecureString uses the AWS-managed aws/ssm key; decrypt only via SSM.
        Effect    = "Allow"
        Action    = "kms:Decrypt"
        Resource  = "*"
        Condition = { StringEquals = { "kms:ViaService" = "ssm.${var.region}.amazonaws.com" } }
      }
    ]
  })
}

resource "aws_iam_instance_profile" "bot" {
  name = "trading-bot-instance"
  role = aws_iam_role.bot.name
}

# ---------- Network ----------
resource "aws_security_group" "bot" {
  name        = "trading-bot"
  description = "Trading bot: no ingress unless a public domain is configured"
  vpc_id      = data.aws_vpc.default.id

  lifecycle {
    precondition {
      condition     = !local.public || (length(var.allowed_cidrs) > 0 && (var.allow_world || !contains(var.allowed_cidrs, "0.0.0.0/0")))
      error_message = "domain is set: allowed_cidrs is required (e.g. [\"203.0.113.4/32\"]); 0.0.0.0/0 needs allow_world = true."
    }
  }

  # Port 80 is world-open: Let's Encrypt HTTP-01 validation comes from unknown IPs. Caddy serves only
  # ACME challenges and HTTP->HTTPS redirects there; the dashboard (443) stays limited to allowed_cidrs.
  dynamic "ingress" {
    for_each = local.public ? [80] : []
    content {
      description = "Caddy ACME HTTP-01 + redirect"
      from_port   = 80
      to_port     = 80
      protocol    = "tcp"
      cidr_blocks = ["0.0.0.0/0"]
    }
  }

  dynamic "ingress" {
    for_each = local.public ? [443] : []
    content {
      description = "Caddy HTTPS"
      from_port   = 443
      to_port     = 443
      protocol    = "tcp"
      cidr_blocks = var.allowed_cidrs
    }
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# ---------- Compute ----------
resource "aws_instance" "bot" {
  ami                    = data.aws_ssm_parameter.ami.value
  instance_type          = local.instance_type
  iam_instance_profile   = aws_iam_instance_profile.bot.name
  vpc_security_group_ids = [aws_security_group.bot.id]
  subnet_id              = data.aws_subnet.pinned.id
  # Public IP needed for egress in the default VPC (no NAT); SG still blocks ingress.
  associate_public_ip_address = true

  metadata_options {
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 1
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 20
    encrypted   = true
  }

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    region       = var.region
    repo_url     = var.repo_url
    repo_ref     = var.repo_ref
    domain       = var.domain
    bot_mode     = var.bot_mode
    bot_strategy = var.bot_strategy
    trading_mode = var.trading_mode
    ib_universe  = var.ib_universe
  })
  user_data_replace_on_change = true

  tags = { Name = "trading-bot" }

  lifecycle {
    ignore_changes = [ami] # don't replace the box when a new AMI is published
  }
}

resource "aws_ebs_volume" "data" {
  availability_zone = var.availability_zone
  size              = 10
  type              = "gp3"
  encrypted         = true
  tags              = { Name = "trading-bot-data", Snapshot = "daily" }

  lifecycle {
    prevent_destroy = true # holds bot.db; `terraform destroy` fails until you remove this (docs/deploy.md)
  }
}

resource "aws_volume_attachment" "data" {
  device_name = "/dev/sdf"
  volume_id   = aws_ebs_volume.data.id
  instance_id = aws_instance.bot.id
  # stop the instance before detaching so the filesystem is unmounted cleanly on replacement
  stop_instance_before_detaching = true
}

resource "aws_eip" "bot" {
  count    = local.public ? 1 : 0
  domain   = "vpc"
  instance = aws_instance.bot.id
}

# ---------- Backups: DLM daily snapshots, keep 14 ----------
resource "aws_iam_role" "dlm" {
  name = "trading-bot-dlm"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "dlm.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy_attachment" "dlm" {
  role       = aws_iam_role.dlm.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSDataLifecycleManagerServiceRole"
}

resource "aws_dlm_lifecycle_policy" "data" {
  description        = "trading-bot data volume daily snapshots"
  execution_role_arn = aws_iam_role.dlm.arn
  state              = "ENABLED"

  policy_details {
    resource_types = ["VOLUME"]
    target_tags    = { Snapshot = "daily" }

    schedule {
      name      = "daily-keep-14"
      copy_tags = true
      create_rule {
        interval      = 24
        interval_unit = "HOURS"
        times         = ["03:00"]
      }
      retain_rule {
        count = 14
      }
    }
  }
}

# ---------- Monitoring ----------
resource "aws_sns_topic" "alerts" {
  name = "trading-bot-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alert_email != "" ? 1 : 0
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

resource "aws_cloudwatch_metric_alarm" "status" {
  alarm_name          = "trading-bot-status-check"
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed"
  dimensions          = { InstanceId = aws_instance.bot.id }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 3
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 1
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}
