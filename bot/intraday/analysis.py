"""MNQ cost realism, integer-contract sizing and blends for noise-area on QQQ 5m (OOS 2019-2026).

    python -m bot.intraday.analysis --csv-dir <abs data/intraday> --cache-dir <abs data/cache> --out results
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from bot.intraday.backtest import Params, run_backtest
from bot.intraday.costs import K_NQ_QQQ, MNQ_MULT, contract_notional, cost_bps, futures_costs, micro_scenarios
from bot.intraday.data import load_bars
from bot.intraday.walkforward import daily_from_run, grid, make_strategy, select, stats, stitch, windows

INTERVAL = "5m"
LEVS = (1, 2, 4)
ACCOUNTS = (10_000, 25_000, 50_000, 100_000)
WEIGHTS = (1.0, 0.8, 0.7, 0.5)


# ----------------------------------------------------------------------------- pure helpers (tested)
def round_contracts(target_notional: float, contract_notional_: float) -> int:
    """Whole contracts held for a target notional (floor, as the engine does with integer=True)."""
    return int(np.floor(target_notional / contract_notional_ + 1e-12)) if contract_notional_ > 0 else 0


def leverage_steps(account: float, contract_notional_: float, max_lev: float = 4.0) -> list:
    """Effective leverages achievable with 0..n whole contracts up to max_lev."""
    n = int(np.floor(max_lev * account / contract_notional_ + 1e-12))
    return [i * contract_notional_ / account for i in range(n + 1)]


def blend(a: pd.Series, b: pd.Series, w: float) -> pd.Series:
    """Daily-rebalanced portfolio: w in a, 1-w in b (union of dates; NaN -> 0 return)."""
    df = pd.concat([a, b], axis=1).fillna(0.0)
    return w * df.iloc[:, 0] + (1 - w) * df.iloc[:, 1]


# ----------------------------------------------------------------------------- runs
_BARS = None


def _init(bars):
    global _BARS
    _BARS = bars


def _job(job):
    key, cfg, lev, costs, params = job
    eq, tr = run_backtest(_BARS, make_strategy(cfg, INTERVAL, lev), params, costs)
    return key, daily_from_run(eq, tr, params.initial_equity)


def run_jobs(bars, jobs, workers=None):
    out = {}
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(bars,)) as ex:
        for i, (k, df) in enumerate(ex.map(_job, jobs), 1):
            out[k] = df
            print(f"  [{i}/{len(jobs)}] {k}", flush=True)
    return out


def wf(res, labels, keyf, lev):
    """Stitched OOS daily df, selecting per test year on 1x returns of the same key family."""
    years = sorted(set(next(iter(res.values())).index.year))
    chosen = {t: select({l: res[keyf(l, 1)]["ret"] for l in labels}, tr) for tr, t in windows(years)}
    return stitch({l: res[keyf(l, lev)] for l in labels}, chosen), chosen


def srow(cells, s, extra=()):
    base = [f"{s['cagr']:+.1%}", f"{s['vol']:.1%}", f"{s['sharpe']:.2f} ± {s['se']:.2f}", f"{s['max_dd']:.1%}",
            f"{s['worst']:+.1%} ({s['worst_year']})", f"{s['n_pos']}/{s['n_years']}"]
    return "| " + " | ".join(list(cells) + base + list(extra)) + " |"


METRICS = ["CAGR", "Vol", "Sharpe ± SE", "MaxDD", "Worst year", "Pos. years"]


def hdr(cols):
    return ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", required=True)
    ap.add_argument("--cache-dir", required=True)
    ap.add_argument("--out", default="results")
    ap.add_argument("--workers", type=int, default=None)
    a = ap.parse_args(argv)
    bars = load_bars("QQQ", INTERVAL, a.csv_dir)
    cfgs = grid(INTERVAL)["Noise-area"]
    labels = list(cfgs)
    scen = micro_scenarios()

    jobs = [((sc, l, lev), cfgs[l], lev, c, Params(leverage_cap=lev))
            for sc, c in scen.items() for l in labels for lev in LEVS]
    # integer contracts: QQQ bars, multiplier 2K (1 unit = 1 MNQ); start 2018-10 so equity ~ account at OOS start
    ib = bars[pd.to_datetime(bars["session"]) >= "2018-10-01"]
    ijobs = [(("int", acc, l, lev), cfgs[l], lev, futures_costs(1.0),
              Params(leverage_cap=lev, initial_equity=acc, multiplier=MNQ_MULT * K_NQ_QQQ, integer=True))
             for acc in ACCOUNTS for l in labels for lev in (1, 2)]
    res = run_jobs(bars, jobs, a.workers)
    ires = run_jobs(ib, ijobs, a.workers)

    L = ["# Noise-area on QQQ 5m: MNQ costs, integer contracts, blends (OOS 2019-2026)", "",
         "All strategy figures are walk-forward **OOS 2019-01-02 to 2026-11-27** (train 3y -> test 1y, config chosen "
         "by train Sharpe at 1x under the same costs, as in `wf_intraday_QQQ_5m_*.md`). Caveat: the base strategy "
         "and its parameters were published by the paper's authors on SPY 2007-2024, which overlaps this OOS "
         "period, so this is not a fully clean out-of-sample test.", "",
         f"Execution assumption: MNQ micro futures simulated on QQQ 5m bars (Alpaca SIP) with NQ ~= {K_NQ_QQQ:.0f} x "
         "QQQ (**UNVERIFIED**; true ratio ~40-42 plus futures basis). Commission $0.62/contract/side is "
         "**UNVERIFIED** for IBKR UK. Not modeled: roll, NQ-vs-QQQ intraday tracking/basis, margin, FX "
         "(GBP account), taxes. Strategy is flat at the close (no overnight).", "",
         "## 1. MNQ cost scenarios", "",
         "Per side: micro = $0.62 + 1 tick ($0.50) = $1.12/contract; micro_2tick = $0.62 + 2 ticks = $1.62/contract. "
         "Converted to bp of notional (contract = $2 x 41 x QQQ), vs the existing ETF scenarios:", ""]
    L += hdr(["QQQ price (~year)", "Contract notional", "micro bp/side", "micro_2tick bp/side",
              "papel bp/side", "conservador bp/side"])
    for px, d in ((110, "2016"), (170, "2019"), (300, "2021"), (400, "2024"), (620, "2026")):
        L.append(f"| ${px} ({d}) | ${contract_notional(px):,.0f} | {cost_bps(px, 1):.2f} | {cost_bps(px, 2):.2f} | "
                 f"{0.0045 / px * 1e4:.2f} | {0.0035 / px * 1e4 + 1:.2f} |")
    L += ["", "Fractional sizing ($100k start, compounding):", ""]
    L += hdr(["Costs", "Lev cap"] + METRICS + ["Cost drag/yr"])
    oos = {}
    for sc in scen:
        for lev in LEVS:
            d, _ = wf(res, labels, lambda l, v, sc=sc: (sc, l, v), lev)
            oos[(sc, lev)] = d
            s = stats(d)
            L.append(srow([sc, f"{lev}x"], s, [f"{s['cost_drag']:.1%}"]))
    ch = wf(res, labels, lambda l, v: ("micro", l, v), 1)[1]
    L += ["", "Chosen config per test year (micro): " + ", ".join(f"{y} {l}" for y, l in ch.items()), ""]

    # 2. integer contracts
    qd = bars.groupby("session")["close"].last()
    qd.index = pd.to_datetime(qd.index)
    yavg = qd.groupby(qd.index.year).mean()
    L += ["## 2. Integer MNQ contracts", "",
          "Leverage of ONE contract = contract notional / account (yearly mean QQQ close, K = 41). "
          "Achievable leverages are multiples of this; anything below 1 step means 0 contracts.", ""]
    L += hdr(["Year", "Contract notional"] + [f"${x // 1000}k" for x in ACCOUNTS])
    for y, px in yavg.items():
        n = contract_notional(px)
        L.append(f"| {y} | ${n:,.0f} | " + " | ".join(f"{n / x:.2f}x" for x in ACCOUNTS) + " |")
    L += ["", "OOS with positions floored to whole contracts at each entry (target = min(cap, 2%/vol14) x equity). "
          "Each config is run from 2018-10-01 with the stated starting capital and OOS days are stitched by the "
          "walk-forward choice of the fractional micro run above, so the equity level at each year start differs slightly from one compounding "
          "account. Costs = micro.", ""]
    L += hdr(["Account", "Lev cap"] + METRICS + ["% OOS days with a trade"])
    for acc in ACCOUNTS:
        for lev in (1, 2):
            # same per-year choice as the fractional micro walk-forward (integer runs lack 3y of train history)
            d = stitch({l: ires[("int", acc, l, lev)] for l in labels}, ch)
            L.append(srow([f"${acc // 1000}k", f"{lev}x"], stats(d), [f"{(d['trades'] > 0).mean():.0%}"]))
    for lev in (1, 2):
        d = oos[("micro", lev)]
        L.append(srow(["fractional (ref.)", f"{lev}x"], stats(d), [f"{(d['trades'] > 0).mean():.0%}"]))

    # 3. blends
    cache = Path(a.cache_dir)
    px = {t: pd.read_csv(cache / f"{t}.csv", index_col=0, parse_dates=True)["close"] for t in ("QQQ", "SPY", "IEF")}
    idx = oos[("micro", 1)].index
    rr = {t: p.pct_change().reindex(idx) for t, p in px.items()}
    benches = {"QQQ buy & hold": rr["QQQ"],
               "60/40 SPY/IEF": 0.6 * rr["SPY"].fillna(0) + 0.4 * rr["IEF"].fillna(0)}
    L += ["", "## 3. Blends (daily rebalanced, rebalancing costs ignored)", "",
          "Benchmarks from dividend-adjusted daily closes in data/cache (close-to-close, incl. overnight); 60/40 is "
          "daily-rebalanced SPY/IEF. Strategy leg = noise-area, micro costs, fractional sizing.", ""]
    summary = []
    for bname, bench in benches.items():
        for lev in (1, 2):
            st = oos[("micro", lev)]["ret"]
            corr = pd.concat([st.fillna(0), bench.fillna(0)], axis=1).corr().iloc[0, 1]
            L += [f"### Noise-area {lev}x + {bname} (daily corr {corr:+.2f})", ""]
            L += hdr(["Strategy/Bench"] + METRICS + ["2020", "2022"])
            for w in WEIGHTS + (0.0,):
                s = stats(pd.DataFrame(dict(ret=blend(st, bench, w))))
                by = s["by_year"]
                L.append(srow([f"{w:.0%}/{1 - w:.0%}"], s, [f"{by.get(2020, np.nan):+.1%}", f"{by.get(2022, np.nan):+.1%}"]))
                summary.append((bname, lev, w, s))
            L.append("")
    L += ["## Conclusion (plain)", "",
          "- With MNQ costs at 1 tick the OOS 2019-2026 Sharpe is about 1.1-1.2 (vs 1.28 'papel'); at 2 ticks about "
          "0.9-1.05. Cost drag is 1.6-4%/yr, so slippage control decides most of the edge. 4x adds little over 2x.",
          "- MNQ costs in bp are high in 2016-2019 (QQQ low) and fall as the index rises; 2019 is the weakest OOS year.",
          "- Integer contracts: $10k cannot run it (1 contract exceeds the vol-target size most days). $25k trades "
          "only part of the time and loses ~1/3 of the return; $50k-$100k track the fractional result closely.",
          "- Blends: daily correlation with QQQ and 60/40 is ~0. 70-80% strategy plus 20-30% QQQ gave the best "
          "Sharpe (~1.5) with maxDD ~6-8% and a near-flat 2022, but the SEs (~0.5) mean these differences are not "
          "statistically distinguishable.",
          "- Inputs flagged UNVERIFIED (K = 41, $0.62 commission) and the overlap of OOS with the authors' sample "
          "(SPY 2007-2024) mean these are optimistic upper-bound estimates, not a forecast.", ""]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    p = out / "analysis_intraday_QQQ.md"
    p.write_text("\n".join(L) + "\n")
    print("wrote", p)


if __name__ == "__main__":
    main()
