"""Walk-forward (rolling) out-of-sample evaluation of the intraday strategies.

Train 3 calendar years -> test the next year (tests 2019..last year in data). Per window, the config with the
best train Sharpe at 1x leverage (same cost scenario) is chosen and its test-year daily returns are stitched.

Each config is backtested ONCE over the full sample with the unchanged engine (`run_backtest`). This is
equivalent to re-running per window because every strategy is causal (start_day/on_bar see only past
sessions and today's completed bars), so the daily return of day d does not depend on anything after d.
Train selection only reads returns dated inside the train years (tested in tests/test_intraday_walkforward.py).

    python -m bot.intraday.walkforward --ticker QQQ --interval 5m --csv-dir <abs> [--costs papel|conservador]
"""
import argparse
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from bot.intraday.backtest import ORB, NoiseArea, GaoMomentum, Params, run_backtest, cost_scenarios
from bot.intraday.data import load_bars, interval_minutes, NY

LEVERAGES = (1, 2, 4)
TRAIN_YEARS = 3
FIRST_TEST = 2019


# ------------------------------------------------------------------------------------------- grid
def grid(interval: str) -> dict:
    """{family: {config_label: kwargs}}; kwargs consumed by make_strategy."""
    im = interval_minutes(interval)
    noise = {f"lb{lb}_chk{ck}": dict(kind="noise", lookback=lb, check_min=max(ck, im))
             for lb in (10, 14, 20) for ck in (30, 60)}
    orb = {"bar_extreme_10R": dict(kind="orb", stop_mode="bar_extreme", target_r=10),
           "atr10": dict(kind="orb", stop_mode="atr10")} if im <= 5 else {}
    fams = {"Noise-area": noise, "ORB": orb, "Gao": {"default": dict(kind="gao")}}
    return {k: v for k, v in fams.items() if v}


def make_strategy(cfg: dict, interval: str, lev: float):
    im = interval_minutes(interval)
    k = dict(cfg)
    kind = k.pop("kind")
    if kind == "noise":
        return NoiseArea(interval_min=im, first_check_min=max(30, im), **k)
    if kind == "orb":
        return ORB(interval_min=im, **k)
    return GaoMomentum(interval_min=im, lev=lev)        # Gao runs at the cap, as in report.py


# ------------------------------------------------------------------------------------------- windows
def windows(years, train=TRAIN_YEARS, first_test=FIRST_TEST):
    """[(train_years_tuple, test_year)] for every test year >= first_test with a full train window in data."""
    ys = sorted(set(int(y) for y in years))
    return [(tuple(range(t - train, t)), t) for t in ys
            if t >= first_test and all(y in ys for y in range(t - train, t))]


def sharpe(r: pd.Series) -> float:
    r = r.dropna()
    sd = r.std()
    return float(r.mean() / sd * np.sqrt(252)) if len(r) > 1 and sd > 1e-12 else -np.inf


def select(returns: dict, train_years) -> str:
    """Config label with the highest Sharpe on daily returns dated inside train_years only."""
    yrs = set(train_years)
    best, best_s = None, -np.inf
    for lab, r in returns.items():
        s = sharpe(r[r.index.year.isin(yrs)])
        if best is None or s > best_s:
            best, best_s = lab, s
    return best


def stitch(returns: dict, chosen: dict) -> pd.Series:
    """chosen = {test_year: label}; concat each chosen config's returns inside its test year."""
    parts = [returns[lab][returns[lab].index.year == y] for y, lab in sorted(chosen.items())]
    return pd.concat(parts).sort_index() if parts else pd.Series(dtype=float)


# ------------------------------------------------------------------------------------------- runs
def daily_from_run(eq: pd.Series, trades: pd.DataFrame, initial: float) -> pd.DataFrame:
    """Daily net return, trades count and cost fraction (costs / prior-day equity); warm-up days -> NaN."""
    prev = eq.shift(1).fillna(initial)
    ret = eq / prev - 1
    act = eq.attrs.get("active")
    if act is not None and len(act):
        ret[ret.index < act[0]] = np.nan
    n = pd.Series(0.0, index=eq.index)
    c = pd.Series(0.0, index=eq.index)
    if len(trades):
        g = trades.assign(session=pd.to_datetime(trades["session"])).groupby("session")
        n = n.add(g.size(), fill_value=0).reindex(eq.index)
        c = c.add(g["costs"].sum(), fill_value=0).reindex(eq.index)
    return pd.DataFrame(dict(ret=ret, trades=n, cost=c / prev))


_BARS = None


def _init(bars):
    global _BARS
    _BARS = bars


