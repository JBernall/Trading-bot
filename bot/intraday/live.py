"""Paper-trading runner for the noise-area strategy on MNQ (IBKR). `python -m bot.intraday.live`.

Started by supercronic (deploy/crontab.intraday, CRON_TZ=America/New_York) at 09:25 ET on weekdays; exits after
being flat at close-5 min (15:55 ET, 12:55 on half-days) + 1 min. Non-sessions (XNYS) -> heartbeat "nothing".

Signals = `bot.intraday.backtest.NoiseArea` itself (start_day/on_bar called on completed 5-min bars of today,
history = past sessions), so the rules are those of the backtest by construction:
  * at each completed bar ending on :00/:30 from 10:00 the strategy returns the target side (or None = hold);
  * daily loss limit: marked-to-market equity <= (1-3 %) * start equity at a bar close -> flatten, stop for the day;
  * flat at close (here 5 min before it, with a market order).
Live-only additions: a server-side protective STP at the trailing level (long max(upper, VWAP), short
min(lower, VWAP)) is placed/replaced at each check so protection survives disconnects. NOTE: it can fill
intrabar, which the backtest (exit only at checks) does not model; fills are logged and compared.

Sizing: contracts = floor(equity_usd * leverage / (price * 2)), leverage = min(INTRADAY_LEVERAGE, strategy lev
= target_vol / 14d daily vol), capped by INTRADAY_MAX_CONTRACTS.
Contract: Future('MNQ', 'CME'), the nearest expiry with >= ROLL_DAYS (5) calendar days left; i.e. we roll to the
next quarterly 5 days before expiry (the position is always flat overnight, so a roll is just a contract switch).

Env: INTRADAY_ENABLED (yes to run; default no), INTRADAY_LEVERAGE (1), INTRADAY_SYMBOL (MNQ),
INTRADAY_MAX_CONTRACTS (1), IB_CLIENT_ID_INTRADAY (2), BOT_DB, BOT_KILL_FILE (flatten+exit), BOT_PAUSE_FILE
(no new entries, keep managing), TRADING_MODE + BOT_ALLOW_LIVE (non-DU accounts refused unless live+yes).
Heartbeat: meta.last_run_intraday JSON {ts, date, status, trades, pnl, contracts, message}.
Costs: meta.intraday_costs = list of {date, bp, n}; bp = mean all-in cost per side (slippage vs expected price
+ commission) in bp; alert if the 20-session average > COST_ALERT_BP (0.6).
Exit codes: 0 ok/nothing/disabled, 1 error, 2 kill, 4 refused.
"""
import json
import logging
import math
import os
import sys
import time
from functools import lru_cache
import exchange_calendars as xcals
import numpy as np
import pandas as pd
from bot.intraday.backtest import NoiseArea, Params
from bot.live import guard
from bot.live.alerts import notify
from bot.live.state import State

log = logging.getLogger("bot.intraday.live")
ET = "America/New_York"
MULT = 2.0                  # MNQ: $2 per index point
TICK = 0.25
ROLL_DAYS = 5
INTERVAL = 5                # minutes
FLAT_BEFORE = pd.Timedelta(minutes=5)
COST_ALERT_BP = 0.6
COST_WINDOW = 20
FILL_TIMEOUT = 60           # seconds; reviewer condition: orders filled within 1 min
HISTORY_DURATION = "30 D"   # >= 15 past sessions after filtering
TICKER = "MNQ"
DAILY_LOSS_LIMIT = Params().daily_loss_limit   # 3 %, same as the backtest


def env(name, default):
    return os.environ.get(name, default).strip()


@lru_cache(maxsize=1)
def _xnys():
    return xcals.get_calendar("XNYS", start="2000-01-01")


def session_times(day) -> tuple[pd.Timestamp, pd.Timestamp] | None:
    d = pd.Timestamp(day).normalize().tz_localize(None)
    if not _xnys().is_session(d):
        return None
    return _xnys().session_open(d).tz_convert(ET), _xnys().session_close(d).tz_convert(ET)


# ----------------------------------------------------------------------------------- pure helpers
def front_month(expiries: list[str], today) -> str | None:
    """Nearest 'YYYYMMDD' expiry with >= ROLL_DAYS calendar days left."""
    t = pd.Timestamp(today).normalize().tz_localize(None)
    ok = sorted(e for e in expiries if (pd.Timestamp(e[:8]) - t).days >= ROLL_DAYS)
    return ok[0] if ok else None


