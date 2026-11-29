"""Owner: branch validation-dashboard. Phase 2 validation: benchmarks, walk-forward, robustness."""
import argparse
import dataclasses
import itertools
import os

import numpy as np
import pandas as pd

from bot import backtest, config
from bot.config import Params
from bot.contracts import TRADE_COLS
from bot.metrics import compute_stats, max_drawdown

DEFAULT_GRID = {"stop_k": [1.5, 3.0], "tp1_k": [2.0, 100.0], "max_per_asset": [0.10, 0.25]}  # 8 combos
# Lite: stop_k and trail_k move together (tuple key = zipped fields), 6 combos
LITE_GRID = {("stop_k", "trail_k"): [(2.0, 2.0), (3.0, 3.0), (4.0, 4.0)], "trend_window": [1, 3]}
SENS_FIELDS = {"mark3": ["cmf_min", "adx_min", "stop_k", "tp1_k", "ema_slow", "trend_window"],
               "lite": ["stop_k", "trend_window", "ema_slow", "adx_min", "max_per_asset"]}


PERIOD_FIELDS = {"ema_fast", "ema_mid", "ema_slow", "adx_period", "cmf_period", "rsi_period", "atr_period",
                 "hl_window", "adtv_window"}


def ib_tickers():
    """config.TICKERS the live IB broker can trade in UCITS mode (UCITS_MAP entry not None)."""
    from bot.live.broker import UCITS_MAP
    return [t for t in config.TICKERS if UCITS_MAP.get(t) is not None]


def mark3_oos_row(path="results/report.md"):
    """The 'oos_strategy ...' table row (with header) from the Mark 3 report, or None."""
    try:
        lines = open(path).read().splitlines()
    except OSError:
        return None
    for i, ln in enumerate(lines):
        if ln.startswith("oos_strategy") and i:
            return lines[i - 1] + "\n" + ln
    return None


def _closes(frames):
    return pd.DataFrame({t: f["close"] for t, f in frames.items()}).sort_index()