def _job(job):
    fam, lab, cfg, interval, lev, scen = job
    t = time.time()
    p = Params(leverage_cap=lev)
    eq, tr = run_backtest(_BARS, make_strategy(cfg, interval, lev), p, cost_scenarios()[scen])
    return (scen, fam, lab, lev), daily_from_run(eq, tr, p.initial_equity), time.time() - t


def run_grid(bars, interval, scenarios, workers=None):
    jobs = [(fam, lab, cfg, interval, lev, scen) for scen in scenarios
            for fam, cfgs in grid(interval).items() for lab, cfg in cfgs.items() for lev in LEVERAGES]
    out = {}
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(bars,)) as ex:
        for i, (key, df, dt) in enumerate(ex.map(_job, jobs), 1):
            out[key] = df
            print(f"  [{i}/{len(jobs)}] {key[0]} {key[1]} {key[2]} {key[3]}x  {dt:.0f}s", flush=True)
    return out


# ------------------------------------------------------------------------------------------- stats
def stats(daily: pd.DataFrame) -> dict:
    r = daily["ret"].fillna(0.0)
    n = len(r)
    yrs = n / 252
    eq = (1 + r).cumprod()
    s = sharpe(r) if n > 1 else 0.0
    s = 0.0 if not np.isfinite(s) else s
    yr = (1 + r).groupby(r.index.year).prod() - 1
    return dict(cagr=float(eq.iloc[-1] ** (1 / yrs) - 1) if n and eq.iloc[-1] > 0 else -1.0,
                vol=float(r.std() * np.sqrt(252)), sharpe=s, se=float(np.sqrt((1 + 0.5 * s * s) / yrs)),
                max_dd=float((eq / eq.cummax() - 1).min()), worst=float(yr.min()), worst_year=int(yr.idxmin()),
                pos=float((yr > 0).mean()), n_pos=int((yr > 0).sum()), n_years=len(yr),
                trades_yr=float(daily["trades"].sum() / yrs) if "trades" in daily else 0.0,
                cost_drag=float(daily["cost"].sum() / yrs) if "cost" in daily else 0.0, by_year=yr)


def benchmarks(bars: pd.DataFrame, idx: pd.DatetimeIndex) -> dict:
    g = bars.groupby("session")
    o, c = g["open"].first(), g["close"].last()
    o.index = c.index = pd.to_datetime(c.index)
    bh = (c / c.shift(1) - 1).reindex(idx)          # close-to-close incl. overnight
    io = (c / o - 1).reindex(idx)                   # long open -> close every day (null, no costs)
    z = pd.Series(0.0, index=idx)
    return {"Buy & hold (close-close)": pd.DataFrame(dict(ret=bh, trades=z, cost=z)),
            "Intraday-only buy (open-close)": pd.DataFrame(dict(ret=io, trades=z + 1, cost=z))}


def passes(s_papel: dict | None, s_cons: dict | None) -> str:
    if not s_papel or not s_cons:
        return "n/a"
    ok = s_papel["sharpe"] > 1 and s_cons["sharpe"] > 0.7 and s_papel["n_pos"] >= 6 and s_cons["n_pos"] >= 6
    return "PASS" if ok else "FAIL"


def row(name, lev, s):
    return (f"| {name} | {lev} | {s['cagr']:+.1%} | {s['vol']:.1%} | {s['sharpe']:.2f} ± {s['se']:.2f} | "
            f"{s['max_dd']:.1%} | {s['worst']:+.1%} ({s['worst_year']}) | {s['n_pos']}/{s['n_years']} | "
            f"{s['trades_yr']:.0f} | {s['cost_drag']:.1%} |")


HDR = ("| Strategy | Lev cap | CAGR | Vol | Sharpe ± SE | MaxDD | Worst year | Pos. years | Trades/yr | "
       "Cost drag/yr |\n|---|---|---|---|---|---|---|---|---|---|")


# ------------------------------------------------------------------------------------------- driver
def walkforward(results: dict, interval: str, scen: str, years) -> tuple:
    """Returns ({(family, lev): stitched daily df}, {family: {test_year: label}})."""
    wins = windows(years)
    oos, chosen = {}, {}
    for fam, cfgs in grid(interval).items():
        sel_r = {lab: results[(scen, fam, lab, 1)]["ret"] for lab in cfgs}
        chosen[fam] = {t: select(sel_r, tr) for tr, t in wins}
        for lev in LEVERAGES:
            oos[(fam, lev)] = stitch({lab: results[(scen, fam, lab, lev)] for lab in cfgs}, chosen[fam])
    return oos, chosen


