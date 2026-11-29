# Running with Docker

| service | what | exposure |
|---|---|---|
| `ib-gateway` | `ghcr.io/gnzsnz/ib-gateway:stable`, `TRADING_MODE` paper by default | internal network only (API 4003 live / 4004 paper) |
| `bot` | our image; `supercronic` runs `deploy/crontab` (weekdays 22:30 Europe/London) | none |
| `dashboard` | Streamlit `bot/dashboard.py` | `127.0.0.1:8501` on the host |
| `caddy` | profile `public`: automatic HTTPS + basic auth for `${DOMAIN}` | 80/443 |

All state lives in the named volume `botdata` at `/data`: `bot.db`, `KILL`, `cache/`, `results/`. Set `BOTDATA_DIR=/srv/botdata` to bind a host dir instead (it must be writable by uid 1000).

## Start

```sh
cp .env.example .env          # fill in creds; never commit .env
mkdir -p secrets && printf '%s' 'your-ib-password' > secrets/tws_password.txt && chmod 600 secrets/tws_password.txt
docker compose up -d --build
docker compose --profile public up -d   # also start Caddy
```

Remote host without Caddy: `aws ssm start-session --target <instance-id> --document-name AWS-StartPortForwardingSession --parameters portNumber=8501,localPortNumber=8501`, then open http://localhost:8501.

Caddy password hash: `docker run --rm caddy:2 caddy hash-password --plaintext 'yourpass'`; put it single-quoted in `DASH_PASS_HASH`.

## Logs

```sh
docker compose logs -f bot
docker compose logs -f ib-gateway dashboard
```

## Manual runs

```sh
docker compose run --rm bot python -m bot.live.runner --dry-run --strategy lite --db /data/bot.db
docker compose run --rm bot sh /app/deploy/backtest.sh   # writes /data/results/*
docker compose run --rm bot ls /data/results
```

## Kill switch

```sh
docker compose exec bot touch /data/KILL   # halt trading
docker compose exec bot rm /data/KILL      # resume
```
The dashboard mounts `/data` read-write and can create it too.

## Paper -> live

The bot connects to `ib-gateway:4004`, the image's socat paper port (relays to the gateway's 4002). The runner must accept 4004 as a paper port, otherwise `--execute` refuses.

Going live means `TRADING_MODE=live`, `IB_PORT=4003`, `BOT_MODE=execute`, plus the runner's `--i-understand-live` override. Only do this after the paper run has been validated per `docs/research.md` ("Going live at IBKR"). Real money is at risk: start small and keep the KILL procedure at hand. `.env` changes need `docker compose up -d` to apply.
