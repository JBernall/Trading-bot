"""Intraday event-loop backtester (one position, flat at close) + three strategies.

Timing rules (no look-ahead):
* Strategy sees only completed bars (bars[:i+1] of today) and *past* days (history).
* Orders decided on bar i fill at bar i+1 open +/- slippage.
* Stops: if a bar OPENS beyond the stop -> fill at that open (gap); else if the range touches it -> fill at stop
  (minus slippage). Stop is checked before target on the same bar (pessimistic). Entry bar can stop out.
* Last bar of the session: position closed at its close (minus slippage). No overnight exposure.
* Daily loss limit: if marked-to-market equity <= (1 - daily_loss_limit) * start-of-day equity at a bar close,
  flatten at the next open and stop trading that day.
"""
from dataclasses import dataclass
import numpy as np
import pandas as pd


@dataclass
class Costs:
    commission_per_share: float = 0.0035   # IBKR-style; futures: use per-contract via share-equivalent
    slip_bps: float = 1.0                  # per side, ~1 tick on MES/MNQ, conservative vs. SPY's $0.01

    def slip(self, px):
        return px * self.slip_bps / 1e4


@dataclass
class Params:
    leverage_cap: float = 4.0
    daily_loss_limit: float = 0.03
    initial_equity: float = 100_000.0


def split_days(bars: pd.DataFrame) -> list[pd.DataFrame]:
    return [g for _, g in bars.groupby("session", sort=True)]


def run_backtest(bars: pd.DataFrame, strategy, params: Params = Params(), costs: Costs = Costs()):
    """Returns (daily_equity Series indexed by session date, trades DataFrame)."""
    days = split_days(bars)
    eq = params.initial_equity
    curve, trades = {}, []
    for k, day in enumerate(days):
        history = days[:k]                      # strictly past sessions
        strategy.start_day(history, day.index[0], day["session_close"].iloc[0])
        O, H, L, C = (day[c].to_numpy(float) for c in ("open", "high", "low", "close"))
        n = len(day)
        sod = eq
        pos = None                              # dict(side, qty, entry, stop, target, t_in, comm)
        pending, halted = None, False

        def close(px, t, reason):
            nonlocal eq, pos
            comm = pos["qty"] * costs.commission_per_share
            pnl = pos["side"] * pos["qty"] * (px - pos["entry"]) - comm
            eq += pnl
            gross = pos["side"] * pos["qty"] * (px - pos["entry"])
            trades.append(dict(session=day["session"].iloc[0], entry_date=pos["t_in"], exit_date=t,
                               side=pos["side"], qty=pos["qty"], entry=pos["entry"], exit=px,
                               pnl=pnl - pos["comm"], gross=gross,
                               costs=comm + pos["comm"] + pos["slipcost"] + pos["qty"] * costs.slip(px),
                               notional=pos["qty"] * pos["entry"], reason=reason))
            # entry commission was deducted from eq at entry; trade pnl is net of both sides
            pos = None

        for i in range(n):
            t = day.index[i]
            # 1. pending order at this bar's open
            if pending is not None:
                if pos is not None and (pending["side"] == 0 or pending["side"] != pos["side"]):
                    px = O[i] - pos["side"] * costs.slip(O[i])
                    close(px, t, pending.get("reason", "signal"))
                if pending["side"] != 0 and pos is None and not halted:
                    s = pending["side"]
                    px = O[i] + s * costs.slip(O[i])
                    cap_qty = params.leverage_cap * eq / px
                    stop = pending.get("stop")
                    if stop is None and pending.get("stop_dist"):
                        stop = px - s * pending["stop_dist"]
                    if stop is not None and s * (px - stop) <= 0:
                        qty = 0.0                 # gapped through the intended stop: skip
                    elif "risk" in pending:
                        qty = pending["risk"] * eq / abs(px - stop)
                    else:
                        qty = pending["lev"] * eq / px
                    qty = float(min(qty, cap_qty))
                    if qty > 0:
                        comm = qty * costs.commission_per_share
                        eq -= comm
                        td = pending.get("target_dist")
                        pos = dict(side=s, qty=qty, entry=px, t_in=t, comm=comm,
                                   slipcost=qty * costs.slip(O[i]), stop=stop,
                                   target=px + s * td if td else None)
                pending = None
            # 2. stop / target inside this bar (stop first = pessimistic)
            if pos is not None:
                s, st, tg = pos["side"], pos["stop"], pos["target"]
                if st is not None and (s * (O[i] - st) <= 0):
                    close(O[i] - s * costs.slip(O[i]), t, "stop_gap")
                elif st is not None and ((s > 0 and L[i] <= st) or (s < 0 and H[i] >= st)):
                    close(st - s * costs.slip(st), t, "stop")
                elif tg is not None and ((s > 0 and H[i] >= tg) or (s < 0 and L[i] <= tg)):
                    close(tg - s * costs.slip(tg), t, "target")
            # 3. end of day
            if i == n - 1:
                if pos is not None:
                    close(C[i] - pos["side"] * costs.slip(C[i]), t, "eod")
                break
            # 4. daily loss limit on marked-to-market equity
            mtm = eq + (pos["side"] * pos["qty"] * (C[i] - pos["entry"]) if pos else 0.0)
            if not halted and mtm <= sod * (1 - params.daily_loss_limit):
                halted = True
                pending = dict(side=0, reason="loss_limit") if pos else None
                continue
            if halted:
                continue
            # 5. strategy decision on completed bar i
            state = dict(side=pos["side"] if pos else 0, entry=pos["entry"] if pos else None)
            act = strategy.on_bar(day.iloc[: i + 1], state)
            if act:
                if "update_stop" in act and pos is not None:
                    pos["stop"] = act["update_stop"]
                if "side" in act:
                    pending = act
        curve[day["session"].iloc[0]] = eq
    eqs = pd.Series(curve, dtype=float)
    eqs.index = pd.to_datetime(eqs.index)
    return eqs, pd.DataFrame(trades)


