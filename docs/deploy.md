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
# availability_zone = "eu-west-2a"  # default; instance AND data volume live here. Never change it later.
# arch      = "x86_64"            # only if the IB Gateway image fails on arm64
# domain    = "bot.example.com"   # optional: opens 80/443 for Caddy + Elastic IP
# allowed_cidrs = ["203.0.113.4/32"]  # REQUIRED with domain; 0.0.0.0/0 only with allow_world = true
EOF
terraform init
terraform plan      # read it: about 14 resources (15 with domain), nothing deleted
terraform apply
```

With `domain`: create a DNS **A record** for it pointing to `terraform output public_ip`. Port 80 is open to the world (ACME certificate issuance + HTTP→HTTPS redirect); 443 (the dashboard) is restricted to `allowed_cidrs`.

**Changing `terraform.tfvars` later** can replace the instance and rewrite `/etc/trading-bot/app.env` from these values, undoing manual edits there: re-apply them afterwards.

Defaults: `t4g.medium` (arm64, 4 GB; IB Gateway needs >= 2 GB on its own), `BOT_MODE=dry-run`, `BOT_STRATEGY=lite`, `TRADING_MODE=paper`. Instance and data volume are pinned to `availability_zone` (default subnet of that AZ), so the volume can always be re-attached. To switch to x86, set `arch = "x86_64"` (uses `t3.medium`) — this replaces the instance; the data volume survives because it is a separate resource in the same AZ with `prevent_destroy = true`.

**Terraform state.** No secret values are managed by Terraform (the SSM parameters are created with the CLI below), but keep `terraform.tfstate` private anyway (it holds account IDs, instance IDs, your IP allow-list). Do not commit it.

## 3. Set the secrets

Terraform does not create the SSM parameters (their values would land in the state file). Create them with the AWS CLI; `terraform output set_secret_commands` prints one command per secret (each starts with a space so it is not saved in shell history):

```bash
 aws ssm put-parameter --overwrite --type SecureString --region eu-west-2 --name /trading-bot/TWS_USERID --value '...'
# likewise TWS_PASSWORD (required), TELEGRAM_TOKEN, TELEGRAM_CHAT_ID (optional), DASH_PASS_HASH (required with domain)
```

On first boot, wait for provisioning to finish (`sudo tail -f /var/log/trading-bot-init.log` until it reports done). Then apply them (every service start re-reads SSM via `/opt/trading-bot/bin/refresh-secrets.sh`):

```bash
$(terraform output -raw shell_command)
sudo systemctl restart trading-bot
sudo journalctl -u trading-bot | grep refresh-secrets   # look for "refresh-secrets: ok"
# the first start builds the image: allow several minutes
```

Until the required secrets are set, the service **refuses to start** (log line `refresh-secrets: REFUSING to start: SSM parameter(s) still CHANGE_ME or unreadable: ...`) instead of letting IB Gateway loop on bad credentials. It also refuses when the data volume is not mounted (`/srv/botdata/.mounted` marker missing). Values may not contain `'` or newlines; they are written single-quoted to `.env`, so bcrypt hashes with `$` are kept intact.

Non-secret settings (`BOT_MODE`, `TRADING_MODE`, `IB_PORT`, `BOT_ALLOW_LIVE`, `HEALTHCHECK_URL`, ...) live in `/etc/trading-bot/app.env`. Edit that file (not `.env`, which is regenerated) and `sudo systemctl restart trading-bot`.

**Security notes.**
- If an instance ever booted with an older `user_data` that used `set -x`, the secrets were written to `/var/log/trading-bot-init.log`, `/var/log/cloud-init-output.log` and the EC2 console output. Rotate the IB password and the Telegram token (BotFather `/revoke`), and replace the instance.
- The instance role uses `AmazonSSMManagedInstanceCore` (needed for Session Manager), which can read **every** SSM parameter in the account/region, and can decrypt SecureStrings using the default `aws/ssm` key. Run the bot in a dedicated AWS account (or one with no other secrets in Parameter Store).

## 4. Open the dashboard

```bash
terraform output -raw dashboard_port_forward_command   # prints the command below
aws ssm start-session --target <instance-id> --document-name AWS-StartPortForwardingSession --parameters portNumber=8501,localPortNumber=8501 --region eu-west-2
```

