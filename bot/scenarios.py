"""Leverage scenarios: what leverage would a strategy need to approach a target CAGR, at what risk.

APPROXIMATION: constant leverage, rebalanced daily on the strategy's daily close-to-close returns,
minus financing on the borrowed (L-1) part. Real execution (intraday stops, margin calls, gaps,
widening spreads, financing changes) would be WORSE than these numbers, never better.

Regulatory context:
- ESMA/FCA retail CFD caps (config.LEVERAGE_CAPS): index 20x, commodity 10x, equity 5x, etc.
- IBKR UK retail cash/margin account on ETFs: at most ~2x (Reg-T style). UNVERIFIED - confirm with broker.
"""
from __future__ import annotations

import argparse
import os

import numpy as np
import pandas as pd

from bot import config
from bot.metrics import max_drawdown


def periods_per_year(idx) -> float:
    if isinstance(idx, pd.DatetimeIndex) and len(idx) > 1:
        years = max((idx[-1] - idx[0]).days / 365.25, 1e-9)
        return (len(idx) - 1) / years
    return 252.0


def lever(equity: pd.Series, L: float, financing=config.FINANCING_ANNUAL, cash_rate=0.0, exposure=1.0) -> pd.Series:
    """Daily-rebalanced constant leverage L: r_L = L*r - borrowed*financing/ppy, borrowed = max(0, L*exposure - 1).
    `exposure` = strategy's mean gross exposure (fraction of equity invested): only money actually borrowed
    pays interest. ponytail: mean exposure, not daily; upgrade = per-day gross exposure series.
    Equity floored at 0 (ruin is absorbing). cash_rate is earned on idle cash."""
    equity = equity.dropna()
    ppy = periods_per_year(equity.index)
    r = equity.pct_change().fillna(0.0)
    used = L * exposure
    carry = -(used - 1) * financing / ppy if used >= 1 else (1 - used) * cash_rate / ppy
    rl = L * r + carry
    rl.iloc[0] = 0.0
    growth = np.maximum(1 + rl.to_numpy(), 0.0)
    return pd.Series(equity.iloc[0] * np.cumprod(growth), index=equity.index, name=equity.name)


def _cagr(eq: pd.Series) -> float:
    if eq.iloc[-1] <= 0:
        return -1.0
    years = (len(eq) - 1) / periods_per_year(eq.index)
    return (eq.iloc[-1] / eq.iloc[0]) ** (1 / max(years, 1e-9)) - 1


def _row(eq: pd.Series, L: float, kill=config.MAX_DRAWDOWN_KILL) -> dict:
    ppy = periods_per_year(eq.index)
    r = eq.pct_change().dropna()
    w = int(round(ppy))
    roll = (eq / eq.shift(w) - 1).dropna()
    dd = eq / eq.cummax() - 1
    hit = dd[dd <= -kill]
    return {
        "L": L, "cagr": _cagr(eq), "vol": r.std() * np.sqrt(ppy),
        "sharpe": r.mean() / r.std() * np.sqrt(ppy) if r.std() > 0 else 0.0,
        "max_dd": max_drawdown(eq),
        "worst_12m": roll.min() if len(roll) else np.nan,
        "pct_12m_ge_50": (roll >= 0.5).mean() if len(roll) else np.nan,
        "ruin_50dd": bool((dd <= -0.5).any()),
        "kill25_date": str(hit.index[0])[:10] if len(hit) else "",
    }


def leverage_table(equity, levels=(1, 2, 3, 5, 8, 10), cap=None, **kw) -> pd.DataFrame:
    levels = [L for L in levels if cap is None or L <= cap]
    return pd.DataFrame([_row(lever(equity, L, **kw), L) for L in levels]).set_index("L")


def leverage_for_target(equity, target_cagr=0.5, max_L=30, step=0.1, **kw) -> dict:
    """Smallest L in [1, max_L] with CAGR >= target (None if unreachable) + the CAGR-maximising L."""
    grid = np.round(np.arange(1, max_L + step / 2, step), 4)
    cagrs = np.array([_cagr(lever(equity, L, **kw)) for L in grid])
    best = int(np.argmax(cagrs))
    ok = np.nonzero(cagrs >= target_cagr)[0]
    return {"L": float(grid[ok[0]]) if len(ok) else None,
            "max_cagr": float(cagrs[best]), "L_at_max": float(grid[best])}


