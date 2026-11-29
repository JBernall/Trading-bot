#!/bin/bash
# Re-render /opt/trading-bot/.env and secrets/tws_password.txt from SSM Parameter Store.
# Installed by user_data as /opt/trading-bot/bin/refresh-secrets.sh and run as ExecStartPre of
# trading-bot.service, so every `systemctl restart trading-bot` re-reads SSM.
# Exits non-zero (=> compose is NOT started) if the data volume is not mounted or a required
# secret is missing / still CHANGE_ME. Never prints secret values (no `set -x`).
set -euo pipefail
umask 077

APP=${APP:-/opt/trading-bot}
DATA=${DATA:-/srv/botdata}
CONF=${CONF:-/etc/trading-bot/config.env}   # REGION=..., PUBLIC=yes|no (written by user_data)
APPENV=${APPENV:-/etc/trading-bot/app.env}  # non-secret bot config, copied verbatim into .env (edit this one)
log() { echo "refresh-secrets: $*" >&2; }

# shellcheck source=/dev/null
. "$CONF"

if ! mountpoint -q "$DATA" || [ ! -f "$DATA/.mounted" ]; then
  log "REFUSING to start: $DATA is not the mounted data volume (missing mount or $DATA/.mounted marker)"
  exit 1
fi

ssm() {
  aws ssm get-parameter --region "$REGION" --with-decryption --name "/trading-bot/$1" \
    --query Parameter.Value --output text 2>/dev/null || echo CHANGE_ME
}

required="TWS_USERID TWS_PASSWORD"
optional="TELEGRAM_TOKEN TELEGRAM_CHAT_ID ANTHROPIC_API_KEY DASH_PASS_HASH"
[ "${PUBLIC:-no}" = yes ] && { required="$required DASH_PASS_HASH"; optional="TELEGRAM_TOKEN TELEGRAM_CHAT_ID ANTHROPIC_API_KEY"; }

ENV_TMP=$(mktemp)
trap 'rm -f "$ENV_TMP"' EXIT
cat "$APPENV" > "$ENV_TMP"
missing=""
for name in $required $optional; do
  val=$(ssm "$name")
  if [ "$val" = CHANGE_ME ] || [ -z "$val" ]; then
    case " $required " in *" $name "*) missing="$missing $name" ;; esac
    val=""
  fi
  case "$val" in *"'"* | *$'\n'*) log "REFUSING: /trading-bot/$name contains a quote or newline"; exit 1 ;; esac
  if [ "$name" = TWS_PASSWORD ]; then
    tws_password=$val
  else
    # Single-quoted: compose treats the value literally (bcrypt hashes contain `$`).
    printf "%s='%s'\n" "$name" "$val" >> "$ENV_TMP"
  fi
done

if [ -n "$missing" ]; then
  log "REFUSING to start: SSM parameter(s) still CHANGE_ME or unreadable:$missing"
  log "set them with: aws ssm put-parameter --overwrite --type SecureString --name /trading-bot/<NAME> --value '...'"
  log "then: sudo systemctl restart trading-bot"
  exit 1
fi

install -m 600 -o root -g root "$ENV_TMP" "$APP/.env"
install -d -m 700 -o 1000 -g 1000 "$APP/secrets"
printf '%s' "$tws_password" > "$APP/secrets/tws_password.txt"
chown 1000:1000 "$APP/secrets/tws_password.txt"
chmod 600 "$APP/secrets/tws_password.txt"
chown 1000:1000 "$DATA"
log "ok: .env and secrets refreshed from SSM"