def target_contracts(equity, leverage, price, max_contracts) -> int:
    if equity <= 0 or price <= 0 or leverage <= 0:
        return 0
    return int(min(math.floor(equity * leverage / (price * MULT) + 1e-9), max_contracts))


def to_days(bars: pd.DataFrame) -> list[pd.DataFrame]:
    """Bars (tz-aware index, ohlcv) -> list of per-session frames in backtest format (regular session only)."""
    if bars.empty:
        return []
    idx = bars.index.tz_convert(ET)
    bars = bars.set_axis(idx)
    out = []
    for d in sorted(set(idx.date)):
        st = session_times(d)
        if st is None:
            continue
        o, c = st
        day = bars[(bars.index >= o) & (bars.index < c)].copy()
        if day.empty:
            continue
        day["session"], day["session_open"], day["session_close"] = d, o, c
        out.append(day)
    return out


def vwap(bars: pd.DataFrame) -> float:
    """Same formula as NoiseArea.on_bar."""
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3
    v = bars["volume"].sum()
    return float((tp * bars["volume"]).sum() / v) if v > 0 else float(bars["close"].iloc[-1])


def trail_level(strategy: NoiseArea, bars: pd.DataFrame, side: int) -> float | None:
    """Trailing exit level of the backtest: long max(upper, VWAP), short min(lower, VWAP); tick-rounded away
    from the market (long down, short up)."""
    up, lo = strategy.bands(bars)
    if side == 0 or np.isnan(up):
        return None
    lvl = max(up, vwap(bars)) if side > 0 else min(lo, vwap(bars))
    return (math.floor if side > 0 else math.ceil)(lvl / TICK) * TICK


def cost_bp(side: int, expected: float, fill: float, commission: float, qty: int) -> float:
    """All-in cost per side in bp: adverse slippage vs expected price + commission over notional."""
    slip = side * (fill - expected) / expected * 1e4
    return slip + commission / (qty * fill * MULT) * 1e4


def allowed_accounts(accounts) -> bool:
    live_ok = env("BOT_ALLOW_LIVE", "no").lower() == "yes" and env("TRADING_MODE", "paper").lower() == "live"
    return bool(accounts) and (live_ok or all(a.startswith("DU") for a in accounts))


