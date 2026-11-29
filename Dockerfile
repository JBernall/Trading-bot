# One image for both the `bot` (cron) and `dashboard` services. Multi-arch: amd64 + arm64.
FROM python:3.12-slim

ARG SUPERCRONIC_VERSION=v0.2.51
ARG SUPERCRONIC_SHA256_AMD64=cc232108374e8e2b537045f2d5eaa1229f619db314c3ba6a14d38b35dc0aa123
ARG SUPERCRONIC_SHA256_ARM64=4ae22576a78223d8ccdf5f3b3660a5cbb5288416bf0ca96afc4a36d195932b94

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PYTHONPATH=/app \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false TZ=Europe/London BOT_DB=/data/bot.db BOT_KILL_FILE=/data/KILL BOT_PAUSE_FILE=/data/PAUSE

RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && ARCH="$(dpkg --print-architecture)" \
 && case "$ARCH" in \
      amd64) SHA="$SUPERCRONIC_SHA256_AMD64" ;; \
      arm64) SHA="$SUPERCRONIC_SHA256_ARM64" ;; \
      *) echo "unsupported arch $ARCH" && exit 1 ;; \
    esac \
 && curl -fsSLo /usr/local/bin/supercronic \
      "https://github.com/aptible/supercronic/releases/download/${SUPERCRONIC_VERSION}/supercronic-linux-${ARCH}" \
 && echo "${SHA}  /usr/local/bin/supercronic" | sha256sum -c - \
 && chmod +x /usr/local/bin/supercronic

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

RUN useradd --create-home --uid 1000 bot && mkdir -p /data && chown bot:bot /data
COPY --chown=bot:bot bot/ ./bot/
COPY --chown=bot:bot deploy/ ./deploy/
COPY --chown=bot:bot .streamlit/ ./.streamlit/
USER bot
VOLUME ["/data"]

CMD ["supercronic", "/app/deploy/crontab"]
