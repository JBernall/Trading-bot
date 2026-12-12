"""Daily run. ONCE per weekday after the US close. In production it is scheduled by supercronic inside the
`bot` container (deploy/crontab: 22:30 Europe/London) against the IB Gateway container (paper port 4004).

Modes:
  (default) / --dry-run : PaperBroker seeded from the DB, nothing sent anywhere; DB gets decisions/events only.
  --execute             : IBBroker. Refused on a non-paper port (paper: 4002/4004/7497) or non-DU account
                          unless --i-understand-live / BOT_ALLOW_LIVE=yes.

Env (CLI flags win): BOT_STRATEGY (ai|passive|voltarget|mark3|lite; default ai), PASSIVE_WEIGHTS (default SPY:0.6,IEF:0.4), BOT_MODE (dry-run|execute only), BOT_DB, BOT_KILL_FILE,
BOT_PAUSE_FILE, BOT_CACHE_DIR, IB_HOST/IB_PORT/IB_CLIENT_ID/IB_UNIVERSE, IB_CONNECT_RETRIES (15 s apart),
TRADING_MODE (paper|live; live + a paper IB_PORT is refused), BOT_ALLOW_LIVE=yes (same as --i-understand-live),
HEALTHCHECK_URL (GET after a healthy run; failures ignored).
Live trading = BOT_MODE=execute + TRADING_MODE=live + IB_PORT=4003 + BOT_ALLOW_LIVE=yes.
Any refusal (bad args/env, live not allowed) still writes the heartbeat and notifies.
Heartbeat: every exit writes meta.last_run = JSON {ts,date,status,orders,equity,strategy,mode,message}
(status ok|nothing|kill|mismatch|stale|error), also in dry-run. Equity/cash are converted from the
account base currency (e.g. GBP) to USD via broker.usd_rate() before guards/plan_day/DB, so `equity` is USD.

Exit codes: 0 ok / nothing to do (non-session day, already processed), 1 error (incl. IB gateway unreachable
in execute mode; heartbeat status=error), 2 kill, 3 reconcile mismatch,
4 live refused, 5 stale data.
Pause: the file $BOT_PAUSE_FILE (default ./PAUSE) -> no new entries; exits, stops and TP still managed.
Passive (BOT_STRATEGY=passive): no indicators/stops/TP; bot.passive.plan_passive rebalances to PASSIVE_WEIGHTS
(initial buy, then drift > band or first run of each calendar year), sized in the traded instrument's own shares
and USD price (broker.instrument_quote; UCITS VUAA/VDTY...). Broker holdings are the source of truth (adopted into
the DB with a warning; no exit 3). Each run cancels open orders on passive tickers and re-plans; tickers outside
the weights -> status error unless PASSIVE_LIQUIDATE_OTHERS=yes (then they are sold first). Two-phase: sells this
run, buys next run (meta.passive_pending); buys only up to cash in the instrument currency (no auto FX).
meta.last_rebalance is set once a re-plan finds nothing left (buys filled); meta.passive_state feeds the dashboard.
Runs on non-session days use the last completed session. No automatic daily-loss/drawdown kill (KILL file still
flattens at the next run); PAUSE = no buys.
Voltarget (BOT_STRATEGY=voltarget): same passive path (two-phase, broker truth, whole shares), but targets are dynamic:
on a rebalance day (bot.voltarget.is_rebalance_day) L = target_leverage(QQQ closes) -> weights QQQ/TQQQ (VOLTARGET_MAX_LEV
caps L); other days nothing unless a rebalance is pending (stored weights reused if the decision is < 7 days old).
Drawdown kill at VOLTARGET_KILL_DD (default 0.40); --execute needs VOLTARGET_MAX_LEV set.
Not enough history -> no orders. meta.voltarget_last = JSON {date, leverage, weights}.
Kill switch: the file $BOT_KILL_FILE (default ./KILL), or a daily-loss / drawdown breach -> cancel all, close all, notify, exit 2.
A breach writes the KILL file, so the bot stays stopped until a human deletes it.
"""
import argparse
import json
import logging
import math
import os
import sys
import urllib.request
from dataclasses import replace
from datetime import date
from functools import lru_cache
import exchange_calendars as xcals
import pandas as pd
from bot import config
from bot.config import Params, LITE
from bot.contracts import Position
from bot.live import guard
from bot.live.alerts import notify
from bot.live.broker import PAPER_PORTS, IBBroker, PaperBroker, contract_params, ib_port
from bot.live.state import State
from bot import ai, data, indicators, passive, signals, voltarget