# ----------------------------------------------------------------------------------- engine
class Trader:
    """Broker interface (IBFutures or a fake): accounts(), equity(), position() -> signed int,
    market(qty_signed) -> (fill, commission) | None, set_stop(position_signed, price), cancel_stops()."""

    def __init__(self, broker, st: State, leverage_cap=1.0, max_contracts=1, strategy=None):
        self.b, self.st = broker, st
        self.cap, self.max_c = leverage_cap, max_contracts
        self.s = strategy or NoiseArea()
        self.halted = self.done = False
        self.trades, self.costs, self.day, self.sod, self.last_close = 0, [], None, None, None
        self.hb = {"status": "ok", "trades": 0, "pnl": 0.0, "contracts": 0, "message": ""}

    # --- order helpers
    def _order(self, qty, expected, reason):
        if qty == 0:
            return True
        side = "BUY" if qty > 0 else "SELL"
        res = self.b.market(qty)
        if res is None:
            self.st.log_order(TICKER, side, abs(qty), "MKT", expected, "timeout")
            self.st.log_event("ERROR", f"intraday {side} {abs(qty)} not filled in {FILL_TIMEOUT}s")
            notify(f"INTRADAY ERROR: {side} {abs(qty)} {TICKER} not filled in {FILL_TIMEOUT}s")
            return False
        fill, comm = res
        bp = cost_bp(1 if qty > 0 else -1, expected, fill, comm, abs(qty))
        self.costs.append(bp)
        self.trades += 1
        self.st.log_order(TICKER, side, abs(qty), "MKT", fill, "filled")
        self.st.log_decision(self.day, TICKER, reason,
                             f"{side} {abs(qty)} expected={expected:.2f} fill={fill:.2f} comm={comm:.2f} cost={bp:.2f}bp")
        notify(f"INTRADAY {reason}: {side} {abs(qty)} {TICKER} @ {fill:.2f} (exp {expected:.2f}, {bp:.2f} bp)")
        return True

    def flatten(self, reason, price=None):
        self.b.cancel_stops()
        pos = self.b.position()
        price = price or self.last_close
        if pos and price:
            self._order(-pos, price, reason)
        elif pos:
            self._order_noexp(-pos, reason)
        return pos

    def _order_noexp(self, qty, reason):
        res = self.b.market(qty)
        side = "BUY" if qty > 0 else "SELL"
        self.st.log_order(TICKER, side, abs(qty), "MKT", res and res[0], "filled" if res else "timeout")
        self.st.log_decision(self.day, TICKER, reason, f"{side} {abs(qty)}")
        notify(f"INTRADAY {reason}: {side} {abs(qty)} {TICKER}" + ("" if res else " NOT FILLED"))
        self.trades += 1

    # --- session
    def start(self, history: list[pd.DataFrame], day_open, day_close) -> str | None:
        """Returns None to trade, or a stop reason (status:message)."""
        self.day = pd.Timestamp(day_open).date()
        accts = self.b.accounts()
        if not allowed_accounts(accts):
            return f"refused:non-paper account(s) {accts}; set TRADING_MODE=live + BOT_ALLOW_LIVE=yes"
        pos = self.b.position()
        if pos:
            self.flatten("flatten_at_start")
            self.st.log_event("ERROR", f"intraday: found {pos} {TICKER} at start, flattened")
            notify(f"INTRADAY ALERT: found {pos} {TICKER} at start (overnight?), flattened")
        self.s.start_day(history, day_open, day_close)
        if not self.s.ready:
            return "nothing:not enough history for sigma/vol"
        self.sod = self.b.equity()
        price = float(history[-1]["close"].iloc[-1])
        if target_contracts(self.sod, self.cap, price, self.max_c) < 1:
            return f"nothing:capital insuficiente (equity {self.sod:,.0f} < 1 contrato a {self.cap}x, precio {price:.2f})"
        return None

    def on_bar(self, bars: pd.DataFrame):
        """Called once per newly completed bar of today (bars = today's completed bars, from the open)."""
        if self.done:
            return
        c = self.last_close = float(bars["close"].iloc[-1])
        if guard.kill_file_present():
            self.flatten("kill", c)
            self.hb.update(status="kill", message="KILL file present")
            self.done = True
            return
        if self.halted:
            return
        eq = self.b.equity()
        if eq <= self.sod * (1 - DAILY_LOSS_LIMIT):
            self.halted = True
            self.flatten("loss_limit", c)
            self.st.log_event("CRITICAL", f"intraday daily loss limit: equity {eq:,.0f} vs start {self.sod:,.0f}")
            notify(f"INTRADAY daily loss limit hit ({eq / self.sod - 1:.2%}): flat, stopped for the day")
            self.hb["message"] = "daily loss limit"
            return
        pos = self.b.position()
        side = int(np.sign(pos))
        act = self.s.on_bar(bars, dict(side=side, entry=None))
        if not act or "side" not in act:
            return
        new = act["side"]
        paused = guard.pause_file_present()
        if paused and new != 0 and new != side:
            self.st.log_decision(self.day, TICKER, "paused", f"signal {new} ignored (PAUSE)")
            new = 0 if side and new != side else side
        if new == side:
            target = pos
        elif new == 0:
            target = 0
        else:
            lev = min(self.cap, act.get("lev", self.cap))
            target = new * target_contracts(eq, lev, c, self.max_c)
        self.st.log_decision(self.day, TICKER, "check",
                             f"close={c:.2f} side {side}->{new} target={target} reason={act.get('reason', 'signal')}")
        if target != pos:
            self.b.cancel_stops()
            if pos and np.sign(target) != side:          # exit first (like the backtest: close, then enter)
                if not self._order(-pos, c, act.get("reason", "exit")):
                    return
                pos = 0
            if target != pos:
                self._order(target - pos, c, "entry")
        self._protect(bars)

    def _protect(self, bars):
        pos = self.b.position()
        if pos:
            lvl = trail_level(self.s, bars, int(np.sign(pos)))
            if lvl is not None:
                self.b.set_stop(pos, lvl)
                self.st.log_order(TICKER, "SELL" if pos > 0 else "BUY", abs(pos), "STP", lvl, "sent")
        self.hb["contracts"] = abs(pos)

    def close_day(self):
        self.flatten("eod_flatten")
        self.done = True
        self.hb["contracts"] = 0
        self.hb["trades"] = self.trades
        self.hb["pnl"] = round(self.b.equity() - self.sod, 2) if self.sod else 0.0
        self.record_costs()

    def record_costs(self):
        hist = json.loads(self.st.get_meta("intraday_costs") or "[]")
        if self.costs:
            hist = [h for h in hist if h["date"] != str(self.day)] + [
                {"date": str(self.day), "bp": round(float(np.mean(self.costs)), 3), "n": len(self.costs)}]
            self.st.set_meta("intraday_costs", json.dumps(hist[-250:]))
            self.st.log_event("INFO", f"intraday cost {self.day}: {np.mean(self.costs):.2f} bp/side over {len(self.costs)} fills")
        last = hist[-COST_WINDOW:]
        n = sum(h["n"] for h in last)
        avg = sum(h["bp"] * h["n"] for h in last) / n if n else 0.0
        if len(last) >= COST_WINDOW and avg > COST_ALERT_BP:
            notify(f"INTRADAY COST ALERT: {COST_WINDOW}-day avg all-in cost {avg:.2f} bp/side > {COST_ALERT_BP}")
        return avg


