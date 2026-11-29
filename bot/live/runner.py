"""Daily paper-trading run (Phase 3). Run ONCE per day after the US close, e.g. via cron:

    # 22:30 Europe/Madrid, Mon-Fri (US close 22:00 CET); IB Gateway (paper, port 4002) must be running
    30 22 * * 1-5  cd /path/to/Trading-bot && .venv/bin/python -m bot.live.runner --execute --db bot.db >> logs/live.log 2>&1

Modes:
  (default) / --dry-run : PaperBroker seeded from the DB, nothing sent anywhere; DB gets decisions/events only.
  --execute             : IBBroker. Refused on a non-paper port (4002/7497) or non-DU account unless --i-understand-live.

Exit codes: 0 ok / nothing to do (non-session day, already processed), 2 kill, 3 reconcile mismatch,
4 live refused, 5 stale data.
Kill switch: a file named KILL in the cwd, or a daily-loss / drawdown breach -> cancel all, close all, notify, exit 2.
A breach writes the KILL file, so the bot stays stopped until a human deletes it.
"""
import argparse
import math
import sys
from dataclasses import replace
from pathlib import Path
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar
from bot import config
from bot.config import Params, LITE
from bot.contracts import Position
from bot.live import guard
from bot.live.alerts import notify
from bot.live.broker import PAPER_PORTS, IBBroker, PaperBroker, contract_params, ib_port
from bot.live.state import State
from bot import data, indicators, signals

LOOKBACK_DAYS = 400
SESSION = pd.offsets.CustomBusinessDay(calendar=USFederalHolidayCalendar())


def _now() -> pd.Timestamp:
    return pd.Timestamp.now(tz="America/New_York")


def expected_session(now: pd.Timestamp) -> pd.Timestamp | None:
    """Most recent completed US session, or None if today is not a session (weekend/holiday)."""
    today = pd.Timestamp(now.date())
    if not SESSION.is_on_offset(today):
        return None
    return today if now.hour >= 16 else today - SESSION


def _whole(q) -> int:
    return int(math.floor(q + 1e-9))


def kill(broker, st, reason, execute) -> int:
    broker.cancel_all()
    for t, q in broker.positions().items():
        if _whole(q) > 0:
            broker.sell_market(t, _whole(q))
            st.log_order(t, "SELL", _whole(q), "MKT", status="kill" if execute else "dry-run")
    if execute:
        st.save_positions([])
        Path(guard.KILL_FILE).write_text(f"{reason}\nDelete this file to re-enable the bot.\n")
    st.log_event("CRITICAL", f"KILL: {reason}")
    notify(f"KILL SWITCH: {reason}. All orders cancelled, positions closed. Bot stopped.")
    return 2


