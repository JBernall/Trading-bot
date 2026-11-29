"""Dead-man check, run by cron after the daily runner (e.g. 23:30 London, weekdays):

    python -m bot.live.watchdog [--db /data/bot.db]

Alerts (Telegram) and exits 1 if meta.last_run is missing, older than the latest completed NYSE session,
or its status is not ok/nothing. Exit 0 = healthy.
"""
import argparse
import json
import os
import sys
import pandas as pd
from bot.live.alerts import notify
from bot.live.runner import _now, last_completed_session
from bot.live.state import State


def check(db: str, now: pd.Timestamp | None = None) -> str | None:
    """Problem description, or None if the last run is healthy."""
    want = last_completed_session(now if now is not None else _now())
    raw = State(db).get_meta("last_run")
    if not raw:
        return f"no run recorded (expected session {want.date()})"
    try:
        lr = json.loads(raw)
        ran = pd.Timestamp(lr["date"])
    except Exception as e:
        return f"unreadable last_run: {e!r}"
    if ran < want:
        return f"last run {ran.date()} is older than session {want.date()} (status {lr.get('status')})"
    if lr.get("status") not in ("ok", "nothing"):
        return f"last run {ran.date()} status {lr.get('status')}: {lr.get('message', '')}"
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bot.live.watchdog")
    ap.add_argument("--db", default=os.environ.get("BOT_DB", "bot.db"))
    problem = check(ap.parse_args(argv).db)
    if problem:
        notify(f"WATCHDOG: {problem}")
        return 1
    print("watchdog: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
