"""Paper-trading runner for the noise-area strategy on a QQQ CFD or MNQ (IBKR).

    python -m bot.intraday.live                 # the session runner (cron 09:25 ET)
    python -m bot.intraday.live --flatten-only  # safety net (cron 15:57 and 12:57 ET): cancel orders, flatten

Viability (results/report_small_account.md, walk-forward OOS 2019-26, $1 minimum CFD commission): at $5k the QQQ
CFD is NOT viable: Sharpe 0.11 at 1x and 0.61 at 2x, cost drag ~9 %/yr. Minimum ~$10k at 2x (Sharpe 0.95). At $5k
run it on PAPER only, to gather execution evidence (fills, slippage, real commissions, rejections).

Signals = `bot.intraday.backtest.NoiseArea` itself, called on completed 5-min bars of today with past sessions as
history, and strategy exits are **check-only** exactly like the backtest (trailing band/VWAP exit, reversal,
daily loss limit and flat-at-close are all decided on bar closes; orders go at the next bar's open).

Live-only safety (never changes decisions on a normal day, see test_parity_*):
  * Disaster stop: after each entry a server-side STP (TIF GTC) is placed at the price at which the position
    would lose the remaining daily-loss budget (3 % of start equity + today's MNQ P&L so far), tick-rounded and
    clamped to the correct side of the market. ~2 s after placing it, it must be working: if IB rejected it
    (Cancelled/ApiCancelled/Inactive) or no stop is working -> CRITICAL alert, flatten now, stop for the day.
    It is ALWAYS cancelled (with confirmation) before any exit and
    re-placed for any residual position if an exit fails, so a dead bot never leaves an unprotected position.
  * Orders: market orders are waited FILL_TIMEOUT s; if not filled they are cancelled and the cancel is waited for
    (PendingCancel is not "done"). No new order is ever sent while a non-stop MNQ order is working, and
    |position + order| <= INTRADAY_MAX_CONTRACTS. Exits are retried EXIT_ATTEMPTS times, re-reading the position.
    An order that ends Cancelled/Inactive with 0 filled before we cancel it = IB rejection (e.g. CFD short not
    allowed): reason logged, one alert, and openings in that direction are blocked for the rest of the day.
  * Flatten-only job: connects with the RUNNER's client id (IB lets only the placing client cancel an order),
    retrying every 15 s while the runner is still connected, until close-1 min; then client id
    IB_CLIENT_ID_INTRADAY_FLAT + reqGlobalCancel (also cancels the daily bot's stops) + flatten, CRITICAL alert.
    Never a closing order while a stop of the instrument is still working (it would open a reverse position).
  * Disconnects (errors 1100/1102, disconnectedEvent, ConnectionError): reconnect with backoff, then flatten and
    stop for the day (status error). SIGTERM/SIGINT and any exception: flatten if the session is not finished.
  * Start: cancel every working MNQ order (reqAllOpenOrders, any client), flatten MNQ in any contract.
  * Daily loss limit uses MNQ P&L only (own fills ledger, and IB reqPnLSingle when lower); sizing uses equity.

Instrument (INTRADAY_INSTRUMENT, default QQQ_CFD; "MNQ" below means "the traded instrument"):
  * QQQ_CFD (default; the only one tradable at ~$5k, but NOT viable there, see above): signals from Stock('QQQ','SMART','USD') 5-min TRADES bars
    (CFD history is unreliable), orders to the qualified CFD('QQQ','SMART','USD'); positions/orders/fills
    filtered by the CFD conId. Shares = floor(equity_usd * leverage / price), leverage default 2, hard cap 5
    (INTRADAY_LEVERAGE > 5 is refused, rc 4); skip the day if < 1 share; |position| <= INTRADAY_MAX_SHARES (1000).
    Expected commission max($1, $0.005 x shares) is logged next to IB's real one. Never held overnight.
  * MNQ (accounts >= ~$60k): contracts = floor(equity_usd * leverage / (price * 2)), capped by
    INTRADAY_MAX_CONTRACTS; nearest expiry with >= ROLL_DAYS (8) calendar days left.
  leverage = min(INTRADAY_LEVERAGE, strategy lev). Cost alert: 20-day avg all-in cost (slippage vs decision
  price + real commission, converted to USD if IB reports it in another currency; unknown if no FX rate)
  > INTRADAY_MAX_COST_BP (default 2.5 for QQQ_CFD, 0.6 for MNQ).

Env: INTRADAY_ENABLED (yes to run), INTRADAY_INSTRUMENT (QQQ_CFD), INTRADAY_LEVERAGE (2 QQQ_CFD / 1 MNQ), INTRADAY_MAX_SHARES,
INTRADAY_MAX_CONTRACTS (1), INTRADAY_MAX_COST_BP, IB_CLIENT_ID_INTRADAY (2), IB_CLIENT_ID_INTRADAY_FLAT (3),
BOT_DB, BOT_KILL_FILE, BOT_PAUSE_FILE.
Live (non-DU) accounts need TRADING_MODE=live + INTRADAY_ALLOW_LIVE=yes + a live port (4001/4003/7496);
independent of the daily bot's BOT_ALLOW_LIVE.
Heartbeat: meta.last_run_intraday {ts, date, status, trades, pnl, contracts, message}; contracts = real position.
Flatten-only job: meta.last_run_intraday_flat. Costs: meta.intraday_costs (fills with unknown commission excluded).
Exit codes: 0 ok/nothing/disabled, 1 error, 2 kill, 4 refused.
"""
import argparse
import json
import logging
import math
import os
import signal
import sys
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable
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
ROLL_DAYS = 8
INTERVAL = 5                # minutes
FLAT_BEFORE = pd.Timedelta(minutes=5)
COST_ALERT_BP = 0.6
COST_WINDOW = 20
FILL_TIMEOUT = 60           # s, market order must fill within 1 min
CANCEL_TIMEOUT = 15         # s, wait for Cancelled after a cancel request
COMM_TIMEOUT = 5            # s, wait for the real commission report
POLL = 0.5
EXIT_ATTEMPTS = 3
STALE_BARS = 3              # no new completed bar for 3 intervals during the session -> data error
RECONNECT_BACKOFF = (2, 4, 8, 16, 32, 60)
HISTORY_DURATION = "30 D"
TICKER = "MNQ"
DAILY_LOSS_LIMIT = Params().daily_loss_limit   # 3 %, same as the backtest
LIVE_PORTS = {4001, 4003, 7496}
DONE = {"Filled", "Cancelled", "ApiCancelled", "Inactive"}
REJECTED = {"Cancelled", "ApiCancelled", "Inactive"}     # done with 0 filled before any cancel request = rejection
STOP_CONFIRM = 2.0          # s, wait after placing the disaster stop before checking it was accepted
FLAT_RETRY = 15             # s, flatten-only: retry the runner's client id while the runner is still connected
FLAT_DEADLINE = pd.Timedelta(minutes=1)   # ... until close - 1 min (15:59 / 12:59), then the global-cancel fallback
CFD_COMM_PER_SHARE, CFD_COMM_MIN = 0.005, 1.0   # IBKR UK US share/ETF CFDs, all fees included