# ----------------------------------------------------------------------------------- helpers
def daily_ohlc(history: list[pd.DataFrame]) -> pd.DataFrame:
    return pd.DataFrame([dict(open=d["open"].iloc[0], high=d["high"].max(), low=d["low"].min(),
                              close=d["close"].iloc[-1]) for d in history])


def atr(history: list[pd.DataFrame], n: int = 14) -> float | None:
    if len(history) < n + 1:
        return None
    d = daily_ohlc(history[-(n + 1):])
    pc = d["close"].shift()
    tr = pd.concat([d["high"] - d["low"], (d["high"] - pc).abs(), (d["low"] - pc).abs()], axis=1).max(axis=1)
    return float(tr.iloc[1:].mean())


def minute_of_day(idx: pd.DatetimeIndex, day_open: pd.Timestamp) -> np.ndarray:
    return ((idx - day_open).total_seconds() // 60).astype(int)


def noise_sigma(history: list[pd.DataFrame], lookback: int = 14) -> pd.Series | None:
    """sigma[m] = mean over the last `lookback` PAST sessions of |close at minute m / day open - 1|,
    m = minutes since open of the bar start. Uses only `history` (past days)."""
    if len(history) < lookback:
        return None
    rows = []
    for d in history[-lookback:]:
        m = minute_of_day(d.index, d.index[0])
        rows.append(pd.Series((d["close"].to_numpy() / d["open"].iloc[0] - 1), index=m).abs())
    return pd.concat(rows, axis=1).mean(axis=1, skipna=True)


# ----------------------------------------------------------------------------------- strategies
class ORB:
    """Zarattini & Aziz (2023) 5-min opening-range breakout. Direction of first bar; enter at open of 2nd bar;
    stop = stop_frac * 14d ATR (stop_mode='atr10') or first-bar low/high ('bar_extreme'); exit stop/target/EOD;
    size = risk_frac of equity per trade, capped by leverage."""
    name = "A. ORB (5-min)"

    def __init__(self, risk_frac=0.01, stop_mode="atr10", stop_frac=0.10, atr_n=14, target_r=None):
        self.risk_frac, self.stop_mode, self.stop_frac, self.atr_n, self.target_r = \
            risk_frac, stop_mode, stop_frac, atr_n, target_r

    def start_day(self, history, day_open, session_close):
        self.atr = atr(history, self.atr_n)

    def on_bar(self, bars, state):
        if len(bars) != 1 or self.atr is None:
            return None
        b = bars.iloc[0]
        side = int(np.sign(b["close"] - b["open"]))
        if side == 0:
            return None                           # doji: no trade
        if self.stop_mode == "atr10":
            act = dict(side=side, risk=self.risk_frac, stop_dist=self.stop_frac * self.atr)
        else:                                     # stop at first-bar extreme; distance approximated from close
            stop = b["low"] if side > 0 else b["high"]
            act = dict(side=side, risk=self.risk_frac, stop=stop,
                       stop_dist=max(abs(b["close"] - stop), 1e-6))
        if self.target_r:
            act["target_dist"] = self.target_r * act["stop_dist"]
        return act


class NoiseArea:
    """Zarattini, Aziz & Barbon (2024) SPY intraday momentum. Bands: max(open, prev_close)*(1+sigma_t),
    min(open, prev_close)*(1-sigma_t). Checks at bars ending on :00/:30 from 10:00 (every check_min minutes).
    Long above upper / short below lower; trailing exit: long if close < max(upper, VWAP), short symmetric.
    Leverage = min(lev_cap, target_vol / 14d daily vol)."""
    name = "B. Noise-area momentum"

    def __init__(self, lookback=14, check_min=30, target_vol=0.02, interval_min=5, first_check_min=30):
        self.lookback, self.check_min, self.target_vol = lookback, check_min, target_vol
        self.interval_min, self.first_check_min = interval_min, first_check_min

    def start_day(self, history, day_open, session_close):
        self.sigma = noise_sigma(history, self.lookback)
        self.prev_close = history[-1]["close"].iloc[-1] if history else None
        if len(history) >= self.lookback + 1:
            c = daily_ohlc(history[-(self.lookback + 1):])["close"]
            vol = float(c.pct_change().dropna().std())
            self.lev = self.target_vol / vol if vol > 0 else 0.0
        else:
            self.lev = None
        self.day_open = day_open

    def bands(self, bars):
        m = minute_of_day(bars.index[-1:], self.day_open)[0]
        sig = self.sigma.get(m, np.nan)
        o = bars["open"].iloc[0]
        return max(o, self.prev_close) * (1 + sig), min(o, self.prev_close) * (1 - sig)

    def on_bar(self, bars, state):
        if self.sigma is None or self.lev is None:
            return None
        end_min = minute_of_day(bars.index[-1:], self.day_open)[0] + self.interval_min
        if end_min < self.first_check_min or end_min % self.check_min:
            return None
        up, lo = self.bands(bars)
        if np.isnan(up):
            return None
        c = bars["close"].iloc[-1]
        tp = (bars["high"] + bars["low"] + bars["close"]) / 3
        vwap = float((tp * bars["volume"]).sum() / bars["volume"].sum()) if bars["volume"].sum() > 0 else c
        s = state["side"]
        if s > 0 and c < max(up, vwap):
            return dict(side=0, reason="trail")
        if s < 0 and c > min(lo, vwap):
            return dict(side=0, reason="trail")
        if s == 0 and c > up:
            return dict(side=1, lev=self.lev)
        if s == 0 and c < lo:
            return dict(side=-1, lev=self.lev)
        return None


class GaoMomentum:
    """Gao, Han, Li & Zhou (2018): sign of return prior close -> open+30min predicts last 30 min.
    Signal on the first bar whose END >= open+30min; position from close-30min to close at `lev` x equity.
    With 1h bars the signal window is the 09:30-10:30 bar (adaptation)."""
    name = "C. Gao market intraday momentum"

    def __init__(self, interval_min=5, lev=1.0):
        self.interval_min, self.lev = interval_min, lev

    def start_day(self, history, day_open, session_close):
        self.prev_close = history[-1]["close"].iloc[-1] if history else None
        self.day_open, self.close_t = day_open, session_close
        self.sig = None

    def on_bar(self, bars, state):
        if self.prev_close is None:
            return None
        t_end = bars.index[-1] + pd.Timedelta(minutes=self.interval_min)
        if self.sig is None and t_end >= self.day_open + pd.Timedelta(minutes=30):
            self.sig = int(np.sign(bars["close"].iloc[-1] / self.prev_close - 1))
        # next bar starts at t_end; enter if it starts at close-30min (last 30 minutes)
        if state["side"] == 0 and self.sig and t_end == self.close_t - pd.Timedelta(minutes=30):
            return dict(side=self.sig, lev=self.lev)
        return None
