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


COST_ALERT_BP, COST_WINDOW = 0.6, 20


def check_intraday(db: str, now: pd.Timestamp | None = None) -> str | None:
    """Intraday heartbeat/cost problems (python -m bot.live.watchdog --intraday, 16:20 ET), or None.

    No-op unless INTRADAY_ENABLED=yes. After 16:15 ET on an NYSE session, meta.last_run_intraday.date must be
    today and its status not error; the 20-session avg all-in cost (meta.intraday_costs) must be <= 0.6 bp/side.
    """
    if os.environ.get("INTRADAY_ENABLED", "no").lower() != "yes":
        return None
    import exchange_calendars as xcals
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    now = now.tz_convert("America/New_York") if now.tzinfo else now.tz_localize("America/New_York")
    st, today, problems = State(db), now.date(), []
    if xcals.get_calendar("XNYS").is_session(pd.Timestamp(today)) and (now.hour, now.minute) >= (16, 15):
        try:
            hb = json.loads(st.get_meta("last_run_intraday") or "null")
        except Exception:
            hb = None
        if not hb:
            problems.append(f"no intraday run recorded for {today}")
        elif hb.get("date") != str(today):
            problems.append(f"intraday last run {hb.get('date')} is not today {today}")
        elif hb.get("status") == "error":
            problems.append(f"intraday status error: {hb.get('message', '')}")
    try:
        last = json.loads(st.get_meta("intraday_costs") or "[]")[-COST_WINDOW:]
    except Exception:
        last = []
    n = sum(h.get("n", 0) for h in last)
    if n:
        avg = sum(h["bp"] * h.get("n", 0) for h in last) / n
        if avg > COST_ALERT_BP:
            problems.append(f"intraday {COST_WINDOW}-session avg cost {avg:.2f} bp/side > {COST_ALERT_BP}")
    return "; ".join(problems) or None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bot.live.watchdog")
    ap.add_argument("--db", default=os.environ.get("BOT_DB", "bot.db"))
    ap.add_argument("--intraday", action="store_true", help="check the intraday (MNQ) heartbeat instead")
    a = ap.parse_args(argv)
    problem = check_intraday(a.db) if a.intraday else check(a.db)
    if problem:
        notify(f"WATCHDOG: {problem}")
        return 1
    print("watchdog: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