def cfd_commission(shares) -> float:
    """Expected IBKR UK commission per CFD order: max($1, $0.005 x shares)."""
    return max(CFD_COMM_MIN, CFD_COMM_PER_SHARE * abs(shares)) if shares else 0.0


@dataclass(frozen=True)
class Instrument:
    """What is traded. Signals always come from `data_symbol` bars; orders go to the traded contract."""
    name: str                   # INTRADAY_INSTRUMENT value
    ticker: str                 # label in logs/state
    mult: float                 # $ per price point per unit
    tick: float                 # price increment for stop orders
    unit: str                   # "contrato" / "acciones" (messages)
    max_leverage: float | None  # hard cap (refuse above), None = no cap here
    cost_alert_bp: float        # default INTRADAY_MAX_COST_BP
    max_units_env: str          # env var with the |position| cap
    max_units_default: int
    expected_commission: Callable[[int], float | None] = lambda q: None
    default_leverage: float = 1.0   # INTRADAY_LEVERAGE when unset/empty


MNQ_FUT = Instrument("MNQ", "MNQ", MULT, TICK, "contrato", None, COST_ALERT_BP, "INTRADAY_MAX_CONTRACTS", 1)
# QQQ_CFD defaults: leverage 2 (at 1x the $1 minimum commission kills the edge: OOS Sharpe 0.11 at $5k, see
# results/report_small_account.md); cost alert 2.5 bp/side = $1 minimum on $5-10k notional (1-2 bp) + ~0.5 bp
# slippage, so it only fires when execution is worse than modelled (0.6 or 1.5 would fire every day at $5k).
QQQ_CFD = Instrument("QQQ_CFD", "QQQ_CFD", 1.0, 0.01, "acciones", 5.0, 2.5, "INTRADAY_MAX_SHARES", 1000,
                     cfd_commission, 2.0)
INSTRUMENTS = {i.name: i for i in (MNQ_FUT, QQQ_CFD)}
DEFAULT_INSTRUMENT = "QQQ_CFD"


def instrument_from_env() -> Instrument:
    name = env("INTRADAY_INSTRUMENT", DEFAULT_INSTRUMENT).upper()
    if name not in INSTRUMENTS:
        raise ValueError(f"INTRADAY_INSTRUMENT must be one of {sorted(INSTRUMENTS)}, got {name!r}")
    return INSTRUMENTS[name]


def check_leverage(inst: Instrument, leverage: float) -> str | None:
    """Error message if the requested leverage is not allowed for the instrument."""
    if not np.isfinite(leverage) or leverage <= 0:
        return f"INTRADAY_LEVERAGE must be > 0, got {leverage}"
    if inst.max_leverage is not None and leverage > inst.max_leverage:
        return f"INTRADAY_LEVERAGE={leverage} > hard cap {inst.max_leverage} for {inst.name} (FCA retail CFD cap); refused"
    return None


class Terminated(BaseException):
    """Raised from the SIGTERM/SIGINT handler."""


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


def target_contracts(equity, leverage, price, max_contracts, mult=MULT) -> int:
    """Whole units (contracts or CFD shares) = floor(equity * leverage / (price * mult)), capped."""
    if equity <= 0 or price <= 0 or leverage <= 0:
        return 0
    return int(min(math.floor(equity * leverage / (price * mult) + 1e-9), max_contracts))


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


def disaster_stop(side: int, fill: float, qty: int, budget: float, market: float, mult=MULT, tick=TICK) -> float:
    """Stop price at which the position loses `budget` dollars, rounded away from the market and clamped to at
    least one tick on the protective side of `market`."""
    raw = fill - side * max(budget, 0.0) / (qty * mult)
    if side > 0:
        return round(math.floor(min(raw, market - tick) / tick + 1e-9) * tick, 10)
    return round(math.ceil(max(raw, market + tick) / tick - 1e-9) * tick, 10)


def cost_bp(side: int, expected: float, fill: float, commission: float, qty: int, mult=MULT) -> float:
    """All-in cost per side in bp: adverse slippage vs expected price + commission over notional."""
    slip = side * (fill - expected) / expected * 1e4
    return slip + commission / (qty * fill * mult) * 1e4


def allowed_accounts(accounts, port=None) -> bool:
    """DU (paper) accounts always; anything else needs TRADING_MODE=live + INTRADAY_ALLOW_LIVE=yes + live port."""
    if not accounts:
        return False
    if all(a.startswith("DU") for a in accounts):
        return True
    return (env("TRADING_MODE", "paper").lower() == "live" and env("INTRADAY_ALLOW_LIVE", "no").lower() == "yes"
            and port in LIVE_PORTS)


