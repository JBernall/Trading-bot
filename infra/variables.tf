variable "region" {
  type    = string
  default = "eu-west-2"
}

variable "arch" {
  description = "arm64 (Graviton, t4g) or x86_64 (t3). Switch to x86_64 if the IB Gateway image has no arm64 build."
  type        = string
  default     = "arm64"
  validation {
    condition     = contains(["arm64", "x86_64"], var.arch)
    error_message = "arch must be arm64 or x86_64."
  }
}

variable "instance_type" {
  description = "Override instance type. Empty = t4g.medium (4 GB) for arm64, t3.medium for x86_64."
  type        = string
  default     = ""
}

variable "repo_url" {
  type    = string
  default = "https://github.com/CHANGE_ME/Trading-bot.git"
}

variable "repo_ref" {
  type    = string
  default = "main"
}

variable "domain" {
  description = "Public domain for Caddy (HTTPS). Empty = no public ingress, dashboard via SSM port-forward only."
  type        = string
  default     = ""
}

variable "availability_zone" {
  description = "AZ for the instance and the data volume (must stay fixed: the EBS volume cannot move AZ)."
  type        = string
  default     = "eu-west-2a"
}

variable "allowed_cidrs" {
  description = "CIDRs allowed to reach 80/443. Required when domain is set (no default)."
  type        = list(string)
  default     = []
}

variable "allow_world" {
  description = "Set true to allow allowed_cidrs to contain 0.0.0.0/0 (dashboard reachable from anywhere, behind basic auth)."
  type        = bool
  default     = false
}

variable "alert_email" {
  description = "Email for CloudWatch alarm notifications (optional; confirm the SNS subscription email)."
  type        = string
  default     = ""
}

variable "bot_mode" {
  description = "dry-run (simulated PaperBroker, never talks to IB) or execute (sends orders to the gateway)."
  type        = string
  default     = "dry-run"
  validation {
    condition     = contains(["dry-run", "execute"], var.bot_mode)
    error_message = "bot_mode must be dry-run or execute (live trading is TRADING_MODE=live + BOT_ALLOW_LIVE=yes)."
  }
}

variable "bot_strategy" {
  description = "passive (default, recommended for small accounts) | lite | mark3."
  type        = string
  default     = "passive"
  validation {
    condition     = contains(["passive", "lite", "mark3"], var.bot_strategy)
    error_message = "bot_strategy must be passive, lite or mark3."
  }
}

variable "trading_mode" {
  description = "IBKR trading mode: paper or live."
  type        = string
  default     = "paper"
  validation {
    condition     = contains(["paper", "live"], var.trading_mode)
    error_message = "trading_mode must be paper or live."
  }
}

variable "ib_universe" {
  type    = string
  default = ""
}