def run_session(trader: Trader, feed, now_fn, sleep_fn, day_open, day_close) -> None:
    """Loop until flat at close. feed() -> DataFrame of all bars (history + today; last may be incomplete)."""
    flat_at = day_close - FLAT_BEFORE
    seen = None
    while not trader.done:
        now = now_fn()
        if now >= flat_at:
            trader.close_day()
            break
        if guard.kill_file_present() and not trader.done:
            trader.flatten("kill")
            trader.hb.update(status="kill", message="KILL file present")
            trader.done = True
            break
        bars = feed()
        bars = bars[bars.index + pd.Timedelta(minutes=INTERVAL) <= now]          # completed bars only
        today = bars[(bars.index >= day_open) & (bars.index < day_close)]
        if len(today) and today.index[-1] != seen:
            if today.index[0] != day_open:
                trader.hb["message"] = "missing opening bar: no trading today"
                trader.done = True
                trader.close_day()
                break
            seen = today.index[-1]
            trader.on_bar(today)
        sleep_fn(5)


# ----------------------------------------------------------------------------------- IB adapter
class IBFutures:
    def __init__(self, symbol="MNQ"):
        from bot.live.broker import IBBroker
        self.base = IBBroker(client_id=int(env("IB_CLIENT_ID_INTRADAY", "2")))
        self.ib = self.base.ib
        self.symbol = symbol
        self.contract = self._front()
        self.stop_trade = None
        self.bars = None

    def _front(self):
        from ib_async import Future
        cds = self.ib.reqContractDetails(Future(self.symbol, exchange="CME", currency="USD"))
        today = pd.Timestamp.now(tz=ET).date()
        exp = front_month([cd.contract.lastTradeDateOrContractMonth for cd in cds], today)
        if exp is None:
            raise RuntimeError(f"no {self.symbol} contract with >= {ROLL_DAYS} days to expiry")
        c = next(cd.contract for cd in cds if cd.contract.lastTradeDateOrContractMonth == exp)
        log.info("front month %s %s conId=%s", c.localSymbol, exp, c.conId)
        return c

    def history_and_stream(self) -> pd.DataFrame:
        self.bars = self.ib.reqHistoricalData(self.contract, "", HISTORY_DURATION, "5 mins", "TRADES",
                                              useRTH=True, formatDate=2, keepUpToDate=True)
        return self.frame()

    def frame(self) -> pd.DataFrame:
        rows = [(b.date, b.open, b.high, b.low, b.close, b.volume) for b in (self.bars or [])]
        df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])
        if df.empty:
            return df.set_index(pd.DatetimeIndex([], tz=ET))
        return df.set_index(pd.DatetimeIndex(pd.to_datetime(df.pop("date"), utc=True)).tz_convert(ET))

    def accounts(self):
        return self.base.accounts()

    def equity(self):
        return self.base.equity() * self.base.usd_rate()

    def position(self) -> int:
        return int(sum(p.position for p in self.ib.positions()
                       if p.contract.symbol == self.symbol and p.contract.secType == "FUT"))

    def market(self, qty):
        from ib_async import MarketOrder
        t = self.ib.placeOrder(self.contract, MarketOrder("BUY" if qty > 0 else "SELL", abs(qty)))
        t0 = time.time()
        while not t.isDone() and time.time() - t0 < FILL_TIMEOUT:
            self.ib.sleep(0.5)
        if t.orderStatus.status != "Filled":
            return None
        self.ib.sleep(1)   # commission reports arrive just after the execution
        comm = sum(f.commissionReport.commission for f in t.fills if f.commissionReport)
        return t.orderStatus.avgFillPrice, comm

    def set_stop(self, pos, price):
        from ib_async import StopOrder
        action, qty = ("SELL" if pos > 0 else "BUY"), abs(pos)
        if self.stop_trade and not self.stop_trade.isDone() and self.stop_trade.order.action == action:
            o = self.stop_trade.order          # modify in place
            o.auxPrice, o.totalQuantity = price, qty
            self.stop_trade = self.ib.placeOrder(self.contract, o)
        else:
            self.cancel_stops()
            self.stop_trade = self.ib.placeOrder(self.contract, StopOrder(action, qty, price, tif="DAY"))

    def cancel_stops(self):
        for t in self.ib.openTrades():
            if t.contract.symbol == self.symbol and t.order.orderType == "STP":
                self.ib.cancelOrder(t.order)
        self.stop_trade = None
        self.ib.sleep(0.5)

    def disconnect(self):
        try:
            if self.bars is not None:
                self.ib.cancelHistoricalData(self.bars)
        finally:
            self.base.disconnect()


