"""Metrics + markdown report for intraday strategies."""
from pathlib import Path
import numpy as np
import pandas as pd

from bot.metrics import compute_stats
from bot.intraday.backtest import ORB, NoiseArea, GaoMomentum, Params, Costs, run_backtest, split_days
from bot.intraday.data import interval_minutes

LEVERAGES = (1, 2, 4)


def intraday_stats(eq: pd.Series, trades: pd.DataFrame, initial: float) -> dict:
    full = pd.concat([pd.Series([initial], index=[eq.index[0] - pd.Timedelta(days=1)]), eq])
    tr = trades.assign(entry_date=pd.to_datetime(trades["session"]), exit_date=pd.to_datetime(trades["session"])) \
        if len(trades) else trades
    s = compute_stats(full, tr)            #cagr, vol, sharpe, max_dd, win_rate, avg_win, avg_loss
    n_days = len(eq)
    years = n_days / 252
    s["days"] = n_days
    s["trades_per_day"] = len(trades) / n_days if n_days else 0.0
    s["pct_days_traded"] = trades["session"].nunique() / n_days if len(trades) else 0.0
    me = float(full.mean())
    s["turnover"] = float(2 * trades["notional"].sum() / me / years) if len(trades) else 0.0   # x equity / yr
    s["cost_drag"] = float(trades["costs"].sum() / me / years) if len(trades) else 0.0         # frac / yr
    s["total_return"] = float(eq.iloc[-1] / initial - 1)
    s["sharpe_daily_t"] = s["sharpe"] * np.sqrt(years)
    s["years_for_t2"] = (2 / s["sharpe"]) ** 2 if abs(s["sharpe"]) > 1e-9 else np.inf
    return s


def strategies(interval: str, lev: float):
    im = interval_minutes(interval)
    out = []
    if im <= 5:
        out.append(ORB())                   # ORB requires the 5-min first bar
    out.append(NoiseArea(interval_min=im, check_min=max(30, im), first_check_min=max(30, im)))
    out.append(GaoMomentum(interval_min=im, lev=lev))
    return out


def fmt_row(name, lev, s):
    return (f"| {name} | {lev}x | {s['days']} | {s['trades_per_day']:.2f} | {s['pct_days_traded']:.0%} | "
            f"{s['win_rate']:.0%} | {s['avg_win']:.0f} / {s['avg_loss']:.0f} | {s['total_return']:+.1%} | "
            f"{s['cagr']:+.1%} | {s['vol']:.1%} | {s['sharpe']:.2f} | {s['max_dd']:.1%} | "
            f"{s['turnover']:.0f}x | {s['cost_drag']:.1%} | {s['years_for_t2']:.1f} |")


HEADER = ("| Strategy | Lev cap | Days | Trades/day | % days traded | Win | Avg win / loss ($) | Total ret | "
          "CAGR | Vol | Sharpe | MaxDD | Turnover/yr | Cost drag/yr | Yrs for t=2 |\n"
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")


def run_all(bars: pd.DataFrame, interval: str, costs: Costs = Costs()):
    rows, curves = [], {}
    for lev in LEVERAGES:
        for strat in strategies(interval, lev):
            p = Params(leverage_cap=lev)
            eq, tr = run_backtest(bars, strat, p, costs)
            s = intraday_stats(eq, tr, p.initial_equity)
            rows.append((strat.name, lev, s))
            curves[f"{strat.name} {lev}x"] = eq
    return rows, curves


def write_report(ticker: str, interval: str, bars: pd.DataFrame, source: str, out_dir="results") -> Path:
    rows, curves = run_all(bars, interval)
    days = split_days(bars)
    first, last = days[0]["session"].iloc[0], days[-1]["session"].iloc[0]
    out = Path(out_dir); out.mkdir(exist_ok=True)
    pd.DataFrame(curves).to_csv(out / f"equity_intraday_{ticker}_{interval}.csv")
    lines = [f"# Intraday backtest: {ticker} {interval}", "",
             f"Data: {source}; {len(days)} sessions ({first} to {last}), {len(bars)} regular-session bars. "
             "Strategies need 14-15 past sessions of warm-up, so the traded sample is ~15 days shorter.", "",
             "Costs: $0.0035/share commission per side + 1 bp slippage per side (fills at next bar open; "
             "stops at stop or gapped open; stop before target intrabar). Daily loss limit -3 %. Flat at close.", "",
             HEADER] + [fmt_row(n, l, s) for n, l, s in rows] + ["",
             "**Yrs for t=2** = (2 / Sharpe)^2: years of data needed for the observed annualized Sharpe "
             "to reach t ~ 2 (iid daily returns). Sharpe/CAGR on a few months are dominated by noise: "
             f"a sample of {len(days)} sessions ({len(days)/252:.2f} yr) cannot distinguish any of these "
             "from zero unless |Sharpe| > {:.1f}.".format(2 / np.sqrt(max(len(days), 1) / 252)), "",
             "Notes:",
             "- A (ORB) needs 5-min bars; it is skipped on 1h. B on 1h checks hourly (adaptation, not the paper rule). "
             "C on 1h uses the 09:30-10:30 bar as the signal window (paper: prior close to 10:00).",
             "- Leverage cap: A sizes by 1 % risk then caps; B uses min(cap, 2 % / 14d vol); C runs at the cap.",
             "- Regulatory leverage (UNVERIFIED): ESMA/FCA retail CFD caps 20:1 on major indices; exchange-traded "
             "futures (MES/MNQ) are margin-based, not subject to the CFD cap. SPY/QQQ here are proxies for MES/MNQ; "
             "micro futures all-in ~ $0.5-0.62/side + 1 tick slippage, not modelled exactly.",
             "- No survivorship issue (index ETFs) but yfinance intraday bars are unadjusted and occasionally have gaps.",
             ]
    path = out / f"report_intraday_{ticker}_{interval}.md"
    path.write_text("\n".join(lines) + "\n")
    return path
