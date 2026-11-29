"""Metrics + markdown report for intraday strategies."""
from pathlib import Path
import numpy as np
import pandas as pd

from bot.metrics import compute_stats
from bot.intraday.backtest import (ORB, NoiseArea, GaoMomentum, Params, Costs, run_backtest, split_days,
                                   cost_scenarios)
from bot.intraday.data import interval_minutes

LEVERAGES = (1, 2, 4)
FUTURES = {"MES": dict(multiplier=5.0, tick=1.25), "MNQ": dict(multiplier=2.0, tick=0.50)}


def intraday_stats(eq: pd.Series, trades: pd.DataFrame, initial: float) -> dict:
    """Stats over the active window only (warm-up days before the first `active` session excluded)."""
    act = eq.attrs.get("active")
    skipped = eq.attrs.get("skipped", 0)
    if act is not None and len(act):
        k = eq.index.get_loc(act[0])
        start = initial if k == 0 else float(eq.iloc[k - 1])
        eq = eq.iloc[k:]
    else:
        start = initial
    if len(trades):
        trades = trades[pd.to_datetime(trades["session"]) >= eq.index[0]]
    full = pd.concat([pd.Series([start], index=[eq.index[0] - pd.Timedelta(days=1)]), eq])
    tr = trades.assign(entry_date=pd.to_datetime(trades["session"]), exit_date=pd.to_datetime(trades["session"])) \
        if len(trades) else trades
    s = compute_stats(full, tr)
    n_days = len(eq)
    years = n_days / 252
    s["days"] = n_days
    s["skipped"] = skipped
    s["trades"] = len(trades)
    s["win_rate"] = float((trades["pnl"] > 0).mean()) if len(trades) else 0.0
    r = (trades["pnl"] / trades["risk"]).replace([np.inf, -np.inf], np.nan).dropna() if len(trades) else pd.Series()
    s["avg_r"] = float(r.mean()) if len(r) else np.nan
    s["trades_per_day"] = len(trades) / n_days if n_days else 0.0
    me = float(full.mean())
    s["turnover"] = float(2 * trades["notional"].sum() / me / years) if len(trades) else 0.0
    s["cost_drag"] = float(trades["costs"].sum() / me / years) if len(trades) else 0.0
    s["total_return"] = float(eq.iloc[-1] / start - 1)
    s["years_for_t2"] = (2 / s["sharpe"]) ** 2 if abs(s["sharpe"]) > 1e-9 else np.inf
    return s


def strategies(interval: str, lev: float):
    im = interval_minutes(interval)
    out = []
    if im <= 5:                              # opening range = first 5 minutes, built from bars ending <= 09:35
        out.append(ORB(stop_mode="bar_extreme", target_r=10, interval_min=im))   # Zarattini & Aziz 2023
        out.append(ORB(stop_mode="atr10", interval_min=im))
    out.append(NoiseArea(interval_min=im, check_min=max(30, im), first_check_min=max(30, im)))
    out.append(GaoMomentum(interval_min=im, lev=lev))
    return out


def fmt_row(scen, name, lev, s):
    ar = "n/a" if np.isnan(s["avg_r"]) else f"{s['avg_r']:+.2f}"
    return (f"| {scen} | {name} | {lev}x | {s['days']} | {s['skipped']} | {s['trades']} | {s['win_rate']:.0%} | "
            f"{ar} | {s['total_return']:+.1%} | {s['cagr']:+.1%} | {s['vol']:.1%} | {s['sharpe']:.2f} | "
            f"{s['max_dd']:.1%} | {s['turnover']:.0f}x | {s['cost_drag']:.1%} | {s['years_for_t2']:.1f} |")