def bootstrap(equity, L, n=2000, block=20, horizon=None, seed=0, kill=config.MAX_DRAWDOWN_KILL, **kw) -> dict:
    """Block-bootstrap 1-year paths of leveraged daily returns."""
    eq = lever(equity, L, **kw)
    r = eq.pct_change().dropna().to_numpy()
    h = horizon or int(round(periods_per_year(eq.index)))
    rng = np.random.default_rng(seed)
    nb = -(-h // block)
    starts = rng.integers(0, len(r) - block + 1, size=(n, nb))
    paths = r[(starts[..., None] + np.arange(block)).reshape(n, -1)[:, :h]]
    cum = np.cumprod(1 + paths, axis=1)
    dd = cum / np.maximum.accumulate(np.maximum(cum, 1.0), axis=1) - 1
    return {"p_year_ge_50": float((cum[:, -1] >= 1.5).mean()),
            "p_kill25": float((dd.min(axis=1) <= -kill).mean()),
            "median_year": float(np.median(cum[:, -1]) - 1)}


def load_equity(path, column=None) -> pd.Series:
    df = pd.read_csv(path, index_col=0, parse_dates=True)
    if column is None:
        column = next((c for c in ("oos_strategy", "strategy", "equity")
                       if c in df and df[c].notna().sum() > 1), df.columns[0])
    return df[column].dropna().rename(column)


def report(eq, label, levels=(1, 2, 3, 5, 8, 10), target=0.5, **kw):
    tab = leverage_table(eq, levels, **kw)
    tgt = leverage_for_target(eq, target, **kw)
    mc_L = tgt["L"] or tgt["L_at_max"]
    mc = bootstrap(eq, mc_L, **kw)
    fmt = tab.copy()
    for c in ("cagr", "vol", "max_dd", "worst_12m", "pct_12m_ge_50"):
        fmt[c] = (fmt[c] * 100).map("{:.1f}%".format)
    fmt["sharpe"] = fmt["sharpe"].map("{:.2f}".format)
    lines = [f"# Leverage scenarios: {label} ({eq.name}, {eq.index[0].date()} to {eq.index[-1].date()})", "",
             f"Financing {kw.get('financing', config.FINANCING_ANNUAL):.1%}/yr on borrowed part; daily rebalanced; "
             "approximation (real path with stops/margin calls/gaps is worse).", "",
             "| L | " + " | ".join(fmt.columns) + " |", "|---" * (len(fmt.columns) + 1) + "|",
             *[f"| {L} | " + " | ".join(map(str, row)) + " |" for L, row in fmt.iterrows()], "",
             f"Smallest L for CAGR >= {target:.0%}: {tgt['L']} | max achievable CAGR "
             f"{tgt['max_cagr']:.1%} at L={tgt['L_at_max']}",
             f"Bootstrap (2000 x 1y, block 20) at L={mc_L}: P(year >= 50%) = {mc['p_year_ge_50']:.1%}, "
             f"P(hit 25% kill switch) = {mc['p_kill25']:.1%}, median year {mc['median_year']:.1%}",
             "Caps: ESMA/FCA retail CFD index 20x, commodity 10x, equity 5x; IBKR UK ETF margin ~2x (UNVERIFIED)."]
    return "\n".join(lines), tab


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--equity", required=True)
    ap.add_argument("--label", default=None)
    ap.add_argument("--column", default=None)
    ap.add_argument("--target", type=float, default=0.5)
    ap.add_argument("--exposure", type=float, default=1.0, help="mean gross exposure of the strategy (e.g. 0.63)")
    ap.add_argument("--financing", type=float, default=config.FINANCING_ANNUAL, help="annual borrowing rate")
    a = ap.parse_args(argv)
    eq = load_equity(a.equity, a.column)
    label = a.label or os.path.splitext(os.path.basename(a.equity))[0]
    text, tab = report(eq, label, target=a.target, exposure=a.exposure, financing=a.financing)
    text += f"\nAssumptions: mean gross exposure {a.exposure:.2f}, borrowing rate {a.financing:.1%}/yr on borrowed amount only."
    os.makedirs("results", exist_ok=True)
    with open(f"results/scenarios_{label}.md", "w") as fh:
        fh.write(text + "\n")
    tab.to_csv(f"results/scenarios_{label}.csv")
    print(text)


if __name__ == "__main__":
    main()