# ----------------------------------------------------------------------------------- engine
class Trader:
    """Order protocol on top of a broker (IBFutures or a fake) exposing:
    accounts(), port(), equity(), positions() -> {key: signed qty} (all MNQ futures), key (traded contract),
    open_orders() -> [(handle, is_stop)] working MNQ orders of any client, market(qty, key=None) -> handle,
    stop(pos, price) -> handle (GTC), cancel(h), status(h), filled(h) signed, avg_price(h),
    commission(h) -> float | None (None until real reports for all fills), pnl() -> float | None,
    sleep(s), connected(), reconnect() -> bool."""

    def __init__(self, broker, st: State, leverage_cap=1.0, max_contracts=1, strategy=None, inst=MNQ_FUT,
                 max_cost_bp=None):
        self.b, self.st, self.i = broker, st, inst
        self.max_cost_bp = inst.cost_alert_bp if max_cost_bp is None else max_cost_bp
        self.cap, self.max_c = leverage_cap, max_contracts
        self.s = strategy or NoiseArea()
        self.halted = self.done = False
        self.trades, self.costs, self.unknown_costs = 0, [], 0
        self.day, self.sod, self.last_close = None, None, None
        self.cash = 0.0                 # MNQ ledger: -sum(qty * px * self.i.mult) - commissions (today's fills)
        self.stop_h = None
        self.blocked = set()            # order directions (+1/-1) rejected by IB today: no new openings that way
        self._flattening = False
        self.hb = {"status": "ok", "trades": 0, "pnl": 0.0, "contracts": 0, "message": ""}

    # --- small helpers
    def position(self) -> int:
        return int(self.b.positions().get(self.b.key, 0))

    def error(self, msg, level="ERROR"):
        log.error(msg)
        self.st.log_event(level, f"intraday: {msg}")
        notify(f"INTRADAY {level}: {msg}")
        self.hb["status"] = "error"
        self.hb["message"] = (self.hb.get("message") + "; " if self.hb.get("message") else "") + msg

    def _wait(self, h, timeout) -> bool:
        waited = 0.0
        while self.b.status(h) not in DONE:
            if waited >= timeout:
                return False
            self.b.sleep(POLL)
            waited += POLL
        return True

    def _cancel(self, h) -> bool:
        """Cancel and wait for a terminal status (Cancelled/Filled/...). False if still working."""
        if self.b.status(h) in DONE:
            return True
        self.b.cancel(h)
        return self._wait(h, CANCEL_TIMEOUT)

    def day_pnl(self, price=None) -> float:
        """MNQ-only P&L today: own-fills ledger marked to `price`; IB's reqPnLSingle if it is worse."""
        price = price or self.last_close
        own = self.cash + (self.position() * self.i.mult * price if price else 0.0)
        ib = self.b.pnl()
        return min(own, ib) if ib is not None and np.isfinite(ib) else own

    def _book(self, h, expected, reason, key=None):
        """Record the fills of a (done) order: ledger, cost (if commission known), logs."""
        q = self.b.filled(h)
        if not q:
            return 0
        px = self.b.avg_price(h)
        comm, waited = self.b.commission(h), 0.0
        while comm is None and waited < COMM_TIMEOUT:
            self.b.sleep(POLL)
            waited += POLL
            comm = self.b.commission(h)
        self.cash -= q * px * self.i.mult + (comm or 0.0)
        side = "BUY" if q > 0 else "SELL"
        self.trades += 1
        if comm is None:
            self.unknown_costs += 1
            cost = "unknown (no commission report)"
        elif expected:
            sgn = 1 if q > 0 else -1
            bp = cost_bp(sgn, expected, px, comm, abs(q), self.i.mult)
            slip = cost_bp(sgn, expected, px, 0.0, abs(q), self.i.mult)
            self.costs.append(bp)
            cost = f"{bp:.2f}bp (slip {slip:.2f}bp)"
        else:
            cost = "n/a"
        exp_comm = self.i.expected_commission(abs(q))
        self.st.log_order(self.i.ticker, side, abs(q), "MKT", px, "filled")
        self.st.log_decision(self.day, self.i.ticker, reason, f"{side} {abs(q)} expected={expected} fill={px:.2f} "
                             f"comm={comm} exp_comm={exp_comm} cost={cost}" + (f" contract={key}" if key else ""))
        notify(f"INTRADAY {reason}: {side} {abs(q)} {self.i.ticker} @ {px:.2f} (exp {expected}, cost {cost})")
        return q

    def clear_working(self, stops=False) -> bool:
        """Cancel working MNQ orders (non-stop only, or all) and wait for confirmation."""
        ok = True
        for h, is_stop in self.b.open_orders():
            if is_stop and not stops:
                continue
            if not self._cancel(h):
                ok = False
            elif self.b.status(h) == "Filled":
                self._book(h, None, "stop_filled" if is_stop else "late_fill")
        if stops:
            self.stop_h = None
        return ok

    def cancel_stop(self) -> bool:
        """Cancel the disaster stop(s) with confirmation; book it if it filled meanwhile."""
        ok = True
        hs = [h for h, s in self.b.open_orders() if s]
        if self.stop_h is not None and all(h is not self.stop_h for h in hs):
            hs.append(self.stop_h)
        for h in hs:
            if not self._cancel(h):
                ok = False
            elif self.b.status(h) == "Filled":
                self._book(h, None, "stop_filled")
                self.halted = True
        if ok:
            self.stop_h = None
        return ok

    def place_stop(self, pos, ref_price=None):
        """Disaster stop for `pos` contracts at the remaining daily-loss budget (GTC). Checked ~2 s later: if IB
        rejected it (Cancelled/Inactive) or no stop is working -> alert, flatten now, stop for the day. -> ok."""
        if not pos:
            return True
        side, price = int(np.sign(pos)), ref_price or self.last_close
        mark = self.last_close or price
        # budget left = 3 % of start equity + today's P&L, measured as if marked at the entry price
        budget = (self.sod or 0.0) * DAILY_LOSS_LIMIT + self.cash + pos * self.i.mult * price
        lvl = disaster_stop(side, price, abs(pos), budget, mark, self.i.mult, self.i.tick)
        self.stop_h = h = self.b.stop(pos, lvl)
        self.st.log_order(self.i.ticker, "SELL" if pos > 0 else "BUY", abs(pos), "STP", lvl, "sent")
        log.info("disaster stop %s %s @ %.2f (budget %.0f)", "SELL" if pos > 0 else "BUY", abs(pos), lvl, budget)
        self.b.sleep(STOP_CONFIRM)                     # IB rejects asynchronously (Cancelled/Inactive)
        status = self.b.status(h)
        if status == "Filled":
            return True                                # gapped through: on_bar books it and halts
        if status not in REJECTED and any(s for _, s in self.b.open_orders()):
            return True
        why = self.b.reject_reason(h) if hasattr(self.b, "reject_reason") else ""
        self.stop_h = None
        self.st.log_order(self.i.ticker, "SELL" if pos > 0 else "BUY", abs(pos), "STP", lvl, f"rejected:{status} {why}")
        self.halted = True
        self.error(f"disaster stop {abs(pos)} @ {lvl:.2f} NOT working (status {status}: {why or 'no reason'}); "
                   f"position {pos} {self.i.ticker} unprotected: flattening now", "CRITICAL")
        if not self._flattening:
            self.flatten("stop_rejected", price)
        return False

    def market(self, qty, expected, reason, key=None) -> int:
        """One market order: no other non-stop order working, size cap, wait, cancel on timeout. -> filled qty."""
        if qty == 0:
            return 0
        if not self.clear_working():
            self.error(f"{reason}: a non-stop {self.i.ticker} order is still working; not sending a new one")
            return 0
        pos = int(self.b.positions().get(key if key is not None else self.b.key, 0))
        sgn = 1 if qty > 0 else -1
        if sgn in self.blocked and abs(pos + qty) > abs(pos):
            self.st.log_decision(self.day, self.i.ticker, "blocked",
                                 f"{reason}: {'BUY' if qty > 0 else 'SELL'} {abs(qty)} skipped (rejected earlier today)")
            return 0
        if abs(pos + qty) > self.max_c and abs(pos + qty) > abs(pos):
            self.error(f"{reason}: {pos}+{qty} would exceed INTRADAY_MAX_CONTRACTS={self.max_c}; refused")
            return 0
        side = "BUY" if qty > 0 else "SELL"
        h = self.b.market(qty, key)
        done = self._wait(h, FILL_TIMEOUT)
        if done and self.b.status(h) in REJECTED and not self.b.filled(h):
            why = self.b.reject_reason(h) if hasattr(self.b, "reject_reason") else ""
            self.st.log_order(self.i.ticker, side, abs(qty), "MKT", expected, f"rejected:{self.b.status(h)} {why}")
            log.error("%s: %s %s rejected (%s): %s", reason, side, abs(qty), self.b.status(h), why)
            if sgn not in self.blocked:
                self.blocked.add(sgn)
                self.error(f"{reason}: {side} {abs(qty)} {self.i.ticker} REJECTED by IB ({self.b.status(h)}: "
                           f"{why or 'no reason'}); {side} openings blocked for the rest of the day")
            return 0
        if not done or self.b.status(h) != "Filled":
            self.st.log_order(self.i.ticker, side, abs(qty), "MKT", expected, f"timeout:{self.b.status(h)}")
            if not self._cancel(h):
                self.error(f"{reason}: {side} {abs(qty)} not filled in {FILL_TIMEOUT}s and cancel NOT confirmed "
                           f"(status {self.b.status(h)})")
            else:
                self.error(f"{reason}: {side} {abs(qty)} not filled in {FILL_TIMEOUT}s; cancelled "
                           f"(filled {self.b.filled(h)})")
        return self._book(h, expected, reason, key)

    def flatten(self, reason, price=None) -> bool:
        """Flat in the traded contract, retried; the disaster stop stays/returns until flat is confirmed."""
        self._flattening = True
        try:
            return self._flatten(reason, price)
        finally:
            self._flattening = False

    def _flatten(self, reason, price=None) -> bool:
        price = price or self.last_close
        pos = self.position()
        for k in range(EXIT_ATTEMPTS):
            pos = self.position()
            if not self.clear_working() or not self.cancel_stop():
                self.error(f"{reason}: attempt {k + 1}: cancel not confirmed; no exit sent")
                continue
            pos = self.position()                      # re-read: the stop may have filled meanwhile
            if pos == 0:
                break
            self.market(-pos, price, reason)
            pos = self.position()
            if pos == 0:
                break
            self.place_stop(pos, price)                # keep protection before retrying
        else:
            pos = self.position()
        self.hb["contracts"] = abs(pos)
        if pos != 0:
            if self.stop_h is None and not any(s for _, s in self.b.open_orders()):
                self.place_stop(pos, price)
            self.error(f"{reason}: NOT FLAT after {EXIT_ATTEMPTS} attempts, position {pos} {self.i.ticker} "
                       f"(disaster stop left in place)", "CRITICAL")
            return False
        return True

    def flatten_all(self, reason) -> bool:
        """Cancel every MNQ order and flatten MNQ in every contract (start-up and the flatten-only job)."""
        ok = self.clear_working(stops=True)
        if not ok:
            self.error(f"{reason}: some {self.i.ticker} orders could not be cancelled")
        for key, qty in list(self.b.positions().items()):
            if not qty:
                continue
            self.st.log_event("ERROR", f"intraday {reason}: found {qty} {self.i.ticker} (contract {key})")
            notify(f"INTRADAY ALERT {reason}: found {qty} {self.i.ticker} (contract {key}), flattening")
            for _ in range(EXIT_ATTEMPTS):
                q = int(self.b.positions().get(key, 0))
                if not q or not self.clear_working(stops=True):
                    break
                self.market(-q, None, reason, key)
        left = {k: q for k, q in self.b.positions().items() if q}
        self.hb["contracts"] = int(sum(abs(q) for q in left.values()))
        if left:
            self.error(f"{reason}: NOT FLAT, positions {left}", "CRITICAL")
            return False
        return ok

    # --- session
    def start(self, history: list[pd.DataFrame], day_open, day_close) -> str | None:
        """Returns None to trade, or a stop reason (status:message)."""
        self.day = pd.Timestamp(day_open).date()
        accts = self.b.accounts()
        if not allowed_accounts(accts, self.b.port()):
            return (f"refused:non-paper account(s) {accts}; needs TRADING_MODE=live + INTRADAY_ALLOW_LIVE=yes "
                    f"+ live port {sorted(LIVE_PORTS)} (port {self.b.port()})")
        if not self.flatten_all("start"):
            return "error:could not reach a clean start (orders/positions left)"
        if not history:
            return "error:no market data (empty history)"
        self.s.start_day(history, day_open, day_close)
        if not self.s.ready:
            return f"error:not enough history for sigma/vol ({len(history)} sessions): missing market data?"
        self.sod = self.b.equity()
        price = self.last_close = float(history[-1]["close"].iloc[-1])
        if target_contracts(self.sod, self.cap, price, self.max_c, self.i.mult) < 1:
            return (f"nothing:capital insuficiente (equity {self.sod:,.0f} < 1 {self.i.unit} {self.i.ticker} a "
                    f"{self.cap}x, precio {price:.2f})")
        return None

    def on_bar(self, bars: pd.DataFrame):
        """Called once per newly completed bar of today (bars = today's completed bars, from the open)."""
        if self.done:
            return
        c = self.last_close = float(bars["close"].iloc[-1])
        if self.stop_h is not None and self.b.status(self.stop_h) == "Filled":
            self._book(self.stop_h, None, "stop_filled")
            self.stop_h = None
            self.halted = True
            self.error(f"disaster stop filled (pos now {self.position()}); stopped for the day")
        if guard.kill_file_present():
            self.flatten("kill", c)
            self.hb.update(status="kill", message="KILL file present")
            self.done = True
            return
        if self.halted:
            return
        pnl = self.day_pnl(c)
        if pnl <= -self.sod * DAILY_LOSS_LIMIT:
            self.halted = True
            self.flatten("loss_limit", c)
            self.st.log_event("CRITICAL", f"intraday daily loss limit: {self.i.ticker} P&L {pnl:,.0f} vs start {self.sod:,.0f}")
            notify(f"INTRADAY daily loss limit hit ({pnl / self.sod:.2%} {self.i.ticker}): flat, stopped for the day")
            self.hb["message"] = "daily loss limit"
            return
        pos = self.position()
        side = int(np.sign(pos))
        act = self.s.on_bar(bars, dict(side=side, entry=None))
        if not act or "side" not in act:
            self.hb["contracts"] = abs(pos)
            return
        new = act["side"]
        if guard.pause_file_present() and new != 0 and new != side:
            self.st.log_decision(self.day, self.i.ticker, "paused", f"signal {new} ignored (PAUSE)")
            new = 0 if side else side
        if new == side:
            target = pos
        elif new == 0:
            target = 0
        else:
            lev = min(self.cap, act.get("lev", self.cap))
            target = new * target_contracts(self.b.equity(), lev, c, self.max_c, self.i.mult)
        self.st.log_decision(self.day, self.i.ticker, "check",
                             f"close={c:.2f} side {side}->{new} target={target} reason={act.get('reason', 'signal')}")
        if target != pos:
            if pos and np.sign(target) != side:          # exit first (like the backtest: close, then enter)
                if not self.flatten(act.get("reason", "exit"), c):
                    return
                pos = self.position()
            if target and pos == 0:
                self.market(target, c, "entry")
                pos = self.position()
                if pos:
                    self.place_stop(pos, c)
        self.hb["contracts"] = abs(self.position())

    def close_day(self):
        ok = self.flatten("eod_flatten")
        self.done = True
        self.hb["trades"] = self.trades
        self.hb["pnl"] = round(self.day_pnl(), 2) if self.sod else 0.0
        self.record_costs()
        return ok

    def recover(self, sleep_fn) -> bool:
        """Connection lost: reconnect with backoff, then flatten and stop for the day."""
        self.error("IB connection lost; reconnecting")
        for d in RECONNECT_BACKOFF:
            try:
                if self.b.reconnect():
                    break
            except Exception as e:
                log.warning("reconnect failed: %r", e)
            sleep_fn(d)
        else:
            self.done = True
            self.error("could not reconnect: GTC disaster stop stays at IB; flatten-only job runs before close",
                       "CRITICAL")
            return False
        self.flatten("reconnect_flatten")
        self.done = True
        self.hb["trades"] = self.trades
        self.record_costs()
        return True

    def record_costs(self):
        hist = json.loads(self.st.get_meta("intraday_costs") or "[]")
        if self.costs:
            hist = [h for h in hist if h["date"] != str(self.day)] + [
                {"date": str(self.day), "bp": round(float(np.mean(self.costs)), 3), "n": len(self.costs)}]
            self.st.set_meta("intraday_costs", json.dumps(hist[-250:]))
            self.st.log_event("INFO", f"intraday cost {self.day}: {np.mean(self.costs):.2f} bp/side over {len(self.costs)} fills")
        if self.unknown_costs:
            self.st.log_event("WARNING", f"intraday cost {self.day}: {self.unknown_costs} fill(s) without commission "
                                         "report: cost unknown, excluded from the average")
        last = hist[-COST_WINDOW:]
        n = sum(h["n"] for h in last)
        avg = sum(h["bp"] * h["n"] for h in last) / n if n else 0.0
        if len(last) >= COST_WINDOW and avg > self.max_cost_bp:
            notify(f"INTRADAY COST ALERT: {COST_WINDOW}-day avg all-in cost (slippage + commission) {avg:.2f} "
                   f"bp/side > INTRADAY_MAX_COST_BP={self.max_cost_bp}")
        return avg


