# Running with Docker

| service | what | exposure |
|---|---|---|
| `ib-gateway` | `ghcr.io/gnzsnz/ib-gateway:stable`, `TRADING_MODE` paper by default | internal network only (API 4003 live / 4004 paper) |
| `bot` | our image; `supercronic` runs `deploy/crontab` (weekdays 22:30 runner, 23:30 watchdog, Europe/London) | none |
| `dashboard` | Streamlit `bot/dashboard.py` | `127.0.0.1:8501` on the host |
| `caddy` | profile `public`: automatic HTTPS + basic auth for `${DOMAIN}` | 80 (ACME/redirect, open) / 443 (`allowed_cidrs`) |

All state lives in the named volume `botdata` at `/data`: `bot.db`, `PAUSE`, `KILL`, `cache/`, `results/`. Container logs rotate (json-file, 10 MB x 3 per service). Set `BOTDATA_DIR=/srv/botdata` to bind a host dir instead (it must be writable by uid 1000).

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
docker compose run --rm bot python -m bot.live.runner --dry-run --db /data/bot.db   # default BOT_STRATEGY=passive (60/40, PASSIVE_WEIGHTS); --strategy lite|mark3 for the active ones
docker compose run --rm bot python -m bot.live.watchdog          # dead-man check (exit 1 + Telegram if unhealthy)
docker compose run --rm bot sh /app/deploy/backtest.sh   # writes /data/results/*
docker compose run --rm bot ls /data/results
```

## Pause / kill switch

```sh
docker compose exec bot touch /data/PAUSE   # pause: no new entries; exits/stops still managed
docker compose exec bot touch /data/KILL    # at the next run: cancel all, sell everything at market, stay stopped
docker compose exec bot rm -f /data/PAUSE /data/KILL   # resume
```
The dashboard mounts `/data` read-write and offers the same three buttons: "⏸️ Pausar (sin nuevas entradas)", "🛑 Cerrar todo y parar", "▶️ Reanudar".

## Modes: dry-run, paper account, live

`BOT_MODE` accepts only `dry-run` or `execute`; anything else is refused (heartbeat + Telegram).

| goal | BOT_MODE | TRADING_MODE | IB_PORT | BOT_ALLOW_LIVE |
|---|---|---|---|---|
| simulation (PaperBroker, never talks to IB) | `dry-run` | any | any | – |
| IB paper account | `execute` | `paper` | `4004` | `no` |
| live (real money) | `execute` | `live` | `4003` | `yes` |

`4004`/`4003` are the gnzsnz image's socat ports (paper relays to the gateway's 4002). `TRADING_MODE=live` with a paper port, or a live port without `BOT_ALLOW_LIVE=yes`, is refused. Go live only after the paper-account run has been validated per `docs/research.md` ("Going live at IBKR"). Real money is at risk: start small and keep the KILL procedure at hand. `.env` changes need `docker compose up -d` to apply.

`HEALTHCHECK_URL` (optional): the runner GETs it after each healthy run, for an external dead-man service.