HEADER = ("| Costs | Strategy | Lev cap | Days | Skipped | Trades | Win | Avg R | Total ret | CAGR | Vol | Sharpe | "
          "MaxDD | Turnover/yr | Cost drag/yr | Yrs for t=2 |\n"
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")


def run_all(bars: pd.DataFrame, interval: str, futures: str | None = None):
    fut = FUTURES.get(futures) if futures else None
    rows, curves = [], {}
    for scen, costs in cost_scenarios(fut).items():
        for lev in LEVERAGES:
            for strat in strategies(interval, lev):
                p = Params(leverage_cap=lev, multiplier=fut["multiplier"] if fut else 1.0, integer=bool(fut))
                eq, tr = run_backtest(bars, strat, p, costs)
                s = intraday_stats(eq, tr, p.initial_equity)
                rows.append((scen, strat.name, lev, s))
                curves[f"{scen} {strat.name} {lev}x"] = eq
    return rows, curves


def write_report(ticker: str, interval: str, bars: pd.DataFrame, source: str, out_dir="results",
                 futures: str | None = None) -> Path:
    rows, curves = run_all(bars, interval, futures)
    days = split_days(bars)
    first, last = days[0]["session"].iloc[0], days[-1]["session"].iloc[0]
    out = Path(out_dir); out.mkdir(exist_ok=True)
    pd.DataFrame(curves).to_csv(out / f"equity_intraday_{ticker}_{interval}.csv")
    mode = (f"FUTURES mode {futures}: integer contracts, multiplier ${FUTURES[futures]['multiplier']:.0f}, "
            f"tick {FUTURES[futures]['tick']}" if futures else
            "ETF mode (fractional shares). Futures mode is only enabled when a futures CSV is supplied "
            "(--futures MES|MNQ with <MES|MNQ>_<interval>.csv); ETF prices are never scaled into a futures proxy.")
    n = max(len(days), 1)
    lines = [f"# Intraday backtest: {ticker} {interval}", "",
             f"Data: {source}; {len(days)} sessions ({first} to {last}), {len(bars)} regular-session bars. {mode}", "",
             "Days = sessions after warm-up (14-15 past sessions excluded from Days/Sharpe). Skipped = sessions "
             "whose 09:30 bar is missing (session open from the XNYS calendar); no trading on those days.", "",
             "Costs per side: **conservador** = $0.0035/share + 1 bp slippage; **papel** = $0.0035/share + "
             "$0.001/share slippage (futures: $0.62/contract + 1 tick). Fills at next bar open; stops at stop or "
             "gapped open; stop before target intrabar. Daily loss limit -3 %. Flat at close.", "",
             HEADER] + [fmt_row(*r) for r in rows] + ["",
             "**Yrs for t=2** = (2 / Sharpe)^2: years of data needed for the observed annualized Sharpe to reach "
             f"t ~ 2 (iid daily returns). This sample ({n} sessions, {n/252:.2f} yr) cannot distinguish a strategy "
             f"from zero unless |Sharpe| > {2 / np.sqrt(n / 252):.1f}.", "",
             "Notes:",
             "- A (ORB): opening range = bars from 09:30 ending <= 09:35 (works on 1m and 5m), entry at the open of "
             "the first bar after 09:35. 'range stop, 10R' is the Zarattini & Aziz (2023) rule; 'ATR10% stop' is a "
             "variant. R is measured from the actual fill price. Skipped on bars > 5 min.",
             "- **Sizing binds on the leverage cap**: with a 1 % risk budget and stops of ~0.1-0.3 % of price, the "
             "risk-based size wants 3-10x, so the cap decides; effective risk per trade ~ stop% x leverage, "
             "not 1 %.",
             "- B on 1h checks hourly (adaptation). B may reverse at the same check after a trail exit. "
             "C on 1h uses the 09:30-10:30 bar as signal window (paper: prior close to 10:00). C runs at the cap.",
             "- Regulatory leverage (UNVERIFIED): ESMA/FCA retail CFD caps 20:1 on major indices; exchange-traded "
             "futures (MES/MNQ) are margin-based.",
             "- Prices: yfinance fallback uses auto_adjust=True (split+dividend adjusted); Alpaca CSVs use "
             "adjustment=all. yfinance intraday bars occasionally have gaps (see Skipped).",
             ]
    path = out / f"report_intraday_{ticker}_{interval}.md"
    path.write_text("\n".join(lines) + "\n")
    return path
