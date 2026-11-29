#!/bin/sh
# Run the validation backtest inside the image; outputs land in /data/results (named volume).
# Usage: docker compose run --rm bot sh /app/deploy/backtest.sh [extra validation args]
set -eu
cd /data
mkdir -p /data/results /data/cache
exec python -m bot.validation --strategy "${BOT_STRATEGY:-lite}" --universe ib --cache-dir /data/cache "$@"
