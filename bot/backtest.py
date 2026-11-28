"""Owner: branch strategy-backtest."""
import pandas as pd
from bot.config import Params, META, COST_PER_SIDE, FINANCING_ANNUAL, INITIAL_CAPITAL
from bot.contracts import Result, Position, TRADE_COLS
from bot.signals import plan_day


def _cost_rate(t):
    return COST_PER_SIDE.get(META.get(t, {}).get("asset_class"), COST_PER_SIDE["default"])


def run_backtest(frames: dict[str, pd.DataFrame], p: Params, start: str | None = None, end: str | None = None,
                 initial_capital: float | None = None) -> Result:
    """frames already contain IND_COLS. Simulates plan_day fills day by day.

    Accounting: a position locks margin = qty*entry/leverage in cash; closing returns
    margin + (exit-entry)*qty. Entry cost is charged in cash at fill and attributed
    pro-rata to each (partial) close in the trade's pnl.
    """
    cash = float(initial_capital if initial_capital is not None else INITIAL_CAPITAL)
    dates = sorted(set().union(*(f.index for f in frames.values())))
    dates = [d for d in dates if (start is None or d >= pd.Timestamp(start)) and (end is None or d <= pd.Timestamp(end))]
    bars = {t: f[["open", "high", "low", "close", "atr_pct"]].to_dict("index") for t, f in frames.items()}
    last_close: dict[str, float] = {}
    pos: dict[str, Position] = {}
    entry_cost: dict[str, float] = {}       # per-unit entry cost of the open position
    last_atr: dict[str, float] = {}
    last_day: dict[str, pd.Timestamp] = {}
    pend_entries, pend_exits = {}, {}       # per ticker, persist until that ticker's next bar
    trades, equity, gross, plans, plan, prev_d = [], {}, {}, [], None, None

    def close(t, qty, price, d, reason):
        nonlocal cash
        ps = pos[t]
        cost = qty * price * _cost_rate(t)
        cash += qty * ps.entry_price / ps.leverage + (price - ps.entry_price) * qty - cost
        trades.append((t, ps.entry_date, ps.entry_price, d, price, qty,
                       (price - ps.entry_price) * qty - cost - entry_cost[t] * qty, reason))
        ps.qty -= qty
        if ps.qty <= 1e-12:
            del pos[t], entry_cost[t]

    for d in dates:
        today = {t: b[d] for t, b in bars.items() if d in b}
        if plan is not None:
            for u in plan.updates:
                if u.ticker in pos:
                    pos[u.ticker].stop = max(pos[u.ticker].stop, u.stop)   # never lower a stop
                    pos[u.ticker].take_profit = u.take_profit
            pend_exits.update({x.ticker: x for x in plan.exits})
            pend_entries.update({e.ticker: e for e in plan.entries})
        for t in [t for t in pend_exits if t in today]:                    # technical exits at open
            x = pend_exits.pop(t)
            if t in pos:
                close(t, pos[t].qty, today[t]["open"], d, x.reason)
        for t in [t for t in pend_entries if t in today]:                  # valid for one bar of t only
            e, b = pend_entries.pop(t), today[t]
            if t in pos or not b["low"] <= e.limit_price:
                continue
            px = min(b["open"], e.limit_price)
            rate = _cost_rate(t)
            qty = min(e.qty, cash / (px / e.leverage + px * rate))          # never spend more than cash
            if qty <= 0:
                continue
            cash -= qty * px / e.leverage + qty * px * rate
            sc = px / e.limit_price                                         # levels follow the actual fill
            pos[t] = Position(t, qty, px, d, e.stop * sc, e.take_profit * sc, False, e.leverage)
            entry_cost[t] = px * rate

        # resting stops / TPs, only for positions filled before today
        for t in list(pos):
            ps, b = pos[t], today.get(t)
            if b is None or ps.entry_date >= d:
                continue
            o, h, lo = b["open"], b["high"], b["low"]
            stop_px = None
            if o <= ps.stop:
                stop_px = o                       # gap through the stop
            elif lo <= ps.stop:
                stop_px = ps.stop
            elif p.overnight_rule and last_atr.get(t, float("nan")) == last_atr.get(t, float("nan")):
                # Mark 3 §5 overnight gap: open gapped DOWN vs previous close by > k*ATR%
                # (weekend factor after a weekend) and sits within one ATR% of the stop -> fill at open.
                atrp, pc = last_atr[t], last_close[t]
                kk = p.overnight_k_weekend if (d - last_day[t]).days > 1 else p.overnight_k
                if (pc - o) / pc > kk * atrp and o <= ps.stop * (1 + atrp):
                    stop_px = o
            if stop_px is not None:               # stop beats TP on the same bar
                close(t, ps.qty, stop_px, d, "stop")
                continue
            if h >= ps.take_profit:
                px = max(o, ps.take_profit)
                if not ps.tp1_done:
                    close(t, ps.qty * p.tp1_fraction, px, d, "tp1")
                    if t in pos:
                        ps.tp1_done, ps.stop = True, max(ps.stop, ps.entry_price)   # break-even
                else:
                    close(t, ps.qty, px, d, "tp2")

        # financing on the borrowed part of leveraged positions, per calendar day
        days = (d - prev_d).days if prev_d is not None else 0
        for t, b in today.items():
            last_close[t], last_atr[t], last_day[t] = b["close"], b["atr_pct"], d
        for t, ps in pos.items():
            if ps.leverage > 1 and days:
                cash -= ps.qty * last_close[t] * (ps.leverage - 1) / ps.leverage * FINANCING_ANNUAL / 365 * days
        eq = cash + sum(ps.qty * ps.entry_price / ps.leverage + (last_close[t] - ps.entry_price) * ps.qty
                        for t, ps in pos.items())
        equity[d] = eq
        gross[d] = sum(ps.qty * last_close[t] for t, ps in pos.items()) / eq if eq > 0 else 0.0
        plan = plan_day(frames, d, list(pos.values()), eq, cash, p)
        plans.append(plan)
        prev_d = d

    eq_s = pd.Series(equity, dtype=float)
    eq_s.attrs["gross_exposure"] = pd.Series(gross, dtype=float)   # sum notional / equity per day
    return Result(eq_s, pd.DataFrame(trades, columns=TRADE_COLS), plans)
