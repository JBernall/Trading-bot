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

variable "allowed_cidrs" {
  description = "CIDRs allowed to reach 80/443 when domain is set."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "alert_email" {
  description = "Email for CloudWatch alarm notifications (optional; confirm the SNS subscription email)."
  type        = string
  default     = ""
}

variable "bot_mode" {
  type    = string
  default = "dry-run"
}

variable "bot_strategy" {
  type    = string
  default = "lite"
}

variable "trading_mode" {
  description = "IBKR trading mode: paper or live."
  type        = string
  default     = "paper"
}

variable "ib_universe" {
  type    = string
  default = ""
}