def benchmarks(frames, start=None, end=None, capital=config.INITIAL_CAPITAL) -> dict:
    """Equal-weight buy&hold and 12m time-series momentum, monthly rebalance, close prices only.
    Charged COST_PER_SIDE (by asset class) on rebalance turnover: cost * sum|delta weight|."""
    full = _closes(frames).ffill()   # union calendar: ETFs carry Friday close over weekends
    rets = full.pct_change(fill_method=None).loc[start:end]
    sigs = {"buy_hold": full.shift(1).notna(), "tsmom": full.pct_change(252, fill_method=None).shift(1) > 0}
    first = ~pd.Series(rets.index.to_period("M"), index=rets.index).duplicated().to_numpy()
    out = {}
    for name, sig in sigs.items():
        sig = sig.loc[rets.index]
        w = sig.astype(float).where(np.repeat(first[:, None], sig.shape[1], axis=1)).ffill().fillna(0.0)
        w = w.div(w.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
        # ponytail: target weights held within the month (daily rebalance to target), not drifting
        port = (w * rets.fillna(0.0)).sum(axis=1)
        cost = pd.Series({t: config.COST_PER_SIDE.get(config.META.get(t, {}).get("asset_class"),
                                                      config.COST_PER_SIDE["default"]) for t in w.columns})
        if len(port):
            port.iloc[0] = 0.0
        port -= (w.diff().fillna(w).abs() * cost).sum(axis=1)   # w only changes at month starts; day 0 = initial buy
        out[name] = capital * (1 + port).cumprod()
    return out


def _grid(grid):
    out = []
    for v in itertools.product(*grid.values()):
        d = {}
        for k, x in zip(grid, v):
            d.update(zip(k, x) if isinstance(k, tuple) else [(k, x)])
        out.append(d)
    return out


def _day(ts):
    return str(ts.date())


def walk_forward(frames, p: Params, grid=None, train_years=4, test_years=1, objective="sharpe",
                 capital=config.INITIAL_CAPITAL):
    """Rolling train/test. Returns (oos_equity, oos_trades, chosen) with chosen = [(test_start, params dict)]."""
    grid = DEFAULT_GRID if grid is None else grid
    idx = _closes(frames).index
    t0, last = idx[0], idx[-1]
    rets, trades, chosen, gross = [], [], [], []
    while True:
        tr_end = t0 + pd.DateOffset(years=train_years)
        te_end = tr_end + pd.DateOffset(years=test_years)
        if tr_end >= last:
            break
        best, best_score = None, -np.inf
        for combo in _grid(grid):
            r = backtest.run_backtest(frames, dataclasses.replace(p, **combo), _day(t0), _day(tr_end - pd.Timedelta(days=1)))
            score = compute_stats(r.equity, r.trades)[objective]
            if best is None or score > best_score:
                best, best_score = combo, score
        res = backtest.run_backtest(frames, dataclasses.replace(p, **best), _day(tr_end), _day(te_end - pd.Timedelta(days=1)))
        ret = res.equity.pct_change().fillna(0.0)
        g = res.equity.attrs.get("gross_exposure")
        if g is not None:
            gross.append(g)
        ret.attrs = {}   # pd.concat compares attrs; Series-valued attrs raise
        rets.append(ret)
        trades.append(res.trades)
        chosen.append((_day(tr_end), best))
        t0 = t0 + pd.DateOffset(years=test_years)
    if not rets:
        return pd.Series(dtype=float), pd.DataFrame(columns=TRADE_COLS), chosen
    r = pd.concat(rets)
    r = r[~r.index.duplicated()]
    eq = capital * (1 + r).cumprod()
    if gross:
        g = pd.concat(gross)
        eq.attrs["gross_exposure"] = g[~g.index.duplicated()]
    return eq, pd.concat(trades, ignore_index=True), chosen


def sensitivity(frames, p: Params, fields, pct=0.2, start=None, end=None, raw=None, pairs=None) -> pd.DataFrame:
    """Stats for base params and each numeric field moved by -pct / +pct (ints rounded, min 1).
    pairs = {field: [other fields scaled by the same factor]}. Period fields recompute indicators
    from `raw` (price frames without indicators); without raw they would be a no-op, so raise."""
    from bot.indicators import add_indicators
    pairs = pairs or {}
    variants = [("base", 0.0, p)]
    for f in fields:
        for m in (-pct, pct):
            ch = {}
            for g in [f, *pairs.get(f, [])]:
                v = getattr(p, g)
                ch[g] = max(1, round(v * (1 + m))) if isinstance(v, int) else v * (1 + m)
            variants.append((f, m, dataclasses.replace(p, **ch)))
    rows = []
    for f, m, q in variants:
        fr = frames
        if f in PERIOD_FIELDS and m:
            if raw is None:
                raise ValueError(f"sensitivity on {f} needs raw frames")
            fr = {t: add_indicators(df, q) for t, df in raw.items()}
        r = backtest.run_backtest(fr, q, start, end)
        rows.append({"field": f, "change": m, **compute_stats(r.equity, r.trades)})
    return pd.DataFrame(rows)


def monte_carlo(trades, capital, n=1000, seed=0) -> dict:
    """Percentiles (5/50/95) of max_dd and final equity, bootstrapping trade returns WITH replacement
    and compounding. Trade return = pnl / equity just before it, replaying trades in exit order."""
    pnl = trades["pnl"].astype(float).to_numpy() if len(trades) else np.zeros(1)
    if len(trades) and "exit_date" in trades:
        pnl = pnl[np.argsort(pd.to_datetime(trades["exit_date"]).to_numpy(), kind="stable")]
    before = capital + np.concatenate([[0.0], np.cumsum(pnl)[:-1]])
    r = pnl / np.where(before > 0, before, np.nan)
    r = np.nan_to_num(r, nan=-1.0)
    rng = np.random.default_rng(seed)
    dds, finals = np.empty(n), np.empty(n)
    for i in range(n):
        eq = capital * np.concatenate([[1.0], np.cumprod(1 + rng.choice(r, len(r)))])
        dds[i] = max_drawdown(pd.Series(eq))
        finals[i] = eq[-1]
    q = [5, 50, 95]
    return {"max_dd": {k: float(v) for k, v in zip(q, np.percentile(dds, q))},
            "final": {k: float(v) for k, v in zip(q, np.percentile(finals, q))}}


def stress_costs(frames, p: Params, mult=2, start=None, end=None):
    saved = dict(config.COST_PER_SIDE)
    try:
        for k in saved:
            config.COST_PER_SIDE[k] = saved[k] * mult   # mutate in place: backtest may hold a reference
        return backtest.run_backtest(frames, p, start, end)
    finally:
        config.COST_PER_SIDE.update(saved)


def _table(stats: dict) -> str:
    return "```\n" + pd.DataFrame(stats).T.round(3).to_string() + "\n```"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="skip walk-forward and sensitivity")
    ap.add_argument("--cache-dir", default="data/cache")
    ap.add_argument("--strategy", choices=["mark3", "lite"], default="mark3")
    ap.add_argument("--universe", choices=["all", "ib"], default="all",
                    help="ib = tickers tradable by the live IB broker in UCITS mode")
    a = ap.parse_args(argv)
    lite = a.strategy == "lite"
    sfx = ("_lite" if lite else "") + ("_ib" if a.universe == "ib" else "")
    tickers = ib_tickers() if a.universe == "ib" else config.TICKERS
    from bot.data import load_prices
    from bot.indicators import add_indicators
    p = config.LITE if lite else Params()
    raw = load_prices(tickers, config.START_DATE, cache_dir=a.cache_dir)
    frames = {t: add_indicators(df, p) for t, df in raw.items()}
    os.makedirs("results", exist_ok=True)
    full = backtest.run_backtest(frames, p)
    eq = pd.DataFrame({"strategy": full.equity})
    stats = {"strategy": compute_stats(full.equity, full.trades)}
    for k, v in benchmarks(frames, _day(full.equity.index[0]), _day(full.equity.index[-1])).items():
        stats[k] = compute_stats(v, None)
        eq[k] = v
    stress = stress_costs(frames, p)
    stats["costs_x2"] = compute_stats(stress.equity, stress.trades)
    mc = monte_carlo(full.trades, config.INITIAL_CAPITAL)
    rp = dataclasses.replace
    noTP = rp(p, tp1_k=1e6, stop_k=3.0)
    variants = {"a_defaults": full,
                "b_no_overnight": backtest.run_backtest(frames, rp(p, overnight_rule=False)),
                "c_noTP_stop3": backtest.run_backtest(frames, noTP),
                "d_c+wider_caps": backtest.run_backtest(frames, rp(noTP, max_per_asset=0.25, max_per_sector=0.4,
                                                                   max_per_region=0.6)),
                "e_market_entry": backtest.run_backtest(frames, rp(p, k_strong=0.0, k_mid=0.0, k_weak=0.0))}
    vstats = {k: compute_stats(r.equity, r.trades) for k, r in variants.items()}
    vstats.update({k: stats[k] for k in ("buy_hold", "tsmom")})
    head = ["# Validation report" + (" — Lite" if lite else ""), "",
            f"Universe: {a.universe} ({len(frames)} tickers: {', '.join(sorted(frames))}). "
            "Benchmarks use the same universe and pay COST_PER_SIDE on monthly rebalance turnover.", ""]
    row = mark3_oos_row() if lite else None
    if row:
        head += ["Strategy: Lite (config.LITE). For comparison, Mark 3 walk-forward OOS (results/report.md):", "",
                 "```", row, "```", ""]
    lines = [*head, "## Full sample", "", _table(stats), "",
             "## Monte Carlo (trade returns bootstrapped w/ replacement, compounded, n=1000, percentiles 5/50/95)", "",
             f"- max_dd: {mc['max_dd']}", f"- final equity: {mc['final']}", "",
             "## Variants (full sample)", "", _table(vstats), "",
             "Note: variants chosen in-sample are NOT validated; only walk-forward OOS results count.", ""]
    checks = {}
    if not a.quick:
        oos_eq, oos_tr, chosen = walk_forward(frames, p, LITE_GRID if lite else None)
        oos = {"oos_strategy": compute_stats(oos_eq, oos_tr)}
        if len(oos_eq):
            for k, v in benchmarks(frames, _day(oos_eq.index[0]), _day(oos_eq.index[-1])).items():
                oos["oos_" + k] = compute_stats(v, None)
        sens = sensitivity(frames, p, SENS_FIELDS[a.strategy], raw=raw,
                           pairs={"stop_k": ["trail_k"]} if lite else None)
        s = oos["oos_strategy"]
        base = sens["sharpe"].iloc[0]
        checks = {
            "OOS Sharpe >= 0.8": s["sharpe"] >= 0.8,
            ">= 200 OOS trades": s["n_trades"] >= 200,
            "Beats buy&hold OOS (Sharpe)": s["sharpe"] > oos.get("oos_buy_hold", {}).get("sharpe", np.inf),
            "Beats TSMOM OOS (Sharpe)": s["sharpe"] > oos.get("oos_tsmom", {}).get("sharpe", np.inf),
            "Stable under ±20% (every Sharpe > 0 and >= 50% of base)":
                bool((sens["sharpe"] > 0).all() and (sens["sharpe"] >= 0.5 * base).all()),
        }
        eq["oos_strategy"] = oos_eq
        lines += ["## Walk-forward OOS", "", _table(oos), "", "Chosen params per test window:", "",
                  *[f"- {d}: {c}" for d, c in chosen], "", "## Sensitivity (±20%)", "",
                  "```", sens.round(3).to_string(), "```", ""]
    lines += ["## Phase 1-2 criteria", ""]
    lines += [f"- {'PASS' if ok else 'FAIL'}: {k}" for k, ok in checks.items()] or ["- skipped (--quick)"]
    with open(f"results/report{sfx}.md", "w") as fh:
        fh.write("\n".join(lines) + "\n")
    eq.to_csv(f"results/equity{sfx}.csv", index_label="date")
    full.trades.to_csv(f"results/trades{sfx}.csv", index=False)
    print("\n".join(lines))


if __name__ == "__main__":
    main()