Then browse http://localhost:8501. Nothing is exposed to the internet unless you set `domain`.

## 5. Shell and logs

```bash
$(terraform output -raw shell_command)
cd /opt/trading-bot                # readable without sudo; docker compose needs sudo
sudo docker compose ps
sudo docker compose logs -f --tail=200 bot
sudo cat /var/log/trading-bot-init.log   # provisioning log (root-only, no secrets)
sudo journalctl -u trading-bot -n 100    # service start / refresh-secrets messages
```

## 6. Update the deployment

```bash
cd /opt/trading-bot
sudo git pull
sudo install -m 700 deploy/refresh-secrets.sh bin/refresh-secrets.sh
sudo systemctl restart trading-bot    # re-reads SSM, rebuilds, recreates the containers
```

## 7. Pause, stop, and the dead-man alert

- **Pause** (no new entries; exits, stops and take-profits keep being managed): dashboard "⏸️ Pausar (sin nuevas entradas)" or `sudo docker compose exec bot touch /data/PAUSE`.
- **Close everything and stop** (at the next 22:30 run: cancel all orders, sell all positions at market, then stay stopped): dashboard "🛑 Cerrar todo y parar" or `sudo docker compose exec bot touch /data/KILL`. A daily-loss / drawdown breach writes the same file.
- **Resume**: dashboard "▶️ Reanudar" (removes both files) or `sudo docker compose exec bot rm -f /data/PAUSE /data/KILL`.
- **Watchdog**: at 23:30 London on weekdays `python -m bot.live.watchdog` sends a Telegram alert if the last run is not from the latest completed NYSE session or did not finish `ok`/`nothing`. NYSE holidays come from `exchange_calendars` (XNYS).
- Optional external dead-man: set `HEALTHCHECK_URL` (e.g. healthchecks.io ping URL) in `/etc/trading-bot/app.env`; the runner GETs it after every healthy run, so the service alerts you if the box itself is down.

## 8. Paper -> live checklist

Do not switch until the Phase 3 criteria in `PLAN.md` are met.

`BOT_MODE` only accepts `dry-run` or `execute`:
- `dry-run` uses the simulated PaperBroker and **never talks to IB** (it does not test the gateway or the account).
- Testing against the IB **paper account** = `BOT_MODE=execute` + `TRADING_MODE=paper` (+ `IB_PORT=4004`).
- **Live** = `BOT_MODE=execute` + `TRADING_MODE=live` + `IB_PORT=4003` + `BOT_ALLOW_LIVE=yes`. Any inconsistent combination is refused, recorded in the dashboard heartbeat and sent to Telegram.

1. Paper-account results (`execute` + `paper`) meet Phase 3 criteria over the agreed period.
2. Live credentials set in `/trading-bot/TWS_USERID` and `/trading-bot/TWS_PASSWORD`.
3. **IBKR 2FA:** live accounts require approving a push on IBKR Mobile at login, and IB Gateway forces a weekly re-login (Sunday). Expect to approve it every week or the bot loses its connection.
4. First set `TRADING_MODE=live`, `IB_PORT=4003`, `BOT_MODE=dry-run` in `/etc/trading-bot/app.env`, restart, check the gateway logs in. Then set `BOT_MODE=execute` and `BOT_ALLOW_LIVE=yes`, `sudo systemctl restart trading-bot`.
5. Confirm Telegram alerts (and the 23:30 watchdog) arrive.

## 9. Teardown

The data volume has `prevent_destroy = true`, so `terraform destroy` fails on purpose. To really delete everything:

```bash
# snapshot the data volume first
aws ec2 create-snapshot --region eu-west-2 --description "trading-bot final" \
  --volume-id $(aws ec2 describe-volumes --region eu-west-2 --filters Name=tag:Name,Values=trading-bot-data --query 'Volumes[0].VolumeId' --output text)
# then remove `prevent_destroy = true` from aws_ebs_volume.data in infra/main.tf
terraform destroy
for k in TWS_USERID TWS_PASSWORD TELEGRAM_TOKEN TELEGRAM_CHAT_ID DASH_PASS_HASH; do
  aws ssm delete-parameter --region eu-west-2 --name /trading-bot/$k; done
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