log = logging.getLogger("bot.live")
LOOKBACK_DAYS = 400
CLOSE_BUFFER = pd.Timedelta(minutes=15)   # a session counts as complete this long after its (possibly early) close


@lru_cache(maxsize=1)
def _xnys():
    return xcals.get_calendar("XNYS", start="2000-01-01")


def is_session(day) -> bool:
    return bool(_xnys().is_session(pd.Timestamp(day).normalize()))


def next_session(day) -> pd.Timestamp:
    return pd.Timestamp(_xnys().date_to_session(pd.Timestamp(day).normalize(), "next") if not is_session(day)
                        else _xnys().next_session(pd.Timestamp(day).normalize())).tz_localize(None)


def prev_session(day) -> pd.Timestamp:
    d = pd.Timestamp(day).normalize()
    return pd.Timestamp(_xnys().previous_session(d) if is_session(d)
                        else _xnys().date_to_session(d, "previous")).tz_localize(None)


def _now() -> pd.Timestamp:
    return pd.Timestamp.now(tz="America/New_York")


def expected_session(now: pd.Timestamp) -> pd.Timestamp | None:
    """Most recent completed NYSE session, or None if today is not a session (weekend/holiday)."""
    today = pd.Timestamp(now.date())
    if not is_session(today):
        return None
    close = pd.Timestamp(_xnys().session_close(today))
    close = close.tz_convert(now.tz) if now.tzinfo else close.tz_convert("America/New_York").tz_localize(None)
    return today if now >= close + CLOSE_BUFFER else prev_session(today)


def last_completed_session(now: pd.Timestamp) -> pd.Timestamp:
    """Latest NYSE session whose close has passed (also on weekends/holidays)."""
    return expected_session(now) or prev_session(pd.Timestamp(now.date()))


def _whole(q) -> int:
    return int(math.floor(q + 1e-9))


def kill(broker, st, reason, execute, passive_mode=False) -> int:
    broker.cancel_all()
    held = broker.holdings() if passive_mode else broker.positions()   # passive: instrument shares, exact
    for t, q in held.items():
        if _whole(q) > 0:
            (broker.sell_market_exact if passive_mode else broker.sell_market)(t, _whole(q))
            st.log_order(t, "SELL", _whole(q), "MKT", status="kill" if execute else "dry-run")
    if execute:
        st.save_positions([])
        guard.kill_path().write_text(f"{reason}\nDelete this file to re-enable the bot.\n")
    st.log_event("CRITICAL", f"KILL: {reason}")
    notify(f"KILL SWITCH: {reason}. All orders cancelled, positions closed. Bot stopped.")
    st.hb.update(status="kill", message=reason)
    return 2