def run(args, broker=None) -> int:
    p = LITE if getattr(args, "strategy", "mark3") == "lite" else Params()
    st = State(args.db)
    positions = st.load_positions()

    start = (pd.Timestamp.today() - pd.Timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    frames = {t: indicators.add_indicators(df, p)
              for t, df in data.load_prices(config.TICKERS, start, force_refresh=True).items() if len(df)}
    stock = [df for t, df in frames.items() if config.META.get(t, {}).get("asset_class") != "crypto"]
    expected = expected_session(_now())
    if expected is None:
        print("Not a US session today: nothing to do.")
        return 0
    last_date = max((df.index[-1] for df in stock), default=None)
    if last_date is None or last_date < expected:
        msg = f"stale data: last bar {last_date and last_date.date()} but last session was {expected.date()}"
        st.log_event("ERROR", msg)
        notify("STOP: " + msg)
        return 5
    if st.get_meta("last_processed") == str(last_date.date()):
        print(f"{last_date.date()} already processed: nothing to do.")
        return 0
    closes = {t: float(df["close"].iloc[-1]) for t, df in frames.items()}

    if broker is None:
        broker = IBBroker() if args.execute else PaperBroker(
            cash=st.db.execute("SELECT cash FROM equity ORDER BY date DESC LIMIT 1").fetchone()[0]
            if st.equity_history() else config.INITIAL_CAPITAL,
            positions={x.ticker: x.qty for x in positions}, prices=closes)
    broker.ref_prices = closes   # IBBroker scales proxy-unit prices/qty to UCITS instruments
    try:
        return _trade(args, broker, st, p, frames, positions, last_date)
    finally:
        broker.disconnect()


def _trade(args, broker, st, p, frames, positions, last_date) -> int:
    live = args.execute
    tag = "sent" if live else "dry-run"
    if live and not args.i_understand_live and any(not a.startswith("DU") for a in broker.accounts()):
        notify(f"STOP: non-paper account(s) {broker.accounts()}; pass --i-understand-live to override")
        return 4

    if guard.kill_file_present():
        return kill(broker, st, "KILL file present", live)
    equity, cash = broker.equity(), broker.cash()
    reason = guard.check_kill(st.equity_history(), equity)
    if reason:
        return kill(broker, st, reason, live)

    # Pending entries (entry_date == today's bar): cancel any still-open order, drop if unfilled,
    # else adopt the broker's actual (possibly partial) fill qty / avg cost and resize the stop.
    bpos, costs = broker.positions(), broker.avg_costs()
    open_buys, kept = broker.open_buy_tickers(), []
    for x in positions:
        if pd.Timestamp(x.entry_date) >= last_date:
            if x.ticker in open_buys:
                broker.cancel_all(x.ticker)
                st.log_order(x.ticker, "BUY", x.qty, "CANCEL", None, tag)
            if x.ticker not in bpos:
                st.log_decision(last_date, x.ticker, "unfilled", f"limit {x.entry_price}")
                continue
            x = replace(x, qty=bpos[x.ticker], entry_price=costs.get(x.ticker) or x.entry_price)
            broker.set_stop(x.ticker, _whole(x.qty), x.stop)
            st.log_order(x.ticker, "SELL", _whole(x.qty), "STP", x.stop, tag)
        kept.append(x)

    # Stops filled at the broker: record as exits, drop (or resize) in DB.
    fills, positions = broker.stop_fills(), []
    for x in kept:
        if x.ticker in fills and pd.Timestamp(x.entry_date) < last_date:
            st.log_decision(last_date, x.ticker, "exit", f"stop filled {fills[x.ticker]} @ ~{x.stop}")
            st.log_order(x.ticker, "SELL", fills[x.ticker], "STP", x.stop, "filled")
            if not bpos.get(x.ticker):
                continue
            x = replace(x, qty=bpos[x.ticker])
        positions.append(x)

    mism = guard.reconcile({x.ticker: x.qty for x in positions}, bpos)
    if mism:
        st.log_event("ERROR", "reconcile: " + "; ".join(mism))
        notify("STOP: DB vs broker mismatch: " + "; ".join(mism))
        return 3

    by_t = {x.ticker: x for x in positions}

    def save():
        if live:
            st.save_positions(list(by_t.values()))

    save()
    if live:
        st.log_equity(last_date, equity, cash)

    plan = signals.plan_day(frames, last_date, positions, equity, cash, p)
    plan, violations = guard.check_orders(plan, equity)
    for v in violations:
        st.log_decision(last_date, v.split(":")[0], "guard_veto", v)
    for t, why in plan.vetoes.items():
        st.log_decision(last_date, t, "veto", why)
    exiting = {e.ticker for e in plan.exits}

    # Resting TP crossed today: sell tp1 fraction, move stop to entry (mirrors backtest). Skipped if exiting.
    for t, x in list(by_t.items()):
        df = frames.get(t)
        if (t in exiting or df is None or x.tp1_done or df["high"].iloc[-1] < x.take_profit
                or pd.Timestamp(x.entry_date) >= last_date):
            continue
        q = _whole(x.qty * p.tp1_fraction)
        if q <= 0:
            continue
        oid = broker.sell_market(t, q)
        st.log_order(t, "SELL", q, "MKT", x.take_profit, tag, oid)
        x = replace(x, qty=x.qty - q, tp1_done=True, stop=x.entry_price)
        broker.set_stop(t, _whole(x.qty), x.stop)
        st.log_order(t, "SELL", _whole(x.qty), "STP", x.stop, tag)
        st.log_decision(last_date, t, "tp1", f"high>={x.take_profit}")
        by_t[t] = x
        save()

    held = broker.positions()
    for ex in plan.exits:
        x = by_t.get(ex.ticker)
        if x is None:
            continue
        have = held.get(ex.ticker, 0)
        q = _whole(have if ex.qty >= x.qty - 1e-9 else min(ex.qty, have))
        if q <= 0:
            continue
        broker.cancel_all(ex.ticker)   # only this ticker's resting orders; the exit is placed after
        oid = broker.sell_market(ex.ticker, q)
        st.log_order(ex.ticker, "SELL", q, "MKT", None, tag, oid)
        st.log_decision(last_date, ex.ticker, "exit", ex.reason)
        by_t[ex.ticker] = replace(x, qty=have - q)
        if _whole(have - q) > 0:   # partial exit: re-protect the remainder
            broker.set_stop(ex.ticker, _whole(have - q), x.stop)
        save()
    for u in plan.updates:
        x = by_t.get(u.ticker)
        if x is None or _whole(x.qty) <= 0 or u.ticker in exiting:
            continue
        oid = broker.set_stop(u.ticker, _whole(x.qty), u.stop)
        st.log_order(u.ticker, "SELL", _whole(x.qty), "STP", u.stop, tag, oid)
        st.log_decision(last_date, u.ticker, "update", f"stop={u.stop} tp={u.take_profit}")
        by_t[u.ticker] = replace(x, stop=u.stop, take_profit=u.take_profit)
        save()

    fill_day = last_date + SESSION
    open_buys = broker.open_buy_tickers()
    for e in plan.entries:
        q = _whole(e.qty)
        if contract_params(e.ticker) is None:
            st.log_decision(last_date, e.ticker, "skip", "unsupported at broker")
            notify(f"WARN {e.ticker} unsupported, entry skipped")
            continue
        if q <= 0 or e.ticker in open_buys:
            st.log_decision(last_date, e.ticker, "skip", "qty<1" if q <= 0 else "open BUY already at broker")
            continue
        oid = broker.buy_limit(e.ticker, q, e.limit_price, stop=e.stop)
        if oid is None:
            st.log_decision(last_date, e.ticker, "skip", "contract unavailable")
            continue
        st.log_order(e.ticker, "BUY", q, "LMT", e.limit_price, tag, oid)
        st.log_decision(last_date, e.ticker, "entry", f"limit={e.limit_price} stop={e.stop} tp={e.take_profit}")
        # Recorded as pending; next run drops it if unfilled or adopts the broker's fill qty.
        by_t[e.ticker] = Position(e.ticker, q, e.limit_price, fill_day, e.stop, e.take_profit, False, e.leverage)
        save()

    if live:
        st.set_meta("last_processed", last_date.date())
    summary = (f"{last_date.date()} [{plan.mode}] eq={equity:,.0f} cash={cash:,.0f} | "
               f"entries {len(plan.entries)} exits {len(plan.exits)} updates {len(plan.updates)} vetoed {len(violations)}")
    st.log_event("INFO", summary)
    notify(summary + ("" if live else " (dry-run)"))
    return 0


def main(argv=None, broker=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bot.live.runner")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--execute", action="store_true")
    ap.add_argument("--i-understand-live", action="store_true")
    ap.add_argument("--db", default="bot.db")
    ap.add_argument("--strategy", choices=["mark3", "lite"], default="mark3")
    args = ap.parse_args(argv)
    if args.execute and ib_port() not in PAPER_PORTS and not args.i_understand_live:
        print(f"Refusing --execute on non-paper port {ib_port()} (paper: {sorted(PAPER_PORTS)}). "
              "Pass --i-understand-live to override.", file=sys.stderr)
        return 4
    try:
        return run(args, broker)
    except Exception as e:
        notify(f"ERROR live runner: {e!r}")
        raise


if __name__ == "__main__":
    sys.exit(main())
