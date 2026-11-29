"""Intraday event-loop backtester (one position, flat at close) + three strategies.

Timing rules (no look-ahead):
* Strategy sees only completed bars (bars[:i+1] of today) and *past* days (history).
* Orders decided on bar i fill at bar i+1 open +/- slippage.
* Stops: if a bar OPENS beyond the stop -> fill at that open (gap); else if the range touches it -> fill at stop
  (minus slippage). Stop is checked before target on the same bar (pessimistic). Entry bar can stop out.
* Last bar of the session: position closed at its close (minus slippage). No overnight exposure.
* Daily loss limit: if marked-to-market equity <= (1 - daily_loss_limit) * start-of-day equity at a bar close,
  flatten at the next open and stop trading that day.
* Session open/close come from the XNYS calendar (`session_open`/`session_close` columns). If the bar starting at
  the official open is missing, strategies with needs_open=True skip the day (counted in eq.attrs["skipped"]).
* eq.attrs["active"] = sessions on which the strategy was warmed up (strategy.ready) and not skipped.
* Sizing unit: shares (ETF, fractional) or integer contracts (futures, Params.multiplier/integer).
* R is measured from the actual fill: stop distance |fill - stop|; target = fill +/- target_r * that distance.
"""
from dataclasses import dataclass
import numpy as np
import pandas as pd


@dataclass
class Costs:
    commission_per_share: float = 0.0035   # per share (ETF) or per contract (futures) per side
    slip_bps: float = 1.0                  # proportional slippage per side
    slip_abs: float = 0.0                  # absolute slippage per side in price units ($/share or 1 tick)

    def slip(self, px):
        return px * self.slip_bps / 1e4 + self.slip_abs


def cost_scenarios(futures: dict | None = None) -> dict:
    """'conservador' = $0.0035/sh + 1 bp/side; 'papel' = $0.0035/sh + $0.001/sh (ETF) or
    $0.62/contract + 1 tick (futures; conservador = $0.62/contract + 1 bp)."""
    if futures:
        return {"conservador": Costs(0.62, 1.0), "papel": Costs(0.62, 0.0, futures["tick"])}
    return {"conservador": Costs(0.0035, 1.0), "papel": Costs(0.0035, 0.0, 0.001)}


@dataclass
class Params:
    leverage_cap: float = 4.0
    daily_loss_limit: float = 0.03
    initial_equity: float = 100_000.0
    multiplier: float = 1.0                # futures point value ($5 MES, $2 MNQ)
    integer: bool = False                  # integer contracts (futures)


def split_days(bars: pd.DataFrame) -> list[pd.DataFrame]:
    return [g for _, g in bars.groupby("session", sort=True)]


def run_backtest(bars: pd.DataFrame, strategy, params: Params = Params(), costs: Costs = Costs()):
    """Returns (daily_equity Series indexed by session date, trades DataFrame)."""
    days = split_days(bars)
    eq = params.initial_equity
    M = params.multiplier
    curve, trades, active, skipped = {}, [], [], []
    for k, day in enumerate(days):
        history = days[:k]                      # strictly past sessions
        sess = day["session"].iloc[0]
        d_open = day["session_open"].iloc[0] if "session_open" in day else day.index[0]
        if getattr(strategy, "needs_open", True) and day.index[0] != d_open:
            skipped.append(sess)
            curve[sess] = eq
            continue
        strategy.start_day(history, d_open, day["session_close"].iloc[0])
        if getattr(strategy, "ready", True):
            active.append(sess)
        O, H, L, C = (day[c].to_numpy(float) for c in ("open", "high", "low", "close"))
        n = len(day)
        sod = eq
        pos = None                              # dict(side, qty, entry, stop, target, t_in, comm)
        pending, halted = None, False

        def close(px, t, reason):
            nonlocal eq, pos
            comm = pos["qty"] * costs.commission_per_share
            gross = pos["side"] * pos["qty"] * M * (px - pos["entry"])
            pnl = gross - comm
            eq += pnl
            trades.append(dict(session=day["session"].iloc[0], entry_date=pos["t_in"], exit_date=t,
                               side=pos["side"], qty=pos["qty"], entry=pos["entry"], exit=px,
                               pnl=pnl - pos["comm"], gross=gross, risk=pos["risk"],
                               costs=comm + pos["comm"] + pos["slipcost"] + pos["qty"] * M * costs.slip(px),
                               notional=pos["qty"] * M * pos["entry"], reason=reason))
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
                    cap_qty = params.leverage_cap * eq / (px * M)
                    stop = pending.get("stop")
                    if stop is None and pending.get("stop_dist"):
                        stop = px - s * pending["stop_dist"]
                    if stop is not None and s * (px - stop) <= 0:
                        qty = 0.0                 # gapped through the intended stop: skip
                    elif "risk" in pending:
                        qty = pending["risk"] * eq / (abs(px - stop) * M)
                    else:
                        qty = pending["lev"] * eq / (px * M)
                    qty = float(min(qty, cap_qty))
                    if params.integer:
                        qty = float(np.floor(qty))
                    if qty > 0:
                        comm = qty * costs.commission_per_share
                        eq -= comm
                        dist = abs(px - stop) if stop is not None else None
                        tr_ = pending.get("target_r")
                        pos = dict(side=s, qty=qty, entry=px, t_in=t, comm=comm,
                                   slipcost=qty * M * costs.slip(O[i]), stop=stop,
                                   risk=qty * M * dist if dist else np.nan,
                                   target=px + s * tr_ * dist if (tr_ and dist) else None)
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
            mtm = eq + (pos["side"] * pos["qty"] * M * (C[i] - pos["entry"]) if pos else 0.0)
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
        curve[sess] = eq
    eqs = pd.Series(curve, dtype=float)
    eqs.index = pd.to_datetime(eqs.index)
    eqs.attrs["active"] = pd.to_datetime(pd.Index(active))
    eqs.attrs["skipped"] = len(skipped)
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
        m = minute_of_day(d.index, d["session_open"].iloc[0] if "session_open" in d else d.index[0])
        rows.append(pd.Series((d["close"].to_numpy() / d["open"].iloc[0] - 1), index=m).abs())
    return pd.concat(rows, axis=1).mean(axis=1, skipna=True)