# ----------------------------------------------------------------------------------- main
def main(argv=None, broker=None, now_fn=None, sleep_fn=None) -> int:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    st = State(env("BOT_DB", "bot.db"))
    now_fn = now_fn or (lambda: pd.Timestamp.now(tz=ET))
    hb = {"status": "error", "trades": 0, "pnl": 0.0, "contracts": 0, "message": ""}
    rc, trader = 1, None
    try:
        if env("INTRADAY_ENABLED", "no").lower() != "yes":
            hb.update(status="disabled", message="INTRADAY_ENABLED != yes")
            return (rc := 0)
        if env("INTRADAY_SYMBOL", "MNQ") != "MNQ":
            hb.update(message=f"only MNQ supported, got {env('INTRADAY_SYMBOL', '')}")
            return (rc := 4)
        now = now_fn()
        times = session_times(now.date())
        if times is None:
            hb.update(status="nothing", message="not a NYSE session")
            return (rc := 0)
        day_open, day_close = times
        if now >= day_close - FLAT_BEFORE:
            hb.update(status="nothing", message="started after flatten time")
            return (rc := 0)
        broker = broker or IBFutures()
        trader = Trader(broker, st, leverage_cap=float(env("INTRADAY_LEVERAGE", "1")),
                        max_contracts=int(env("INTRADAY_MAX_CONTRACTS", "1")))
        hb = trader.hb
        if guard.kill_file_present():
            trader.day = day_open.date()
            trader.flatten("kill")
            hb.update(status="kill", message="KILL file present")
            return (rc := 2)
        all_bars = broker.history_and_stream()
        history = [d for d in to_days(all_bars) if d["session"].iloc[0] < day_open.date()]
        why = trader.start(history, day_open, day_close)
        if why:
            status, msg = why.split(":", 1)
            hb.update(status="error" if status == "refused" else status, message=msg)
            st.log_event("INFO" if status == "nothing" else "ERROR", f"intraday: {msg}")
            if status == "refused":
                notify(f"INTRADAY STOP: {msg}")
                return (rc := 4)
            return (rc := 0)
        notify(f"INTRADAY start {day_open.date()}: equity {trader.sod:,.0f}, cap {trader.cap}x, max {trader.max_c}")
        run_session(trader, broker.frame, now_fn, sleep_fn or (lambda s: broker.ib.sleep(s)), day_open, day_close)
        if not trader.hb.get("pnl") and trader.sod:
            trader.hb["pnl"] = round(broker.equity() - trader.sod, 2)
        trader.hb["trades"] = trader.trades
        if hb["status"] == "kill":
            return (rc := 2)
        notify(f"INTRADAY end {day_open.date()}: trades {trader.trades}, pnl {trader.hb['pnl']:+,.0f}")
        if (sleep_fn is None) and now_fn() < day_close - FLAT_BEFORE + pd.Timedelta(minutes=1):
            broker.ib.sleep(max(0.0, (day_close - FLAT_BEFORE + pd.Timedelta(minutes=1) - now_fn()).total_seconds()))
        return (rc := 0)
    except ConnectionError as e:
        hb.update(status="error", message=f"connect failed: {e}")
        notify(f"INTRADAY STOP: {e}")
        return 1
    except Exception as e:
        hb.update(status="error", message=repr(e))
        notify(f"INTRADAY ERROR: {e!r}")
        if trader is not None:
            try:
                trader.flatten("error_flatten")
            except Exception:
                pass
        log.exception("intraday failed")
        return 1
    finally:
        now = pd.Timestamp.now(tz="UTC")
        out = {"ts": now.isoformat(timespec="seconds"), "date": str(now_fn().date()),
               **{k: hb.get(k) for k in ("status", "trades", "pnl", "contracts", "message")}}
        st.set_meta("last_run_intraday", json.dumps(out))
        log.info("last_run_intraday %s (rc=%s)", json.dumps(out), rc)
        if broker is not None and hasattr(broker, "disconnect"):
            broker.disconnect()


if __name__ == "__main__":
    sys.exit(main())