def run(args, broker=None) -> int:
    p = LITE if getattr(args, "strategy", "mark3") == "lite" else Params()
    st = State(args.db)
    st.hb = args.hb
    positions = st.load_positions()
    is_passive = getattr(args, "strategy", "") in ("passive", "voltarget")
    tickers = list(args.weights) if is_passive else config.TICKERS

    start = (pd.Timestamp.today() - pd.Timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    frames = {t: df if is_passive else indicators.add_indicators(df, p)
              for t, df in data.load_prices(tickers, start, force_refresh=True,
                                                   cache_dir=os.environ.get("BOT_CACHE_DIR", "data/cache")).items() if len(df)}
    # Never trade on an unfinished bar: drop anything dated after the last completed session (live path only).
    done = last_completed_session(_now())
    frames = {t: df[df.index <= done] for t, df in frames.items()}
    frames = {t: df for t, df in frames.items() if len(df)}
    if frames:   # dashboard: latest proxy closes (USD), written on every run that loaded prices
        st.set_meta("last_prices", json.dumps({"date": str(max(df.index[-1] for df in frames.values()).date()),
                                               "prices": {t: float(df["close"].iloc[-1]) for t, df in frames.items()}}))
    stock = [df for t, df in frames.items() if config.META.get(t, {}).get("asset_class") != "crypto"]
    # Passive may run on any day (weekly/local runs): it uses the last completed session's closes.
    expected = last_completed_session(_now()) if is_passive else expected_session(_now())
    if expected is None:
        args.hb.update(status="nothing", message="not a US session")
        return 0
    last_date = max((df.index[-1] for df in stock), default=None)
    if last_date is None or last_date < expected:
        msg = f"stale data: last bar {last_date and last_date.date()} but last session was {expected.date()}"
        st.log_event("ERROR", msg)
        notify("STOP: " + msg)
        args.hb.update(status="stale", message=msg)
        return 5
    if st.get_meta("last_processed") == str(last_date.date()):
        args.hb.update(status="nothing", message=f"{last_date.date()} already processed")
        return 0
    closes = {t: float(df["close"].iloc[-1]) for t, df in frames.items()}
    if "QQQ" in frames:   # voltarget: daily closes up to the last completed session
        args.vt_closes = [float(x) for x in frames["QQQ"]["close"]]
        args.vt_qqq_last = frames["QQQ"].index[-1]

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
        notify(f"STOP: non-paper account(s) {broker.accounts()}; set BOT_ALLOW_LIVE=yes (or --i-understand-live) to override")
        args.hb.update(status="error", message=f"refused: non-paper account(s) {broker.accounts()}")
        return 4

    passive_mode = args.strategy in ("passive", "voltarget")
    if guard.kill_file_present():
        return kill(broker, st, "KILL file present", live, passive_mode)
    usd = broker.usd_rate()   # base ccy -> USD; strategy, guards and DB equity are USD
    equity, cash = broker.equity() * usd, broker.cash() * usd
    args.hb["equity"] = equity
    if args.strategy == "voltarget":   # product can be 3x: drawdown kill from the equity peak
        peak = max([*st.equity_history(), equity])
        dd, lim = equity / peak - 1 if peak > 0 else 0.0, float(os.environ.get("VOLTARGET_KILL_DD", "0.40"))
        if dd <= -lim:
            return kill(broker, st, f"voltarget drawdown {dd:.2%} breaches -{lim:.0%}", live, True)
    if passive_mode:   # no automatic daily-loss/drawdown kill; broker holdings are the source of truth
        return _passive(args, broker, st, last_date, equity, cash)
    # Passive: no automatic daily-loss/drawdown kill (selling in a drawdown is what passive avoids).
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
            if x.stop:   # passive positions have no stop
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
        args.hb.update(status="mismatch", message="; ".join(mism))
        return 3

    by_t = {x.ticker: x for x in positions}

    def save():
        if live:
            st.save_positions(list(by_t.values()))

    save()
    if live:
        st.log_equity(last_date, equity, cash)
    if args.strategy == "ai":   # model proposes; bot.ai.to_plan + guard below enforce size/leverage/stops
        # only instruments the broker can trade (UCITS mode drops crypto/UNG/DBA): no wasted position slots
        tradable = {t: df for t, df in frames.items() if contract_params(t) is not None}
        plan, audit = ai.plan_day(tradable, last_date, positions, equity, cash)
        st.set_meta("ai_last", json.dumps({"date": str(last_date.date()), **audit}))
        st.log_event("ERROR" if "error" in audit else "INFO", "AI: " + json.dumps(audit)[:4000])
        if "error" in audit:
            notify("WARN ai: no decisions today (" + audit["error"][:200] + "); existing stops stay")
    else:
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

    fill_day = next_session(last_date)
    open_buys = broker.open_buy_tickers()
    paused = guard.pause_file_present()
    if paused and plan.entries:
        st.log_event("INFO", f"PAUSE: {len(plan.entries)} new entr(y/ies) skipped")
    for e in [] if paused else plan.entries:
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
    summary = (f"{last_date.date()} [{plan.mode}]{' PAUSED' if paused else ''} eq={equity:,.0f} cash={cash:,.0f} | "
               f"entries {len(plan.entries)} exits {len(plan.exits)} updates {len(plan.updates)} vetoed {len(violations)}")
    st.log_event("INFO", summary)
    notify(summary + ("" if live else " (dry-run)"))
    # ai-failed: no model decisions today -> not "ok" (dashboard warns, no healthcheck ping); stops still rest.
    args.hb.update(status="ai_failed" if plan.mode == "ai-failed" else "ok", message=summary)
    return 0


def _passive_stop(args, st, msg, status="error") -> int:
    st.log_event("ERROR", msg)
    notify("STOP passive: " + msg)
    args.hb.update(status=status, message=msg)
    return 1


def _passive(args, broker, st, last_date, equity, cash) -> int:
    """Passive rebalance in INSTRUMENT shares (UCITS: VUAA/VDTY...; keys stay the proxy tickers).
    Broker = source of truth for holdings. Open orders on passive tickers are cancelled and re-planned each run.
    Two-phase: a run with sells sends only the sells; buys go on a later run (meta.passive_pending).
    last_rebalance is set only when a forced re-plan finds nothing left to do (i.e. buys filled)."""
    live, tag, w = args.execute, "sent" if args.execute else "dry-run", args.weights
    today = last_date.date()
    commit = (lambda k, v: st.set_meta(k, v)) if live else (lambda k, v: None)

    if args.strategy == "voltarget" and getattr(args, "vt_qqq_last", None) != last_date:
        msg = f"QQQ last bar {getattr(args, 'vt_qqq_last', None)} != last session {last_date.date()}; no orders"
        st.log_event("ERROR", msg)
        notify("STOP voltarget: " + msg)
        args.hb.update(status="stale", message=msg)
        return 5

    # 1) Strategy switch guard: holdings/orders outside PASSIVE_WEIGHTS.
    held, open_o = broker.holdings(), broker.open_orders()
    others = sorted({t for t, q in held.items() if q and t not in w} | {t for t, _, _ in open_o if t not in w})
    if others:
        if os.environ.get("PASSIVE_LIQUIDATE_OTHERS", "").strip().lower() != "yes":
            return _passive_stop(args, st, f"holdings/orders outside PASSIVE_WEIGHTS: {', '.join(others)}. "
                                           "Close them in IBKR or set PASSIVE_LIQUIDATE_OTHERS=yes")
        for t in others:
            broker.cancel_all(t)
            st.log_order(t, "ALL", 0, "CANCEL", None, tag)
            q = _whole(held.get(t, 0))
            if q > 0:
                oid = broker.sell_market_exact(t, q)
                st.log_order(t, "SELL", q, "MKT", None, tag, oid)
                st.log_decision(last_date, t, "liquidate", f"SELL {q} (not in PASSIVE_WEIGHTS)")
        commit("passive_pending", "liquidate")
        if live:
            st.set_meta("last_processed", today)
        msg = f"{today} [passive] liquidated non-passive: {', '.join(others)}; rebalance buys next run"
        st.log_event("WARNING", msg)
        notify(msg + ("" if live else " (dry-run)"))
        args.hb.update(status="ok", message=msg)
        return 0

    # 2) Stale passive orders (unfilled buys, leftover mark3/lite stops): cancel, then plan from actual holdings.
    for t in sorted({t for t, _, _ in open_o}):
        broker.cancel_all(t)
        st.log_order(t, "ALL", 0, "CANCEL", None, tag)
        st.log_decision(last_date, t, "cancel", "stale open order(s) before passive re-plan")

    # 3) Quotes in instrument units (USD) and broker holdings adopted into the DB.
    quotes = {t: broker.instrument_quote(t) for t in w}
    if missing := [t for t, qv in quotes.items() if not qv]:
        return _passive_stop(args, st, f"no instrument price for {', '.join(missing)}")
    px = {t: qv[0] for t, qv in quotes.items()}
    ccy = {t: qv[1] for t, qv in quotes.items()}
    db = {x.ticker: x for x in st.load_positions()}
    if {t: x.qty for t, x in db.items() if x.qty} != {t: q for t, q in held.items() if q}:
        msg = (f"adopting broker holdings {dict(sorted(held.items()))} "
               f"(db had {dict(sorted((t, x.qty) for t, x in db.items()))})")
        st.log_event("WARNING", "passive: " + msg)
        if db:
            notify("WARN passive: " + msg)
    if live:
        st.save_positions([Position(t, q, db[t].entry_price if t in db else px[t],
                                    db[t].entry_date if t in db else last_date, 0.0, 0.0) for t, q in held.items()])
        st.log_equity(last_date, equity, cash)

    # 4) Plan (forced while a rebalance is in progress).
    pending = st.get_meta("passive_pending") or ""
    lr = st.get_meta("last_rebalance")
    lr = date.fromisoformat(lr) if lr else None
    force = bool(pending)
    if args.strategy == "voltarget":
        vl = json.loads(st.get_meta("voltarget_last") or "{}")
        ld = date.fromisoformat(vl["date"]) if vl.get("date") else None   # last leverage DECISION (not the fills)
        rb_day = voltarget.is_rebalance_day(today, ld, next_session(today).date())
        why = None
        if rb_day:   # always re-decide: the new decision replaces any pending one
            lev = voltarget.target_leverage(getattr(args, "vt_closes", []))
            if lev is None:
                msg = f"{today} [voltarget] not enough QQQ history; no orders"
                st.log_event("INFO", msg)
                notify(msg + ("" if live else " (dry-run)"))
                args.hb.update(status="ok", message=msg)
                return 0
            vw = voltarget.weights(lev)
            w = {**w, **vw}
            commit("voltarget_last", json.dumps({"date": str(today), "leverage": lev, "weights": vw}))
            st.log_decision(last_date, voltarget.ONE_X, "voltarget", f"L={lev:.2f} weights={vw}")
            why, force = f"voltarget L={lev:.2f}", True
        elif pending and vl.get("weights") and ld and (today - ld).days < 7:   # finish with the weights decided
            w = {**w, **vl["weights"]}
            why = f"pending {pending}"
        elif pending:
            commit("passive_pending", "")
            msg = f"voltarget: stale pending rebalance dropped (last decision {ld}); waiting for next rebalance day"
            st.log_event("WARNING", msg)
            notify(msg + ("" if live else " (dry-run)"))
            pending = force = ""
        if not live:
            vt_note = (f"dry-run: {today} {'IS' if rb_day else 'is NOT'} a rebalance day (last decision {ld}); "
                       "proxy prices, UCITS share counts not meaningful")
    else:
        why = f"pending {pending}" if pending else passive.needs_rebalance(px, held, equity, w, lr, today)
    orders = passive.plan_passive(px, held, cash, equity, w, lr, today, force=force) if why else []
    sells = [o for o in orders if o.side == "SELL"]
    buys = [] if sells else [o for o in orders if o.side == "BUY"]
    notes = []
    if why and not orders:
        commit("last_rebalance", today)
        commit("passive_pending", "")
        notes.append("rebalance complete")
    paused = guard.pause_file_present()
    if paused and buys:
        st.log_event("INFO", "PAUSE: passive buys skipped")
        buys = []
    prices = {o.ticker: round(px[o.ticker] * 1.005, 2) if o.side == "BUY" else px[o.ticker] for o in sells + buys}
    # Buys only up to the cash held in the instrument's currency (no margin, no automatic FX).
    if buys:
        cash_c, kept = broker.cash_usd_by_currency(), []
        for o in buys:
            avail = cash_c.get(ccy[o.ticker], 0.0) - passive.CASH_BUFFER * equity * (ccy[o.ticker] == "USD")
            q = min(o.qty, _whole(max(avail, 0) / prices[o.ticker]))
            if q * prices[o.ticker] < passive.MIN_ORDER_USD or q < 1:
                other = {c: v for c, v in cash_c.items() if c != ccy[o.ticker] and v > passive.MIN_ORDER_USD}
                msg = f"{o.ticker}: needs {o.qty * prices[o.ticker]:,.0f} USD in {ccy[o.ticker]}, have {avail:,.0f}"
                if other:
                    msg += (f"; tienes {', '.join(f'{c} ≈{v:,.0f} USD' for c, v in other.items())}: "
                            f"convierte {'/'.join(other)}→{ccy[o.ticker]} en IBKR")
                st.log_decision(last_date, o.ticker, "skip", msg)
                notify("WARN passive: " + msg)
                notes.append("buy skipped (cash)")
                continue
            kept.append(passive.Order(o.ticker, "BUY", q))
            cash_c[ccy[o.ticker]] = cash_c.get(ccy[o.ticker], 0.0) - q * prices[o.ticker]
        buys = kept
    todo, violations = guard.check_passive_orders(sells + buys, prices, equity, cash, w, passive.BAND)
    for v in violations:
        st.log_decision(last_date, v.split(":")[0], "guard_veto", v)
    done = 0
    for o in todo:
        if o.side == "SELL":
            oid = broker.sell_market_exact(o.ticker, o.qty)
            st.log_order(o.ticker, "SELL", o.qty, "MKT", None, tag, oid)
        else:
            oid = broker.buy_limit_exact(o.ticker, o.qty, prices[o.ticker])   # no stop in passive
            if oid is None:
                st.log_decision(last_date, o.ticker, "skip", "contract unavailable")
                continue
            st.log_order(o.ticker, "BUY", o.qty, "LMT", prices[o.ticker], tag, oid)
        st.log_decision(last_date, o.ticker, "rebalance", f"{o.side} {o.qty} ({why})")
        done += 1
    if orders:   # in progress until a later forced re-plan is empty (buys filled)
        commit("passive_pending", "buys" if sells else "confirm")
        if sells:
            notes.append("sells now, buys next run")
    if not live and args.strategy == "voltarget":
        notes.append(vt_note)
    if live:
        st.set_meta("last_processed", today)

    # 5) Dashboard state (broker holdings only; open buys are not counted as held).
    cur = passive.current_weights(px, held, equity)
    sym = {t: (contract_params(t) or {}).get("symbol", t) for t in w}
    st.set_meta("passive_state", json.dumps({
        "date": str(today), "equity_usd": equity, "cash_usd": cash,
        "holdings": {sym[t]: {"proxy": t, "shares": held.get(t, 0), "value_usd": held.get(t, 0) * px[t]} for t in w},
        "targets": {sym[t]: x for t, x in w.items()}, "weights": {sym[t]: cur.get(t, 0) for t in w},
        "drift": max((abs(cur.get(t, 0) - x) for t, x in w.items()), default=0),
        "pending_buys": bool(st.get_meta("passive_pending")) if live else bool(orders)}))
    summary = (f"{today} [{args.strategy}]{' PAUSED' if paused else ''} eq={equity:,.0f} cash={cash:,.0f} | "
               + " ".join(f"{sym[t]} {cur.get(t, 0):.0%}/{x:.0%}" for t, x in w.items())
               + f" | orders {done} vetoed {len(violations)}" + (f" ({why})" if why else "")
               + (f" | {'; '.join(notes)}" if notes else ""))
    st.log_event("INFO", summary)
    notify(summary + ("" if live else " (dry-run)"))
    args.hb.update(status="ok", message=summary)
    return 0


def _healthcheck() -> None:
    url = os.environ.get("HEALTHCHECK_URL", "").strip()
    if not url:
        return
    try:
        urllib.request.urlopen(url, timeout=10).close()
    except Exception as e:  # never break the run
        log.warning("healthcheck ping failed: %r", e)


class _ArgError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise _ArgError(message)


def _weights_ok(args) -> bool:
    try:
        args.weights = passive.parse_weights()
        return True
    except ValueError:
        return False


def _voltarget_ok(args) -> bool:
    try:
        voltarget.max_lev()
    except ValueError:
        return False
    args.weights = {voltarget.ONE_X: 0.0, voltarget.THREE_X: 0.0}   # tickers to load/guard; targets are dynamic
    return True


def _refuse(args, msg) -> int:
    log.error(msg)
    notify(f"STOP: {msg}")
    args.hb.update(status="error", message=f"refused: {msg}")
    return 4


def main(argv=None, broker=None) -> int:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ap = _Parser(prog="python -m bot.live.runner")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--execute", action="store_true")
    ap.add_argument("--i-understand-live", action="store_true")
    ap.add_argument("--db", default=os.environ.get("BOT_DB", "bot.db"))
    ap.add_argument("--strategy", default=os.environ.get("BOT_STRATEGY", "ai"))
    hb = {"status": "error", "orders": 0, "equity": None, "message": ""}
    try:
        args, err = ap.parse_args(argv), None
    except _ArgError as e:   # still write a heartbeat to the default DB
        args, err = argparse.Namespace(db=os.environ.get("BOT_DB", "bot.db"), dry_run=False, execute=False,
                                       i_understand_live=False, strategy=os.environ.get("BOT_STRATEGY", "?")), str(e)
    args.hb = hb
    mode = os.environ.get("BOT_MODE", "dry-run").strip()
    if not (args.dry_run or args.execute):
        args.execute = mode == "execute"
    st = State(args.db)
    n0 = st.db.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    rc = 1
    try:
        if err:
            rc = _refuse(args, f"bad arguments: {err}")
        elif args.strategy not in ("ai", "passive", "voltarget", "mark3", "lite"):
            rc = _refuse(args, f"BOT_STRATEGY/--strategy must be ai|passive|voltarget|mark3|lite, got {args.strategy!r}")
        elif args.strategy == "voltarget" and not _voltarget_ok(args):
            rc = _refuse(args, f"bad VOLTARGET_MAX_LEV {os.environ.get('VOLTARGET_MAX_LEV')!r}")
        elif args.strategy == "voltarget" and args.execute and "VOLTARGET_MAX_LEV" not in os.environ:
            rc = _refuse(args, "voltarget --execute requires VOLTARGET_MAX_LEV set explicitly (leverage cap is a conscious choice)")
        elif args.strategy == "passive" and not _weights_ok(args):
            rc = _refuse(args, f"bad PASSIVE_WEIGHTS {os.environ.get('PASSIVE_WEIGHTS')!r}")
        elif not (args.dry_run or args.execute) and mode != "dry-run":
            rc = _refuse(args, f"BOT_MODE must be dry-run|execute, got {mode!r} "
                               "(live = BOT_MODE=execute + TRADING_MODE=live + IB_PORT=4003 + BOT_ALLOW_LIVE=yes)")
        else:
            allow_live = args.i_understand_live or os.environ.get("BOT_ALLOW_LIVE", "").strip().lower() == "yes"
            args.i_understand_live = allow_live
            tmode = os.environ.get("TRADING_MODE", "paper").strip().lower()
            if args.execute and tmode == "live" and ib_port() in PAPER_PORTS:
                rc = _refuse(args, f"TRADING_MODE=live but IB_PORT={ib_port()} is a paper port (live: 4003)")
            elif args.execute and ib_port() not in PAPER_PORTS and not allow_live:
                rc = _refuse(args, f"--execute on non-paper port {ib_port()} (paper: {sorted(PAPER_PORTS)}); "
                                   "set BOT_ALLOW_LIVE=yes to trade live")
            else:
                rc = run(args, broker)
        if rc == 0 and hb.get("status") in ("ok", "nothing"):
            _healthcheck()
        return rc
    except ConnectionError as e:   # IB gateway unreachable after retries: documented exit 1, no traceback
        hb.update(status="error", message=f"connect failed: {e}")
        log.error("connect failed: %s", e)
        notify(f"STOP: {e}")
        return 1
    except Exception as e:
        hb.update(status="error", message=repr(e))
        notify(f"ERROR live runner: {e!r}")
        raise
    finally:
        now = pd.Timestamp.now(tz="UTC")
        out = {"ts": now.isoformat(timespec="seconds"), "date": str(now.date()), **hb,
               "orders": st.db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] - n0,
               "strategy": args.strategy, "mode": "execute" if args.execute else "dry-run"}
        st.set_meta("last_run", json.dumps(out))
        log.info("last_run %s", json.dumps(out))


if __name__ == "__main__":
    sys.exit(main())