# ----------------------------------------------------------------------------------- strategies
class ORB:
    """Zarattini & Aziz (2023) opening-range breakout. Opening range = bars from the official open ending
    <= open + or_minutes (default 5, independent of bar size). Direction = sign(range close - range open);
    entry at the open of the first bar after the range. Stop: range low/high ('bar_extreme', paper default,
    with target_r=10) or stop_frac * 14d ATR ('atr10'). R measured from the actual fill. Exit stop/target/EOD;
    size = risk_frac of equity per trade, capped by leverage."""
    needs_open = True

    def __init__(self, risk_frac=0.01, stop_mode="atr10", stop_frac=0.10, atr_n=14, target_r=None,
                 or_minutes=5, interval_min=5):
        self.risk_frac, self.stop_mode, self.stop_frac, self.atr_n, self.target_r = \
            risk_frac, stop_mode, stop_frac, atr_n, target_r
        self.or_minutes, self.interval_min = or_minutes, interval_min
        tag = "ATR10% stop" if stop_mode == "atr10" else "range stop"
        self.name = f"A. ORB ({or_minutes}-min, {tag}" + (f", {target_r}R)" if target_r else ")")

    def start_day(self, history, day_open, session_close):
        self.atr = atr(history, self.atr_n)
        self.day_open = day_open
        self.ready = self.atr is not None

    def on_bar(self, bars, state):
        if not self.ready or self.interval_min > self.or_minutes:
            return None
        t_end = bars.index[-1] + pd.Timedelta(minutes=self.interval_min)
        if t_end != self.day_open + pd.Timedelta(minutes=self.or_minutes):
            return None
        rng = bars[bars.index >= self.day_open]
        side = int(np.sign(rng["close"].iloc[-1] - rng["open"].iloc[0]))
        if side == 0:
            return None                           # doji: no trade
        if self.stop_mode == "atr10":
            act = dict(side=side, risk=self.risk_frac, stop_dist=self.stop_frac * self.atr)
        else:
            act = dict(side=side, risk=self.risk_frac,
                       stop=rng["low"].min() if side > 0 else rng["high"].max())
        if self.target_r:
            act["target_r"] = self.target_r
        return act


class NoiseArea:
    """Zarattini, Aziz & Barbon (2024) SPY intraday momentum. Bands: max(open, prev_close)*(1+sigma_t),
    min(open, prev_close)*(1-sigma_t). Checks at bars ending on :00/:30 from 10:00 (every check_min minutes).
    Long above upper / short below lower; trailing exit: long if close < max(upper, VWAP), short symmetric.
    Leverage = min(lev_cap, target_vol / 14d daily vol)."""
    name = "B. Noise-area momentum"
    needs_open = True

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
        self.ready = self.sigma is not None and self.lev is not None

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
        # trail exit; reversal allowed at the same check if the opposite band is already breached
        if s > 0 and c < max(up, vwap):
            return dict(side=-1, lev=self.lev, reason="trail") if c < lo else dict(side=0, reason="trail")
        if s < 0 and c > min(lo, vwap):
            return dict(side=1, lev=self.lev, reason="trail") if c > up else dict(side=0, reason="trail")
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
    needs_open = True

    def __init__(self, interval_min=5, lev=1.0):
        self.interval_min, self.lev = interval_min, lev

    def start_day(self, history, day_open, session_close):
        self.prev_close = history[-1]["close"].iloc[-1] if history else None
        self.day_open, self.close_t = day_open, session_close
        self.sig = None
        self.ready = self.prev_close is not None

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