def run_session(trader: Trader, feed, now_fn, sleep_fn, day_open, day_close) -> None:
    """Loop until flat at close. feed() -> DataFrame of all bars (history + today; last may be incomplete)."""
    flat_at = day_close - FLAT_BEFORE
    seen = None
    while not trader.done:
        try:
            now = now_fn()
            if not trader.b.connected():
                raise ConnectionError("IB disconnected")
            if now >= flat_at:
                trader.close_day()
                break
            if guard.kill_file_present():
                trader.flatten("kill")
                trader.hb.update(status="kill", message="KILL file present")
                trader.done = True
                break
            bars = feed()
            bars = bars[bars.index + pd.Timedelta(minutes=INTERVAL) <= now]          # completed bars only
            today = bars[(bars.index >= day_open) & (bars.index < day_close)]
            last_end = today.index[-1] + pd.Timedelta(minutes=INTERVAL) if len(today) else day_open
            if now - last_end >= pd.Timedelta(minutes=INTERVAL * STALE_BARS):
                trader.error(f"market data stale/missing (last completed bar ends {last_end}); flat, stopped")
                trader.close_day()
                break
            if len(today) and today.index[-1] != seen:
                if today.index[0] != day_open:
                    trader.error("missing opening bar: no trading today")
                    trader.close_day()
                    break
                seen = today.index[-1]
                trader.on_bar(today)
            sleep_fn(5)
        except ConnectionError as e:
            log.warning("connection problem: %r", e)
            trader.recover(sleep_fn)
            break


