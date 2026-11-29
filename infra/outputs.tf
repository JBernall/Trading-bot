output "instance_id" {
  value = aws_instance.bot.id
}

output "public_ip" {
  value = local.public ? aws_eip.bot[0].public_ip : null
}

output "dashboard_port_forward_command" {
  value = "aws ssm start-session --target ${aws_instance.bot.id} --document-name AWS-StartPortForwardingSession --parameters '{\"portNumber\":[\"8501\"],\"localPortNumber\":[\"8501\"]}' --region ${var.region}"
}

output "shell_command" {
  value = "aws ssm start-session --target ${aws_instance.bot.id} --region ${var.region}"
}

output "set_secret_commands" {
  value = [for k in local.secret_names :
    " aws ssm put-parameter --overwrite --type SecureString --region ${var.region} --name /trading-bot/${k} --value 'REPLACE_ME'"
  ]
}
