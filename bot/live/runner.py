"""Daily paper-trading run (Phase 3). Run ONCE per day after the US close, e.g. via cron:

    # 22:30 Europe/Madrid, Mon-Fri (US close 22:00 CET); IB Gateway (paper, port 4002) must be running
    30 22 * * 1-5  cd /path/to/Trading-bot && .venv/bin/python -m bot.live.runner --execute --db bot.db >> logs/live.log 2>&1

Modes:
  (default) / --dry-run : PaperBroker seeded from the DB, nothing sent anywhere, positions not persisted.
  --execute             : IBBroker. Refused on a non-paper port (paper = 4002/7497) unless --i-understand-live.

Kill switch: a file named KILL in the cwd, or a daily-loss / drawdown breach -> cancel all, close all, notify, exit 2.
"""
import argparse
import sys
from dataclasses import replace
import pandas as pd
from bot import config
from bot.config import Params
from bot.contracts import Position
from bot.live import guard
from bot.live.alerts import notify
from bot.live.broker import PAPER_PORTS, IBBroker, PaperBroker, contract_params, ib_port
from bot.live.state import State
from bot import data, indicators, signals

LOOKBACK_DAYS = 400


def kill(broker, st, reason) -> int:
    broker.cancel_all()
    for t, q in broker.positions().items():
        if q > 0:
            broker.sell_market(t, q)
            st.log_order(t, "SELL", q, "MKT", status="kill")
    st.save_positions([])
    st.log_event("CRITICAL", f"KILL: {reason}")
    notify(f"KILL SWITCH: {reason}. All orders cancelled, positions closed. Bot stopped.")
    return 2


def run(args, broker=None) -> int:
    p = Params()
    st = State(args.db)
    positions = st.load_positions()

    start = (pd.Timestamp.today() - pd.Timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    frames = {t: indicators.add_indicators(df, p) for t, df in data.load_prices(config.TICKERS, start).items() if len(df)}
    last_date = max(df.index[-1] for df in frames.values())
    closes = {t: float(df["close"].iloc[-1]) for t, df in frames.items()}

    if broker is None:
        broker = IBBroker() if args.execute else PaperBroker(
            cash=st.db.execute("SELECT cash FROM equity ORDER BY date DESC LIMIT 1").fetchone()[0]
            if st.equity_history() else config.INITIAL_CAPITAL,
            positions={x.ticker: x.qty for x in positions}, prices=closes)
    tag = "sent" if args.execute else "dry-run"

    if guard.kill_file_present():
        return kill(broker, st, "KILL file present")

    # Pending entries (entry_date == today's bar) that the broker did not fill: DAY order expired -> drop.
    bpos = broker.positions()
    kept = []
    for x in positions:
        if pd.Timestamp(x.entry_date) >= last_date and x.ticker not in bpos:
            st.log_decision(last_date, x.ticker, "unfilled", f"limit {x.entry_price}")
            continue
        if pd.Timestamp(x.entry_date) >= last_date:
            x = replace(x, qty=bpos[x.ticker])   # adopt actual (possibly partial) fill
        kept.append(x)
    positions = kept

    mism = guard.reconcile({x.ticker: x.qty for x in positions}, bpos)
    if mism:
        st.log_event("ERROR", "reconcile: " + "; ".join(mism))
        notify("STOP: DB vs broker mismatch: " + "; ".join(mism))
        return 3

    equity, cash = broker.equity(), broker.cash()
    reason = guard.check_kill(st.equity_history(), equity)
    if reason:
        return kill(broker, st, reason)
    st.log_equity(last_date, equity, cash)

    # Resting TP crossed today: sell tp1 fraction, move stop to entry (mirrors backtest).
    for i, x in enumerate(positions):
        df = frames.get(x.ticker)
        if df is None or x.tp1_done or df["high"].iloc[-1] < x.take_profit or pd.Timestamp(x.entry_date) >= last_date:
            continue
        q = x.qty * p.tp1_fraction
        broker.sell_market(x.ticker, q)
        st.log_order(x.ticker, "SELL", q, "MKT", x.take_profit, tag)
        x = replace(x, qty=x.qty - q, tp1_done=True, stop=x.entry_price)
        broker.set_stop(x.ticker, x.qty, x.stop)
        st.log_order(x.ticker, "SELL", x.qty, "STP", x.stop, tag)
        st.log_decision(last_date, x.ticker, "tp1", f"high>={x.take_profit}")
        positions[i] = x

    plan = signals.plan_day(frames, last_date, positions, equity, cash, p)
    plan, violations = guard.check_orders(plan, equity)
    for v in violations:
        st.log_decision(last_date, v.split(":")[0], "guard_veto", v)
    for t, why in plan.vetoes.items():
        st.log_decision(last_date, t, "veto", why)

    by_t = {x.ticker: x for x in positions}
    for ex in plan.exits:
        if ex.ticker not in by_t:
            continue
        broker.cancel_all(ex.ticker)
        oid = broker.sell_market(ex.ticker, ex.qty)
        st.log_order(ex.ticker, "SELL", ex.qty, "MKT", None, tag, oid)
        st.log_decision(last_date, ex.ticker, "exit", ex.reason)
        x = by_t[ex.ticker]
        by_t[ex.ticker] = replace(x, qty=x.qty - ex.qty)
    for u in plan.updates:
        x = by_t.get(u.ticker)
        if x is None or x.qty <= 0:
            continue
        oid = broker.set_stop(u.ticker, x.qty, u.stop)
        st.log_order(u.ticker, "SELL", x.qty, "STP", u.stop, tag, oid)
        st.log_decision(last_date, u.ticker, "update", f"stop={u.stop} tp={u.take_profit}")
        by_t[u.ticker] = replace(x, stop=u.stop, take_profit=u.take_profit)
    fill_day = last_date + pd.offsets.BDay(1)
    for e in plan.entries:
        if contract_params(e.ticker) is None:
            st.log_decision(last_date, e.ticker, "skip", "unsupported at broker")
            notify(f"WARN {e.ticker} unsupported, entry skipped")
            continue
        oid = broker.buy_limit(e.ticker, e.qty, e.limit_price, stop=e.stop)
        st.log_order(e.ticker, "BUY", e.qty, "LMT", e.limit_price, tag, oid)
        st.log_decision(last_date, e.ticker, "entry", f"limit={e.limit_price} stop={e.stop} tp={e.take_profit}")
        # Recorded as pending; next run drops it if unfilled or adopts the broker's fill qty.
        by_t[e.ticker] = Position(e.ticker, e.qty, e.limit_price, fill_day, e.stop, e.take_profit, False, e.leverage)

    if args.execute:
        st.save_positions(list(by_t.values()))
    summary = (f"{last_date.date()} [{plan.mode}] eq={equity:,.0f} cash={cash:,.0f} | "
               f"entries {len(plan.entries)} exits {len(plan.exits)} updates {len(plan.updates)} vetoed {len(violations)}")
    st.log_event("INFO", summary)
    notify(summary + ("" if args.execute else " (dry-run)"))
    return 0


def main(argv=None, broker=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bot.live.runner")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--execute", action="store_true")
    ap.add_argument("--i-understand-live", action="store_true")
    ap.add_argument("--db", default="bot.db")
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
