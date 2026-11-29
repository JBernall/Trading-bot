# Deploying the trading bot to AWS (London, eu-west-2)

One small EC2 instance, no SSH (access via AWS Systems Manager), secrets in SSM Parameter Store, daily snapshots of the data volume. Terraform lives in `infra/`.

## 1. Prerequisites

- An AWS account (use an IAM user/role, not the root account).
- AWS CLI v2 configured: `aws configure` (region `eu-west-2`), then `aws sts get-caller-identity` works.
- The Session Manager plugin for the AWS CLI: https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html
- Terraform >= 1.6.

## 2. Create the infrastructure

```bash
cd infra
cat > terraform.tfvars <<'EOF'
repo_url    = "https://github.com/<you>/Trading-bot.git"
repo_ref    = "main"
alert_email = "you@example.com"   # optional; confirm the email AWS sends
# arch      = "x86_64"            # only if the IB Gateway image fails on arm64
# domain    = "bot.example.com"   # optional: opens 80/443 for Caddy + Elastic IP
EOF
terraform init
terraform plan      # read it: ~20 resources, nothing deleted
terraform apply
```

Defaults: `t4g.medium` (arm64, 4 GB; IB Gateway needs >= 2 GB on its own), `BOT_MODE=dry-run`, `BOT_STRATEGY=lite`, `TRADING_MODE=paper`. To switch to x86, set `arch = "x86_64"` (uses `t3.medium`) — this replaces the instance (the data volume survives).

## 3. Set the secrets

Terraform creates the parameters with the placeholder `CHANGE_ME` and never overwrites them afterwards. `terraform output set_secret_commands` prints one command per secret:

```bash
aws ssm put-parameter --overwrite --type SecureString --region eu-west-2 --name /trading-bot/TWS_USERID --value '...'
# likewise TWS_PASSWORD, TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, DASH_PASS_HASH
```

Tip: put a space before the command so it isn't saved in shell history. The instance reads secrets only at boot, so after setting them reboot it:

```bash
aws ec2 reboot-instances --instance-ids $(terraform output -raw instance_id)
```

(A reboot re-runs the systemd unit but not user_data. To regenerate `.env` after changing a secret, open a shell and re-run `sudo /var/lib/cloud/instance/scripts/part-001`, or edit `/opt/trading-bot/.env` by hand.)

## 4. Open the dashboard

```bash
$(terraform output -raw dashboard_port_forward_command)
```

Then browse http://localhost:8501. Nothing is exposed to the internet unless you set `domain`.

## 5. Shell and logs

```bash
$(terraform output -raw shell_command)
sudo -i
cd /opt/trading-bot
docker compose ps
docker compose logs -f --tail=200 bot
cat /var/log/trading-bot-init.log     # first-boot provisioning log
```

## 6. Update the deployment

```bash
cd /opt/trading-bot
git pull
docker compose up -d --build          # add --profile public if you use a domain
```

## 7. Paper -> live checklist

Do not switch until the Phase 3 criteria in `PLAN.md` are met.

1. Paper/dry-run results meet Phase 3 criteria over the agreed period.
2. Live credentials set in `/trading-bot/TWS_USERID` and `/trading-bot/TWS_PASSWORD`.
3. **IBKR 2FA:** live accounts require approving a push on IBKR Mobile at login, and IB Gateway forces a weekly re-login (Sunday). Expect to approve it every week or the bot loses its connection. Paper accounts usually do not need this.
4. Change `TRADING_MODE=live` first (keep `BOT_MODE=dry-run`), verify the connection and data, then change `BOT_MODE` to live. Either edit `/opt/trading-bot/.env` and `docker compose up -d`, or change the Terraform variables (note: changing them replaces the instance because user_data changes).
5. Confirm Telegram alerts arrive.

## 8. Teardown

```bash
# snapshot the data volume first
aws ec2 create-snapshot --region eu-west-2 --description "trading-bot final" \
  --volume-id $(aws ec2 describe-volumes --region eu-west-2 --filters Name=tag:Name,Values=trading-bot-data --query 'Volumes[0].VolumeId' --output text)
terraform destroy
```

DLM snapshots already taken remain (and are billed) until you delete them.

## Rough monthly cost (eu-west-2, on-demand, 2026 list prices, approximate)

| Item | ~USD/month |
|---|---|
| t4g.medium (24x7) | ~27 (t3.medium ~35) |
| EBS gp3 20 GB + 10 GB | ~2.8 |
| Snapshots (14 x incremental, small) | ~0.5 |
| Public IPv4 address (instance or EIP) | ~3.7 |
| SSM, Parameter Store (standard), SNS, 1 alarm | ~0.1 |
| Data transfer out (low) | ~1 |
| **Total** | **~35 (x86: ~43)** |

A 1-year Savings Plan cuts the compute line by roughly a third.
