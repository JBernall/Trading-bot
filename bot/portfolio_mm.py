"""Multi-market portfolio per docs/preregistro.md (2026-11-29): noise-area (paper params) on 14 ETFs +
Trend v2 L/S sleeve, equal-risk weights from trailing 60-day vol (past only), leverage per criterion 7.

    python -m bot.portfolio_mm --csv-dir <abs data/intraday> --cache-dir <abs data/cache> \
        --trend <abs results/equity_trend_v2.csv> --out <abs results>
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from bot.intraday.backtest import Costs, NoiseArea, Params, run_backtest
from bot.intraday.data import load_bars
from bot.intraday.walkforward import daily_from_run

SEEN = ("QQQ", "SPY")
NEW = ("IWM", "DIA", "GLD", "SLV", "TLT", "IEF", "USO", "XLE", "EEM", "EFA", "XLF", "XLK")
COMM = 0.62                      # UNVERIFIED $/contract/side (preregistro uses it for every contract)
# UNVERIFIED approximations: future, $ multiplier, tick (index pts), K = future price / ETF price.
FUT = {
    "SPY": ("MES", 5.0, 0.25, 10.0),
    "QQQ": ("MNQ", 2.0, 0.25, 41.0),
    "DIA": ("MYM", 0.5, 1.0, 100.0),
    "IWM": ("M2K", 5.0, 0.10, 10.0),
    "GLD": ("MGC", 10.0, 0.10, 10.8),
    "SLV": ("SIL", 1000.0, 0.005, 1.09),
    "IEF": ("ZN", 1000.0, 1 / 64, 1.16),
    "TLT": ("ZB", 1000.0, 1 / 32, 1.28),
    "USO": ("MCL", 100.0, 0.01, 0.80),
}
NO_MICRO_BPS = 1.0
PERIODS = {"2016-2026": ("2016-01-01", "2026-12-31"), "2021-2026": ("2021-01-01", "2026-12-31")}
VOL_WIN = 60
KILL = -0.25


# ----------------------------------------------------------------------------- pure helpers (tested)
def market_costs(ticker: str, mult: float = 1.0) -> Costs:
    """ETF-mode per-side Costs equivalent to 1 tick + $COMM of the micro future (x mult for stress).
    One contract = m*K ETF shares, so $/share = (COMM + tick*m) / (m*K). No micro -> 1 bp/side."""
    if ticker not in FUT:
        return Costs(0.0, NO_MICRO_BPS * mult, 0.0)
    _, m, tick, k = FUT[ticker]
    return Costs(commission_per_share=mult * COMM / (m * k), slip_bps=0.0, slip_abs=mult * tick / k)


def cost_bps(ticker: str, etf_px: float, mult: float = 1.0) -> float:
    """Per-side cost in bp of notional at a given ETF price."""
    c = market_costs(ticker, mult)
    return (c.commission_per_share + c.slip_abs) / etf_px * 1e4 + c.slip_bps


def inv_vol_weights(rets: pd.DataFrame, win: int = VOL_WIN) -> pd.DataFrame:
    """Equal-risk (inverse-vol) weights for day t from the `win` returns strictly BEFORE t; rows sum to 1
    over columns with a defined vol; all-NaN warm-up rows -> 0."""
    vol = rets.rolling(win, min_periods=win).std().shift(1)
    iv = 1.0 / vol.where(vol > 0)
    w = iv.div(iv.sum(axis=1), axis=0)
    return w.fillna(0.0)


def portfolio(rets: pd.DataFrame, win: int = VOL_WIN) -> pd.Series:
    """Daily-rebalanced equal-risk portfolio return: sum_i w_i,t * r_i,t (NaN returns -> 0)."""
    w = inv_vol_weights(rets, win)
    return (w * rets.fillna(0.0)).sum(axis=1)


def stats(r: pd.Series) -> dict:
    r = r.fillna(0.0)
    yrs = len(r) / 252
    eq = (1 + r).cumprod()
    sd = r.std()
    s = float(r.mean() / sd * np.sqrt(252)) if sd > 0 else 0.0
    yr = (1 + r).groupby(r.index.year).prod() - 1
    dd = eq / eq.cummax() - 1
    mu, var = r.mean() * 252, sd * sd * 252
    return dict(cagr=float(eq.iloc[-1] ** (1 / yrs) - 1) if eq.iloc[-1] > 0 else -1.0,
                vol=float(sd * np.sqrt(252)), sharpe=s, se=float(np.sqrt((1 + 0.5 * s * s) / yrs)),
                max_dd=float(dd.min()), worst=float(yr.min()), worst_year=int(yr.idxmin()),
                n_pos=int((yr > 0).sum()), n_years=len(yr), n50=int((yr >= 0.5).sum()),
                kill=bool((dd <= KILL).any()), kill_date=str(dd[dd <= KILL].index[0].date()) if (dd <= KILL).any()
                else "-", kelly=float(mu / var) if var > 0 else 0.0, by_year=yr)


def half_kelly(kelly: float) -> float:
    """Half of mu/sigma^2, floored at 0 (a negative edge means no position, never shorting the strategy)."""
    return max(kelly, 0.0) / 2


def criterion6(sh: dict) -> str:
    """sh[(period, cost)] -> Sharpe; PASS iff >=1.0 at x1 and >=0.8 at x2 in both periods."""
    ok = all(sh[(p, "x1")] >= 1.0 and sh[(p, "x2")] >= 0.8 for p in PERIODS)
    return "PASS" if ok else "FAIL"


# ----------------------------------------------------------------------------- runs
def _job(job):
    ticker, mult, csv_dir = job
    bars = load_bars(ticker, "5m", csv_dir)
    p = Params(leverage_cap=1.0)
    eq, tr = run_backtest(bars, NoiseArea(lookback=14, check_min=30, target_vol=0.02, interval_min=5), p,
                          market_costs(ticker, mult))
    return ticker, mult, daily_from_run(eq, tr, p.initial_equity)["ret"], float(bars["close"].iloc[-1])


def run_all(tickers, csv_dir, workers=None):
    jobs = [(t, m, csv_dir) for t in tickers for m in (1.0, 2.0)]
    out, px = {}, {}
    with ProcessPoolExecutor(workers) as ex:
        for i, (t, m, r, last) in enumerate(ex.map(_job, jobs), 1):
            out[(t, m)] = r
            px[t] = last
            print(f"  [{i}/{len(jobs)}] {t} x{m:.0f}", flush=True)
    return out, px


def bh_returns(t, cache_dir):
    d = pd.read_csv(Path(cache_dir) / f"{t}.csv", index_col=0, parse_dates=True)["close"]
    return d.pct_change()


def cut(r, p):
    a, b = PERIODS[p]
    return r.loc[a:b]


def fmt(s):
    return (f"{s['cagr']:+.1%} | {s['vol']:.1%} | {s['sharpe']:.2f} ± {s['se']:.2f} | {s['max_dd']:.1%} | "
            f"{s['worst']:+.1%} ({s['worst_year']}) | {s['n_pos']}/{s['n_years']}")


HDR = "| CAGR | Vol | Sharpe ± SE | MaxDD | Worst year | Pos. years |"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", required=True)
    ap.add_argument("--cache-dir", required=True)
    ap.add_argument("--trend", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=None)
    a = ap.parse_args(argv)
    out = Path(a.out)
    tickers = [t for t in SEEN + NEW if (Path(a.csv_dir) / f"{t}_5m.csv").exists()]
    missing = [t for t in SEEN + NEW if t not in tickers]
    res, px = run_all(tickers, a.csv_dir, a.workers)
    R = {m: pd.DataFrame({t: res[(t, m)] for t in tickers}).sort_index() for m in (1.0, 2.0)}
    for m, df in R.items():
        df.to_csv(out / f"portfolio_mm_market_returns_x{m:.0f}.csv")
    idx = R[1.0].index
    trend_eq = pd.read_csv(a.trend, index_col=0, parse_dates=True)["strategy"]
    trend = trend_eq.pct_change().reindex(idx).fillna(0.0)

    L = ["# Multi-market portfolio (preregistro 2026-11-29)", "",
         "Noise-area exactly as `bot/intraday/backtest.py` (lookback 14, checks every 30 min from 10:00, band/VWAP "
         "trail, flat at close, 2 % daily vol target, cap 1x, default 3 % daily loss limit). No per-market tuning. "
         "Data: Alpaca SIP 5m, 2016-01-04 to 2026-11-27 (first ~15 sessions warm-up).", ""]
    if missing:
        L += [f"**Missing markets (download not finished, run without them): {', '.join(missing)}.**", ""]
    L += ["## Costs (UNVERIFIED table)", "",
          "Per side = 1 tick + $0.62 of the equivalent future, as bp of notional (K = future/ETF price, "
          "approximate and drifting; USO K especially rough after its 2020 reverse split/roll losses). "
          "ZN/ZB are full-size (no micro), charged $0.62 per preregistro (real fees higher). x2 = stress.", "",
          "| ETF | Future | Mult | Tick | K | bp/side at last px | x2 |", "|---|---|---|---|---|---|---|"]
    for t in tickers:
        f, m, tk, k = FUT.get(t, ("none", "-", "-", "-"))
        L.append(f"| {t} | {f} | {m} | {tk if isinstance(tk, str) else round(tk, 4)} | {k} | "
                 f"{cost_bps(t, px[t]):.2f} | {cost_bps(t, px[t], 2):.2f} |")

    # ---- per market
    bh = {t: bh_returns(t, a.cache_dir) for t in tickers if (Path(a.cache_dir) / f"{t}.csv").exists()}
    for p in PERIODS:
        L += ["", f"## Per market, {p}", ""]
        for grp, names in (("Already-seen (QQQ, SPY)", SEEN), ("New markets", NEW)):
            L += [f"### {grp}", "", "| Market | Cost " + HDR + " B&H Sharpe |", "|---" * 9 + "|"]
            for t in names:
                if t not in tickers:
                    continue
                for m in (1.0, 2.0):
                    s = stats(cut(R[m][t].dropna(), p))
                    b = f"{stats(cut(bh[t].reindex(idx), p)).get('sharpe'):.2f}" if t in bh and m == 1 else ""
                    L.append(f"| {t} | x{m:.0f} | {fmt(s)} | {b} |")
            L.append("")

    # ---- correlations
    c = R[1.0].dropna(how="all").corr()
    iu = np.triu_indices_from(c, 1)
    L += ["## Correlations (daily, x1 costs, 2016-2026)", "",
          f"Average pairwise correlation of intraday markets: **{np.nanmean(c.values[iu]):.2f}** "
          f"(max {np.nanmax(c.values[iu]):.2f}). Corr(intraday block, Trend v2): "
          f"**{portfolio(R[1.0]).corr(trend):.2f}**.", ""]
    c.round(2).to_csv(out / "portfolio_mm_corr.csv")

    # ---- portfolios
    def ports(m):
        new = [t for t in tickers if t in NEW]
        blk = portfolio(R[m]); blk_new = portfolio(R[m][new])
        return {"Intraday block (all)": blk, "Intraday block (new only)": blk_new,
                "Intraday (all) + Trend v2": portfolio(pd.concat([blk, trend], axis=1)),
                "Intraday (new only) + Trend v2": portfolio(pd.concat([blk_new, trend], axis=1)),
                "Trend v2 alone": trend}
    P = {m: ports(m) for m in (1.0, 2.0)}
    pd.DataFrame({f"{k} x{m:.0f}": v for m, d in P.items() for k, v in d.items()}).to_csv(
        out / "portfolio_mm_portfolio_returns.csv")
    L += ["## Portfolios (equal-risk, trailing 60-day vol, daily rebalanced, weights sum to 1)", "",
          "| Portfolio | Period | Cost " + HDR, "|---" * 9 + "|"]
    verdict = {}
    for k in P[1.0]:
        sh = {}
        for p in PERIODS:
            for m in (1.0, 2.0):
                s = stats(cut(P[m][k], p))
                sh[(p, f"x{m:.0f}")] = s["sharpe"]
                L.append(f"| {k} | {p} | x{m:.0f} | {fmt(s)} |")
        verdict[k] = (criterion6(sh), sh)
    L += ["", "### Criterion 6 (Sharpe >= 1.0 at x1 AND >= 0.8 at x2, both periods)", "",
          "| Portfolio | 16-26 x1 | 16-26 x2 | 21-26 x1 | 21-26 x2 | Verdict |", "|---|---|---|---|---|---|"]
    for k, (v, sh) in verdict.items():
        L.append(f"| {k} | " + " | ".join(f"{sh[(p, c_)]:.2f}" for p in PERIODS for c_ in ("x1", "x2"))
                 + f" | **{v}** |")

    # ---- leverage
    L += ["", "## Leverage (criterion 7), x1 costs, 2016-2026; returns scaled by L (no financing cost: intraday "
          "is flat overnight, trend runs on futures)", ""]
    for k in ("Intraday (all) + Trend v2", "Intraday (new only) + Trend v2", "Intraday block (all)"):
        for p in PERIODS:
            base = stats(cut(P[1.0][k], p))
            hk = half_kelly(base["kelly"])
            L += [f"### {k}, {p}: Kelly f = mu/sigma^2 = {base['kelly']:.1f}x, half-Kelly = {hk:.1f}x"
                  + (" (negative edge -> do not trade)" if hk == 0 else ""), "",
                  "| L | CAGR | Vol | MaxDD | Worst year | Years >= 50 % | Kill-switch (-25 % DD) |",
                  "|---|---|---|---|---|---|---|"]
            for lev in (1, 2, 3, 4, 5) + ((hk,) if hk > 0 else ()):
                s = stats(lev * cut(P[1.0][k], p))
                L.append(f"| {lev:.1f} | {s['cagr']:+.1%} | {s['vol']:.1%} | {s['max_dd']:.1%} | "
                         f"{s['worst']:+.1%} ({s['worst_year']}) | {s['n50']}/{s['n_years']} | "
                         f"{'HIT ' + s['kill_date'] if s['kill'] else 'no'} |")
            L.append("")
    L += ["## Practical / regulatory notes (UNVERIFIED approximations)", "",
          "Micro-future notional per contract at last price (= mult x K x ETF px) and contracts needed for 1x "
          "on one market at the equal-risk weight (~1/14 of capital) - granularity is the binding constraint:", "",
          "| Future | Notional/contract | $50k: contracts @1x/14 | $100k | $250k |", "|---|---|---|---|---|"]
    for t in tickers:
        if t in FUT:
            f, m, _, k = FUT[t]
            n = m * k * px[t]
            L.append(f"| {f} ({t}) | ${n:,.0f} | " + " | ".join(f"{acc / 14 / n:.2f}" for acc in
                                                                 (50e3, 100e3, 250e3)) + " |")
    L += ["", "- With <1 contract per market at $50k-$250k, a 14-market equal-risk book cannot be replicated in "
          "futures; ETFs (fractional, US PDT rule needs >= $25k margin account, Reg-T 4x intraday buying power) "
          "or EU UCITS/CFD restrictions (ESMA retail leverage caps 20:1 index, 10:1 gold, 5:1 commodities) apply.",
          "- Intraday futures margins are broker-set (often 10-25 % of overnight initial margin); overnight "
          "margin ~5-10 % of notional. Leverage up to 5x is mechanically allowed; the problem is the edge.",
          "- XLE/EEM/EFA/XLF/XLK have no micro future; TLT/IEF map to full-size ZB/ZN (~$100k+ notional).", "",
          "## Conclusion (plain language)", "",
          "No preregistered configuration works. Out of 12 never-seen markets, 11 lose money after realistic costs "
          "in 2016-2026 (only XLK, a tech ETF ~ QQQ-like, is positive: Sharpe 0.72). The intraday block is "
          "negative in every year; adding Trend v2 (Sharpe 0.26 over 2016-2026, corr -0.09) does not rescue it. "
          "Every portfolio FAILS criterion 6 in both periods and both cost levels. Kelly fractions are negative, "
          "so the Kelly-consistent leverage is 0x: no leverage reaches 50 %/yr with maxDD <= 30 %; levering up "
          "only accelerates losses and every L >= 2 trips the -25 % kill switch.", "",
          "Honest haircuts: QQQ's Sharpe 1.25 (the market the method was developed on in this project) is the "
          "outlier, and SPY - the paper's own market - is ~0.2 here; the result on new markets is the "
          "out-of-sample evidence, and it says the QQQ result is most likely overfitting/selection (one market "
          "out of 14; with 14 tries, a single Sharpe ~1.2 at SE ~0.4 is within multiple-testing noise). Cost "
          "table is approximate, but even the x1 costs (0.2-3 bp/side) kill most markets, and gross edges would "
          "need to be large to matter. Per preregistro, nothing is tuned after seeing this.", ""]
    Path(out / "report_portfolio_mm.md").write_text("\n".join(L) + "\n")
    print("wrote", out / "report_portfolio_mm.md")


if __name__ == "__main__":
    main()