# ----------------------------------------------------------------------------------- IB adapter
class IBRunner:
    """ib_async adapter for the traded instrument. Handles are ib_async Trade objects.

    MNQ: data and orders on the front-month future; ours = any MNQ future (all expiries).
    QQQ_CFD: data from the underlying Stock('QQQ','SMART','USD') 5-min TRADES bars (CFD history is unreliable),
    orders to CFD('QQQ','SMART','USD'); ours = exactly the qualified CFD conId (positions, orders, fills)."""

    def __init__(self, inst: Instrument = MNQ_FUT, client_id=None, front=True):
        from bot.live.broker import IBBroker, ib_port
        self.inst = inst
        self.symbol = "MNQ" if inst is MNQ_FUT else "QQQ"
        self.cid = int(client_id if client_id is not None else env("IB_CLIENT_ID_INTRADAY", "2"))
        self.host, self._port = env("IB_HOST", "127.0.0.1"), ib_port()
        self.base = IBBroker(client_id=self.cid)
        self.ib = self.base.ib
        self.lost = False
        self.ib.errorEvent += self._on_error
        self.ib.disconnectedEvent += self._on_disconnect
        self.contracts = {}
        self.contract = self.data_contract = None
        if inst is MNQ_FUT:
            if front:
                self.contract = self.data_contract = self._front()
        else:
            # the flatten-only job also needs the CFD conId to filter positions/orders
            self.contract = self._qualify_cfd()
            self.data_contract = self._qualify_stock() if front else None
        self.key = self.contract.conId if self.contract is not None else None
        self.bars = None
        self._pnl = None
        if front:
            try:
                self._pnl = self.ib.reqPnLSingle(self.accounts()[0], "", self.key)
            except Exception as e:
                log.warning("reqPnLSingle failed: %r", e)

    def _on_error(self, reqId, code, msg, contract):
        if code == 1100:
            self.lost = True
            log.error("IB 1100 connectivity lost: %s", msg)
        elif code in (1101, 1102):
            self.lost = False
            log.warning("IB %s connectivity restored: %s", code, msg)

    def _on_disconnect(self):
        self.lost = True
        log.error("IB API disconnected")

    def _front(self):
        from ib_async import Future
        cds = self.ib.reqContractDetails(Future(self.symbol, exchange="CME", currency="USD"))
        today = pd.Timestamp.now(tz=ET).date()
        exp = front_month([cd.contract.lastTradeDateOrContractMonth for cd in cds], today)
        if exp is None:
            raise RuntimeError(f"no {self.symbol} contract with >= {ROLL_DAYS} days to expiry")
        c = next(cd.contract for cd in cds if cd.contract.lastTradeDateOrContractMonth == exp)
        self.contracts[c.conId] = c
        log.info("front month %s %s conId=%s", c.localSymbol, exp, c.conId)
        return c

    def _qualified(self, c, what):
        q = [x for x in (self.ib.qualifyContracts(c) or []) if x is not None]
        if not q or not getattr(q[0], "conId", 0):
            raise RuntimeError(f"could not qualify {what} (no conId): CFD/market-data permission missing?")
        return q[0]

    def _qualify_cfd(self):
        from ib_async import CFD
        c = self._qualified(CFD(self.symbol, "SMART", "USD"), f"CFD {self.symbol}")
        if c.secType != "CFD":
            raise RuntimeError(f"qualified {self.symbol} is {c.secType}, not CFD")
        self.contracts[c.conId] = c
        log.info("CFD %s conId=%s", c.symbol, c.conId)
        return c

    def _qualify_stock(self):
        from ib_async import Stock
        c = self._qualified(Stock(self.symbol, "SMART", "USD"), f"Stock {self.symbol}")
        log.info("data from underlying %s STK conId=%s", c.symbol, c.conId)
        return c

    def _is_ours(self, c):
        if self.inst is MNQ_FUT:
            return c.symbol == self.symbol and c.secType == "FUT"
        return c.conId == self.key

    def history_and_stream(self) -> pd.DataFrame:
        self.bars = self.ib.reqHistoricalData(self.data_contract, "", HISTORY_DURATION, "5 mins", "TRADES",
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

    def port(self):
        return self._port

    def equity(self):
        return self.base.equity() * self.base.usd_rate()

    def positions(self) -> dict:
        out = {}
        for p in self.ib.reqPositions():              # fresh, not the cached ib.positions()
            if self._is_ours(p.contract) and p.position:
                c = p.contract
                c.exchange = c.exchange or ("CME" if self.inst is MNQ_FUT else "SMART")
                self.contracts.setdefault(c.conId, c)
                out[c.conId] = out.get(c.conId, 0) + int(p.position)
        return out

    def open_orders(self):
        return [(t, t.order.orderType == "STP") for t in self.ib.reqAllOpenOrders()
                if self._is_ours(t.contract) and t.orderStatus.status not in DONE]

    def market(self, qty, key=None):
        from ib_async import MarketOrder
        c = self.contracts[key] if key is not None else self.contract
        return self.ib.placeOrder(c, MarketOrder("BUY" if qty > 0 else "SELL", abs(qty)))

    def stop(self, pos, price):
        from ib_async import StopOrder
        return self.ib.placeOrder(self.contract, StopOrder("SELL" if pos > 0 else "BUY", abs(pos), price, tif="GTC"))

    def cancel(self, h):
        self.ib.cancelOrder(h.order)

    def global_cancel(self):
        """reqGlobalCancel: cancels EVERY working order of the account, any client (incl. the daily bot's stops)."""
        self.ib.reqGlobalCancel()

    def reject_reason(self, h):
        """IB's message for a rejected/cancelled order (ib_async appends error text to trade.log)."""
        msgs = [f"{e.errorCode} {e.message}".strip() for e in getattr(h, "log", []) if getattr(e, "message", "")]
        return msgs[-1] if msgs else ""

    def status(self, h):
        return h.orderStatus.status

    def filled(self, h):
        q = sum(f.execution.shares for f in h.fills) or h.orderStatus.filled
        return int(round(q)) * (1 if h.order.action == "BUY" else -1)

    def avg_price(self, h):
        if h.orderStatus.avgFillPrice:
            return h.orderStatus.avgFillPrice
        n = sum(f.execution.shares for f in h.fills)
        return sum(f.execution.shares * f.execution.price for f in h.fills) / n if n else float("nan")

    def commission(self, h):
        from ib_async.util import UNSET_DOUBLE
        if not h.fills:
            return None
        cs = [f.commissionReport for f in h.fills]
        if any(not c.execId or c.commission in (UNSET_DOUBLE,) or not np.isfinite(c.commission) for c in cs):
            return None
        total = 0.0
        for c in cs:
            ccy = (getattr(c, "currency", "") or "USD").upper()
            rate = 1.0 if ccy == "USD" else self.base.fx(ccy)     # units of ccy per 1 USD
            if not rate:
                log.warning("commission in %s and no %sUSD rate: cost unknown", ccy, ccy)
                return None
            total += c.commission / rate
        return float(total)

    def pnl(self):
        v = getattr(self._pnl, "dailyPnL", None)
        return float(v) if v is not None and np.isfinite(v) else None

    def sleep(self, s):
        self.ib.sleep(s)

    def connected(self):
        return self.ib.isConnected() and not self.lost

    def reconnect(self) -> bool:
        if not self.ib.isConnected():
            self.ib.connect(self.host, self._port, clientId=self.cid)
            self.lost = False
        return self.connected()

    def disconnect(self):
        try:
            if self.bars is not None:
                self.ib.cancelHistoricalData(self.bars)
        except Exception:
            pass
        finally:
            self.base.disconnect()


IBFutures = IBRunner      # backwards-compatible name


# ----------------------------------------------------------------------------------- main
def _on_signal(signum, frame):
    raise Terminated(f"signal {signum}")


def _write_hb(st, key, hb, now_fn, rc):
    now = pd.Timestamp.now(tz="UTC")
    out = {"ts": now.isoformat(timespec="seconds"), "date": str(now_fn().date()),
           **{k: hb.get(k) for k in ("status", "trades", "pnl", "contracts", "message")}}
    st.set_meta(key, json.dumps(out))
    log.info("%s %s (rc=%s)", key, json.dumps(out), rc)


def _connect_flat(inst, cid):
    """Flatten-only broker on client id `cid`; one connect attempt (a duplicate id is refused immediately)."""
    os.environ["IB_CONNECT_RETRIES"] = "1"
    return IBRunner(inst, client_id=cid, front=False)


def flatten_only(broker=None, now_fn=None, connect=None, sleep_fn=None) -> int:
    """Safety net run by cron at 15:57 and 12:57 ET: within [close-5 min, close+4 h] of today's session, cancel
    every order of the instrument and flatten it, alerting on anything found.

    IB only lets the placing client id cancel an order, so it connects with the RUNNER's id
    (IB_CLIENT_ID_INTRADAY, 2). Refused (the runner is still connected = duplicate id) -> retry every FLAT_RETRY s
    until close-1 min (a live runner flattens itself at close-5). Still refused at the deadline -> client id
    IB_CLIENT_ID_INTRADAY_FLAT (3): reqGlobalCancel() (ALL account orders, incl. the daily bot's stops, which the
    daily run re-places at 22:30), wait until no order of the instrument works, then flatten; CRITICAL alert.
    A closing order is never sent while a stop of the instrument is still working."""
    st = State(env("BOT_DB", "bot.db"))
    now_fn = now_fn or (lambda: pd.Timestamp.now(tz=ET))
    hb = {"status": "error", "trades": 0, "pnl": 0.0, "contracts": 0, "message": ""}
    rc = 1
    try:
        if env("INTRADAY_ENABLED", "no").lower() != "yes":
            hb.update(status="disabled", message="INTRADAY_ENABLED != yes")
            return (rc := 0)
        now = now_fn()
        times = session_times(now.date())
        if times is None or not (times[1] - FLAT_BEFORE <= now <= times[1] + pd.Timedelta(hours=4)):
            hb.update(status="nothing", message="not in the flatten window of a session")
            return (rc := 0)
        inst = instrument_from_env()
        connect = connect or (lambda cid: _connect_flat(inst, cid))
        sleep_fn = sleep_fn or time.sleep
        fallback = False
        if broker is None:
            runner_id = int(env("IB_CLIENT_ID_INTRADAY", "2"))
            deadline = times[1] - FLAT_DEADLINE
            while broker is None:
                try:
                    broker = connect(runner_id)
                except Exception as e:                  # duplicate client id / gateway down
                    if now_fn() >= deadline:
                        log.error("client id %s still refused at %s: %r", runner_id, deadline, e)
                        break
                    log.warning("client id %s refused (runner still connected?): %r; retry in %ss",
                                runner_id, e, FLAT_RETRY)
                    sleep_fn(FLAT_RETRY)
            if broker is None:
                fallback = True
                broker = connect(int(env("IB_CLIENT_ID_INTRADAY_FLAT", "3")))
        t = Trader(broker, st, max_contracts=10**6, inst=inst)
        t.day = now.date()
        t.hb = hb
        hb.update(status="ok")
        if not allowed_accounts(broker.accounts(), broker.port()):
            hb.update(status="error", message=f"refused account(s) {broker.accounts()}")
            return (rc := 4)
        found = bool(broker.open_orders()) or any(broker.positions().values())
        if fallback:
            msg = (f"runner client id still connected at the deadline; reqGlobalCancel() sent (ALSO cancels the "
                   f"daily bot's resting stops until its 22:30 run) and flattening {inst.ticker}")
            t.error(msg, "CRITICAL")
            broker.global_cancel()
            waited = 0.0
            while broker.open_orders() and waited < CANCEL_TIMEOUT:
                broker.sleep(POLL)
                waited += POLL
            if any(s for _, s in broker.open_orders()):
                t.error(f"{inst.ticker} stop still working after global cancel: no closing order sent "
                        "(would open a reverse position)", "CRITICAL")
                return (rc := 1)
        ok = t.flatten_all("flatten_only")
        hb["trades"] = t.trades
        if found and hb["status"] == "ok":
            hb["message"] = f"found {inst.ticker} orders/positions after the runner; cleaned"
            notify(f"INTRADAY flatten-only: found {inst.ticker} orders/positions after close-5; cancelled/flattened")
        return (rc := 0 if ok and not fallback else 1)
    except Exception as e:
        hb.update(status="error", message=repr(e))
        notify(f"INTRADAY flatten-only ERROR: {e!r}")
        log.exception("flatten-only failed")
        return 1
    finally:
        _write_hb(st, "last_run_intraday_flat", hb, now_fn, rc)
        if broker is not None and hasattr(broker, "disconnect"):
            broker.disconnect()


def main(argv=None, broker=None, now_fn=None, sleep_fn=None) -> int:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    a = argparse.ArgumentParser(prog="bot.intraday.live")
    a.add_argument("--flatten-only", action="store_true")
    args = a.parse_args(argv if argv is not None else [])
    if args.flatten_only:
        return flatten_only(broker, now_fn)
    st = State(env("BOT_DB", "bot.db"))
    now_fn = now_fn or (lambda: pd.Timestamp.now(tz=ET))
    hb = {"status": "error", "trades": 0, "pnl": 0.0, "contracts": 0, "message": ""}
    rc, trader = 1, None
    old = {}
    try:
        for s in (signal.SIGTERM, signal.SIGINT):
            try:
                old[s] = signal.signal(s, _on_signal)
            except ValueError:          # not the main thread (tests)
                pass
        if env("INTRADAY_ENABLED", "no").lower() != "yes":
            hb.update(status="disabled", message="INTRADAY_ENABLED != yes")
            return (rc := 0)
        try:
            inst = instrument_from_env()
            lev = float(env("INTRADAY_LEVERAGE", "") or inst.default_leverage)
            max_cost = float(env("INTRADAY_MAX_COST_BP", "") or inst.cost_alert_bp)
        except ValueError as e:
            hb.update(message=str(e))
            notify(f"INTRADAY REFUSED: {e}")
            return (rc := 4)
        if (why := check_leverage(inst, lev)):
            hb.update(message=why)
            notify(f"INTRADAY REFUSED: {why}")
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
        broker = broker or IBRunner(inst)
        trader = Trader(broker, st, leverage_cap=lev, inst=inst, max_cost_bp=max_cost,
                        max_contracts=int(env(inst.max_units_env, str(inst.max_units_default))))
        hb = trader.hb
        trader.day = day_open.date()
        if guard.kill_file_present():
            trader.flatten_all("kill")
            trader.done = True
            hb.update(status="kill", message="KILL file present")
            return (rc := 2)
        all_bars = broker.history_and_stream()
        history = [d for d in to_days(all_bars) if d["session"].iloc[0] < day_open.date()]
        why = trader.start(history, day_open, day_close)
        if why:
            trader.done = True
            status, msg = why.split(":", 1)
            hb.update(status="nothing" if status == "nothing" else "error", message=msg)
            st.log_event("INFO" if status == "nothing" else "ERROR", f"intraday: {msg}")
            if status != "nothing":
                notify(f"INTRADAY STOP: {msg}")
            return (rc := 4 if status == "refused" else 0 if status == "nothing" else 1)
        notify(f"INTRADAY start {day_open.date()} {inst.ticker}: equity {trader.sod:,.0f}, cap {trader.cap}x, max {trader.max_c}")
        run_session(trader, broker.frame, now_fn, sleep_fn or broker.sleep, day_open, day_close)
        trader.hb["trades"] = trader.trades
        trader.hb["contracts"] = abs(trader.position()) if broker.connected() else trader.hb["contracts"]
        if trader.sod:
            trader.hb["pnl"] = round(trader.day_pnl(), 2)
        if hb["status"] == "kill":
            return (rc := 2)
        notify(f"INTRADAY end {day_open.date()}: trades {trader.trades}, pnl {trader.hb['pnl']:+,.0f}, "
               f"status {hb['status']}")
        if (sleep_fn is None) and now_fn() < day_close - FLAT_BEFORE + pd.Timedelta(minutes=1):
            broker.sleep(max(0.0, (day_close - FLAT_BEFORE + pd.Timedelta(minutes=1) - now_fn()).total_seconds()))
        return (rc := 0 if hb["status"] == "ok" else 1)
    except (Exception, Terminated, KeyboardInterrupt) as e:
        hb.update(status="error", message=(hb.get("message") or "") + f" {e!r}")
        notify(f"INTRADAY ERROR: {e!r}")
        log.exception("intraday failed")
        return (rc := 1)
    finally:
        if trader is not None and not trader.done:     # finally-flatten: session not finished
            trader.done = True
            try:
                if trader.b.connected() or trader.b.reconnect():
                    trader.flatten("error_flatten")
            except BaseException as e:
                hb.update(status="error", message=f"{hb.get('message')} ; flatten failed {e!r}")
                notify(f"INTRADAY CRITICAL: emergency flatten failed {e!r}; GTC disaster stop + flatten-only job")
        _write_hb(st, "last_run_intraday", hb, now_fn, rc)
        for s, h in old.items():
            signal.signal(s, h)
        if broker is not None and hasattr(broker, "disconnect"):
            broker.disconnect()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