def report(ticker, interval, bars, results, scen, all_scen, out_dir):
    years = sorted(set(pd.to_datetime(pd.Index(bars["session"].unique())).year))
    oos, chosen = walkforward(results, interval, scen, years)
    other = {}
    for sc in all_scen:
        if sc != scen:
            other[sc] = walkforward(results, interval, sc, years)[0]
    idx = next(iter(oos.values())).index
    bm = benchmarks(bars, idx)
    first, last = idx[0].date(), idx[-1].date()
    L = [f"# Walk-forward OOS: {ticker} {interval}, costs = {scen}", "",
         f"Rolling: train {TRAIN_YEARS} calendar years -> test next year; OOS {first} to {last} "
         f"({len(idx)} sessions, {len(idx)/252:.2f} yr; last year partial if data ends early). "
         "Selection = best train Sharpe at 1x (same costs); chosen config then run at 1x/2x/4x leverage cap "
         "(noise-area: vol-target sizing min(cap, 2%/vol14); ORB: 1% risk capped; Gao: at the cap).", "",
         "Sharpe SE = sqrt((1 + 0.5 S^2) / years). Cost drag = sum(costs)/prior-day equity per year. "
         "Benchmarks have no costs.", "",
         "**PASS criteria**: OOS Sharpe > 1 after 'papel' AND > 0.7 after 'conservador' AND positive in >= 6/8 "
         "test years (checked under both cost scenarios), per strategy & leverage.", "",
         "## OOS summary", "", HDR]
    stat = {k: stats(v) for k, v in oos.items()}
    for (fam, lev), s in stat.items():
        L.append(row(fam, f"{lev}x", s))
    for name, d in bm.items():
        L.append(row(name, "1x", stats(d)))
    if other:
        L += ["", "## PASS check (needs both cost scenarios)", "",
              "| Strategy | Lev | Sharpe papel | Sharpe conservador | Pos. years | Verdict |", "|---|---|---|---|---|---|"]
        for k, s in stat.items():
            o = stats(next(iter(other.values()))[k])
            sp, sc_ = (s, o) if scen == "papel" else (o, s)
            L.append(f"| {k[0]} | {k[1]}x | {sp['sharpe']:.2f} | {sc_['sharpe']:.2f} | "
                     f"{sp['n_pos']}/{sp['n_years']} (papel), {sc_['n_pos']}/{sc_['n_years']} (cons.) | "
                     f"{passes(sp, sc_)} |")
    L += ["", "## Chosen params per test year (train Sharpe at 1x)", "",
          "| Test year | " + " | ".join(chosen) + " |", "|---" * (len(chosen) + 1) + "|"]
    for y in sorted(next(iter(chosen.values()))):
        L.append(f"| {y} | " + " | ".join(chosen[f][y] for f in chosen) + " |")
    L += ["", "## Year-by-year OOS returns", ""]
    cols = [f"{f} {l}x" for f, l in stat] + list(bm)
    by = pd.DataFrame({c: s["by_year"] for c, s in zip(cols, list(stat.values()) + [stats(d) for d in bm.values()])})
    L += ["| Year | " + " | ".join(cols) + " |", "|---" * (len(cols) + 1) + "|"]
    for y, r in by.iterrows():
        L.append(f"| {y} | " + " | ".join(f"{v:+.1%}" for v in r) + " |")
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    eq = pd.DataFrame({f"{f} {l}x": (1 + d["ret"].fillna(0)).cumprod() for (f, l), d in oos.items()})
    for name, d in bm.items():
        eq[name] = (1 + d["ret"].fillna(0)).cumprod()
    eq.to_csv(out / f"wf_intraday_{ticker}_{interval}_{scen}_equity.csv")
    path = out / f"wf_intraday_{ticker}_{interval}_{scen}.md"
    path.write_text("\n".join(L) + "\n")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Walk-forward OOS for intraday strategies")
    ap.add_argument("--ticker", default="QQQ")
    ap.add_argument("--interval", default="5m")
    ap.add_argument("--csv-dir", required=True)
    ap.add_argument("--tz", default=NY)
    ap.add_argument("--costs", choices=["papel", "conservador", "both"], default="both")
    ap.add_argument("--out", default="results")
    ap.add_argument("--workers", type=int, default=None)
    a = ap.parse_args(argv)
    t0 = time.time()
    bars = load_bars(a.ticker, a.interval, a.csv_dir, a.tz)
    print(f"{a.ticker} {a.interval}: {len(bars)} bars, {bars['session'].nunique()} sessions", flush=True)
    scen = ["papel", "conservador"]          # both always run: PASS needs both
    results = run_grid(bars, a.interval, scen, a.workers)
    for sc in (scen if a.costs == "both" else [a.costs]):
        print("wrote", report(a.ticker, a.interval, bars, results, sc, scen, a.out), flush=True)
    print(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
