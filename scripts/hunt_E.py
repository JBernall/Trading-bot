"""hunt_E: intraday index momentum with documented priors (pre-registered spec).

SPEC WRITTEN BEFORE ANY NUMBER WAS COMPUTED (2026-12-07).

Data: data/intraday/{SYM}_5m.csv, RTH 5m bars labelled by bar start (NY time),
2016-01-04 .. 2026-11-27.

Periods
  discovery     2016-01-04 .. 2020-12-31
  confirmation  2021-01-01 .. 2025-11-27
  lockbox       2025-11-28 .. 2026-11-27  (opened ONCE, only for the chosen cell)

Variants (6 strategies x 2 primary instruments SPY->MES, QQQ->MNQ = 12 cells;
Bonferroni N = 12 -> |t| >= 2.87 for 5% two-sided family-wise):
  V1 GAO_FH    sign(prev close -> 10:00) ; long/short from 15:30 open to 16:00 close
  V2 GAO_1530  sign(prev close -> 15:30) ; same holding window
  V3 NOISE     Zarattini noise area, k=1, 14-day lookback, checked every 30 min
               (10:00..15:30). sigma(t) = 14d mean |px(t)/open-1| (prior days only).
               UB = max(open, prev close)*(1+sigma), LB = min(open, prev close)*(1-sigma).
               Target pos = +1 above UB, -1 below LB, 0 inside (exit on re-entry).
               Signal on the 5m close at the checkpoint, fill at next bar open.
               Flat at the close. 1x notional (no vol sizing, no VWAP stop).
  V4 ORB5 / V5 ORB15 / V6 ORB30
               opening range = first 5/15/30 min high/low. First later 5m CLOSE
               outside the range -> enter that direction at next bar open, hold
               to the close. One trade per day, no stop.
  V7 (benchmark, not a tradable variant) overnight vs intraday split.
IWM and DIA are run as robustness only (ETF costs), never used for selection.

Costs per side
  fut      1 tick + $0.62 : MES $1.87 on 50 x SPY ; MNQ $1.12 on 82 x QQQ
  fut+1t   2 ticks + $0.62: MES $3.12 ; MNQ $1.62
  fut2x    2 x fut
  etf      1 bp
  (SPX ~ 10 x SPY, NDX ~ 41 x QQQ; basis/roll not modelled.)

Selection rule: chosen cell = highest discovery Newey-West t (net, fut costs).
PASS requires: discovery net t > 2, confirmation net t > 2, pooled
discovery+confirmation net t > 2.87 (Bonferroni 12), pooled net t > 2 at 2x
costs, and lockbox net mean > 0. Otherwise verdict is "none".

Stats: daily net return series at 1x notional (zero on no-trade days),
Newey-West lag 5 t-stat of the daily mean, ann return = mean*252,
Sharpe = mean/std*sqrt(252), max DD on compounded equity.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "intraday"
OUT = ROOT / "results"

DISC = ("2016-01-04", "2020-12-31")
CONF = ("2021-01-01", "2025-11-27")
LOCK = ("2025-11-28", "2026-11-27")
N_TESTS = 12
BONF_T = 2.87

FUT = {  # symbol -> (usd per side fut, usd per side fut+1tick, notional multiplier on ETF px)
    "SPY": (1.25 + 0.62, 2.50 + 0.62, 50.0),
    "QQQ": (0.50 + 0.62, 1.00 + 0.62, 82.0),
}
PRIMARY = ["SPY", "QQQ"]
SECONDARY = ["IWM", "DIA"]
VARIANTS = ["GAO_FH", "GAO_1530", "NOISE", "ORB5", "ORB15", "ORB30"]


NOTES = """
## Interpretation (written AFTER the run; the tables above are the evidence)

- 11 of the 12 pre-registered cells are null or negative after costs. Gao last-half-hour momentum (both signals) is
  significantly NEGATIVE net on SPY and negative on QQQ/IWM/DIA: dead. ORB 5/15/30 with close exit: dead (sign flips
  between discovery and confirmation).
- QQQ noise-area is the only cell that clears every pre-registered check, and it also holds at +1 tick and at 2x costs.
- Reasons not to call it proven:
  1. Discovery rests on one year: ex-2018 the discovery t-stat is ~0.5 (see diagnostics).
  2. No replication on sibling indices with the identical spec: SPY pooled t ~0.6 (the paper's own instrument),
     IWM and DIA negative. One of four indices working is what selection looks like.
  3. Payoff is long intraday volatility: about 20 trend days out of ~2,470 carry ~60% of the P&L; without them t ~1.6.
  4. Filling one 5m bar late cuts the edge by roughly a quarter to a third in discovery/confirmation.
  5. Lockbox year is positive (Sharpe ~1.2) but t ~1.35, and it is not virgin: earlier repo work already ran
     QQQ noise-area through 2026-11. The true number of looks at this rule exceeds the 12 counted here.
  6. Sizing: 1 MNQ is ~2.5x a 20k EUR account and ~10x a 5k account; drawdowns scale accordingly, and the
     smaller accounts cannot run it at all. Roll, NQ-vs-QQQ basis and FX are not modelled.
- Reading: a real but fragile, QQQ-specific trend-day effect, or a selection artefact that has not yet been falsified.
  It justifies a paper/1-contract forward test with a pre-set kill rule, not capital allocation as a proven edge.
"""


def load(sym: str):
    df = pd.read_csv(DATA / f"{sym}_5m.csv")
    s = df["datetime"].astype(str)
    df["date"] = s.str.slice(0, 10)
    df["tod"] = s.str.slice(11, 16)
    df = df[(df["tod"] >= "09:30") & (df["tod"] < "16:00")]
    piv = {c: df.pivot_table(index="date", columns="tod", values=c, aggfunc="last") for c in ("open", "high", "low", "close")}
    tods = sorted(piv["open"].columns)
    for c in piv:
        piv[c] = piv[c].reindex(columns=tods)
    return piv, tods


def simulate(sym: str):
    """Return DataFrame indexed by date with gross return and sides per variant,
    plus overnight / intraday benchmark returns and the day's open price."""
    piv, tods = load(sym)
    O, H, L, C = (piv[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    dates = piv["open"].index.to_numpy()
    nd, nb = O.shape
    ix = {t: i for i, t in enumerate(tods)}
    day_open = O[:, 0]
    # last valid close of each day
    last_idx = np.array([np.max(np.where(~np.isnan(C[d]))[0]) if np.any(~np.isnan(C[d])) else -1 for d in range(nd)])
    day_close = np.array([C[d, last_idx[d]] if last_idx[d] >= 0 else np.nan for d in range(nd)])
    prev_close = np.r_[np.nan, day_close[:-1]]
    full_day = last_idx == nb - 1

    res = {v: np.zeros(nd) for v in VARIANTS}
    sides = {v: np.zeros(nd) for v in VARIANTS}

    # --- Gao variants -------------------------------------------------
    i1000, i1530 = ix["10:00"], ix["15:30"]
    last_ret = C[:, nb - 1] / O[:, i1530] - 1.0
    for name, sig_px in (("GAO_FH", C[:, i1000 - 1]), ("GAO_1530", C[:, i1530 - 1])):
        sig = np.sign(sig_px / prev_close - 1.0)
        ok = full_day & ~np.isnan(sig) & ~np.isnan(last_ret) & (sig != 0)
        res[name][ok] = sig[ok] * last_ret[ok]
        sides[name][ok] = 2

    # --- Noise area ----------------------------------------------------
    chk = [ix[t] for t in tods if t >= "10:00" and t <= "15:30" and t[3:] in ("00", "30")]
    absmove = np.abs(C / day_open[:, None] - 1.0)
    sigma = pd.DataFrame(absmove).rolling(14, min_periods=14).mean().shift(1).to_numpy()
    def noise(delay):
        pnl_a, ns_a, lg_a, sh_a = np.zeros(nd), np.zeros(nd), np.zeros(nd), np.zeros(nd)
        for d in range(nd):
            if np.isnan(prev_close[d]) or last_idx[d] < 0 or np.isnan(day_open[d]):
                continue
            ub0, lb0 = max(day_open[d], prev_close[d]), min(day_open[d], prev_close[d])
            pos, entry, ns = 0, np.nan, 0
            for j in chk:
                if j + delay > last_idx[d]:
                    break
                px, sg, fill = C[d, j - 1], sigma[d, j - 1], O[d, j + delay]
                if np.isnan(px) or np.isnan(sg) or np.isnan(fill):
                    continue
                tgt = 1 if px > ub0 * (1 + sg) else (-1 if px < lb0 * (1 - sg) else 0)
                if tgt != pos:
                    if pos != 0:
                        r = pos * (fill / entry - 1.0)
                        (lg_a if pos > 0 else sh_a)[d] += r
                        ns += 1
                    if tgt != 0:
                        entry = fill
                        ns += 1
                    pos = tgt
            if pos != 0:
                r = pos * (day_close[d] / entry - 1.0)
                (lg_a if pos > 0 else sh_a)[d] += r
                ns += 1
            pnl_a[d] = lg_a[d] + sh_a[d]
            ns_a[d] = ns
        return pnl_a, ns_a, lg_a, sh_a

    res["NOISE"], sides["NOISE"], diag_long, diag_short = noise(0)
    diag_d1, diag_d1_sides, _, _ = noise(1)  # post-hoc diagnostic: fill one 5m bar late

    # --- ORB -----------------------------------------------------------
    for name, nbar in (("ORB5", 1), ("ORB15", 3), ("ORB30", 6)):
        hi = np.nanmax(H[:, :nbar], axis=1)
        lo = np.nanmin(L[:, :nbar], axis=1)
        for d in range(nd):
            li = last_idx[d]
            if li < nbar + 1 or np.isnan(hi[d]):
                continue
            for j in range(nbar, li):  # signal bar j, fill at open of j+1
                c = C[d, j]
                if np.isnan(c):
                    continue
                s = 1 if c > hi[d] else (-1 if c < lo[d] else 0)
                if s != 0:
                    fill = O[d, j + 1]
                    if not np.isnan(fill):
                        res[name][d] = s * (day_close[d] / fill - 1.0)
                        sides[name][d] = 2
                    break

    out = pd.DataFrame({"open": day_open, "overnight": day_open / prev_close - 1.0,
                        "intraday": day_close / day_open - 1.0}, index=pd.to_datetime(dates))
    for v in VARIANTS:
        out[f"g_{v}"] = res[v]
        out[f"s_{v}"] = sides[v]
    out["g_NOISE_long"], out["g_NOISE_short"] = diag_long, diag_short
    out["g_NOISE_d1"], out["s_NOISE_d1"] = diag_d1, diag_d1_sides
    return out.iloc[15:]  # drop warm-up (14d sigma) for every variant alike


def cost_bps(sym: str, px: pd.Series, scen: str) -> pd.Series:
    """Cost per side as a fraction of notional."""
    if scen == "etf":
        return pd.Series(1e-4, index=px.index)
    if scen == "etf2x":
        return pd.Series(2e-4, index=px.index)
    usd1, usd2, mult = FUT[sym]
    usd = {"fut": usd1, "fut+1t": usd2, "fut2x": 2 * usd1}[scen]
    return usd / (mult * px)


def nw_t(x: np.ndarray, lag: int = 5) -> float:
    x = np.asarray(x, float)
    n = len(x)
    if n < 30 or np.std(x) == 0:
        return float("nan")
    e = x - x.mean()
    v = e @ e / n
    for k in range(1, lag + 1):
        v += 2 * (1 - k / (lag + 1)) * (e[k:] @ e[:-k]) / n
    return float(x.mean() / np.sqrt(v / n)) if v > 0 else float("nan")


def stats(net: pd.Series, gross: pd.Series, sides: pd.Series) -> dict:
    traded = sides > 0
    ntr = float(sides.sum() / 2.0)
    eq = (1 + net).cumprod()
    dd = float((eq / eq.cummax() - 1).min()) if len(eq) else float("nan")
    sd = net.std()
    return {
        "days": len(net), "trades": round(ntr),
        "gross_bps": 1e4 * gross.sum() / ntr if ntr else float("nan"),
        "net_bps": 1e4 * net.sum() / ntr if ntr else float("nan"),
        "t_nw": nw_t(net.to_numpy()),
        "hit": float((net[traded] > 0).mean()) if traded.any() else float("nan"),
        "ann_ret": float(net.mean() * 252), "sharpe": float(net.mean() / sd * np.sqrt(252)) if sd > 0 else float("nan"),
        "maxdd": dd,
    }


def cell(df: pd.DataFrame, sym: str, v: str, scen: str, period) -> dict:
    d = df.loc[period[0]:period[1]]
    g, s = d[f"g_{v}"], d[f"s_{v}"]
    net = g - s * cost_bps(sym, d["open"], scen)
    return stats(net, g, s)


def fmt(r: dict) -> str:
    return (f"{r['trades']} | {r['gross_bps']:+.2f} | {r['net_bps']:+.2f} | {r['t_nw']:+.2f} | {r['hit']:.1%} | "
            f"{r['ann_ret']:+.1%} | {r['sharpe']:+.2f} | {r['maxdd']:.1%}")


def main() -> int:
    sims = {s: simulate(s) for s in PRIMARY + SECONDARY}
    rows, md = [], []
    md.append("# hunt_E: intraday index momentum (pre-registered)\n")
    md.append("Spec, periods, costs and the selection rule are in the docstring of `scripts/hunt_E.py` and were fixed before any "
              "number was computed. 6 strategy variants x 2 primary instruments = **12 tested cells** -> Bonferroni |t| >= 2.87. "
              "All returns at 1x notional, daily Newey-West (lag 5) t-stats, 5m bars, signal on bar close and fill at next bar open.\n")
    md.append(f"Periods: discovery {DISC[0]}..{DISC[1]}, confirmation {CONF[0]}..{CONF[1]}, lockbox {LOCK[0]}..{LOCK[1]} "
              "(computed only for the chosen cell).\n")
    md.append("Caveat: earlier work in this repo (`results/wf_intraday_QQQ_5m_*.md`) already ran a QQQ noise-area walk-forward "
              "through 2026-11, so the lockbox is not virgin for that cell.\n")

    hdr = "| Instr | Variant | Trades | Gross bps/tr | Net bps/tr | t (NW) | Hit | Ann ret | Sharpe | MaxDD |\n|---|---|---|---|---|---|---|---|---|---|"
    for pname, per in (("Discovery", DISC), ("Confirmation", CONF)):
        for scen in ("fut", "etf"):
            md.append(f"\n## {pname} - costs: {scen}\n\n{hdr}")
            for sym in PRIMARY:
                for v in VARIANTS:
                    r = cell(sims[sym], sym, v, scen, per)
                    rows.append({"period": pname, "instr": sym, "variant": v, "costs": scen, **r})
                    md.append(f"| {sym} | {v} | {fmt(r)} |")
        # extra cost scenarios to CSV only
        for scen in ("fut+1t", "fut2x"):
            for sym in PRIMARY:
                for v in VARIANTS:
                    rows.append({"period": pname, "instr": sym, "variant": v, "costs": scen, **cell(sims[sym], sym, v, scen, per)})

    # sensitivity table on pooled discovery+confirmation
    POOL = (DISC[0], CONF[1])
    md.append("\n## Pooled discovery+confirmation: cost sensitivity (net bps/trade, NW t)\n")
    md.append("| Instr | Variant | fut | fut +1 tick | fut 2x | etf 1bp |\n|---|---|---|---|---|---|")
    pooled = {}
    for sym in PRIMARY:
        for v in VARIANTS:
            cs = {sc: cell(sims[sym], sym, v, sc, POOL) for sc in ("fut", "fut+1t", "fut2x", "etf")}
            pooled[(sym, v)] = cs
            for sc, r in cs.items():
                rows.append({"period": "Pooled", "instr": sym, "variant": v, "costs": sc, **r})
            md.append(f"| {sym} | {v} | " + " | ".join(f"{cs[sc]['net_bps']:+.2f} (t {cs[sc]['t_nw']:+.2f})" for sc in cs) + " |")

    # robustness instruments (not used for selection)
    md.append("\n## Robustness only (not used for selection): IWM, DIA, ETF 1bp/side\n")
    for pname, per in (("Discovery", DISC), ("Confirmation", CONF)):
        md.append(f"\n**{pname}**\n\n{hdr}")
        for sym in SECONDARY:
            for v in VARIANTS:
                r = cell(sims[sym], sym, v, "etf", per)
                rows.append({"period": pname, "instr": sym, "variant": v, "costs": "etf", **r})
                md.append(f"| {sym} | {v} | {fmt(r)} |")

    # benchmark split
    md.append("\n## Benchmark V7: overnight vs intraday (gross, mean bps/day, NW t), discovery+confirmation\n")
    md.append("| Instr | Period | Overnight bps | t | Intraday bps | t |\n|---|---|---|---|---|---|")
    for sym in PRIMARY + SECONDARY:
        for pname, per in (("Discovery", DISC), ("Confirmation", CONF)):
            d = sims[sym].loc[per[0]:per[1]].dropna(subset=["overnight", "intraday"])
            md.append(f"| {sym} | {pname} | {1e4*d['overnight'].mean():+.2f} | {nw_t(d['overnight'].to_numpy()):+.2f} | "
                      f"{1e4*d['intraday'].mean():+.2f} | {nw_t(d['intraday'].to_numpy()):+.2f} |")

    # by-year (discovery+confirmation only; lockbox stays shut)
    by = []
    for sym in PRIMARY:
        d = sims[sym].loc[POOL[0]:POOL[1]]
        for v in VARIANTS:
            net = d[f"g_{v}"] - d[f"s_{v}"] * cost_bps(sym, d["open"], "fut")
            for y, grp in net.groupby(net.index.year):
                by.append({"instr": sym, "variant": v, "year": y, "net_ret": grp.sum(), "t_nw": nw_t(grp.to_numpy()),
                           "trades": d.loc[grp.index, f"s_{v}"].sum() / 2})
    by = pd.DataFrame(by)
    md.append("\n## By year, net of futures costs, sum of daily returns at 1x (2025 ends 11-27; lockbox excluded)\n")
    tab = by.pivot_table(index=["instr", "variant"], columns="year", values="net_ret")
    md.append("| Instr | Variant | " + " | ".join(str(y) for y in tab.columns) + " |\n|---|---|" + "---|" * len(tab.columns))
    for (sym, v), r in tab.iterrows():
        md.append(f"| {sym} | {v} | " + " | ".join(f"{x:+.1%}" for x in r) + " |")

    # selection
    disc = {(s, v): cell(sims[s], s, v, "fut", DISC) for s in PRIMARY for v in VARIANTS}
    best = max(disc, key=lambda k: disc[k]["t_nw"] if np.isfinite(disc[k]["t_nw"]) else -9)
    sym, v = best
    d_, c_ = disc[best], cell(sims[sym], sym, v, "fut", CONF)
    p_ = pooled[best]
    md.append(f"\n## Selection (rule fixed ex ante): highest discovery net t -> **{sym} {v}**\n")
    md.append(f"| Period | Costs | {hdr.split('|', 3)[3].split(chr(10))[0]}\n|---|---|---|---|---|---|---|---|---|---|")
    md.append(f"| Discovery | fut | {fmt(d_)} |")
    md.append(f"| Confirmation | fut | {fmt(c_)} |")
    lock = {}
    for sc in ("fut", "fut+1t", "fut2x", "etf"):
        lock[sc] = cell(sims[sym], sym, v, sc, LOCK)  # the single lockbox look
        rows.append({"period": "Lockbox", "instr": sym, "variant": v, "costs": sc, **lock[sc]})
        md.append(f"| Lockbox | {sc} | {fmt(lock[sc])} |")
    for sc in ("fut", "fut+1t", "fut2x", "etf"):
        md.append(f"| Pooled disc+conf | {sc} | {fmt(p_[sc])} |")

    checks = {
        "discovery net t > 2": d_["t_nw"] > 2,
        "confirmation net t > 2": c_["t_nw"] > 2,
        f"pooled net t > {BONF_T} (Bonferroni {N_TESTS})": p_["fut"]["t_nw"] > BONF_T,
        "pooled net t > 2 at 2x costs": p_["fut2x"]["t_nw"] > 2,
        "lockbox net mean > 0": lock["fut"]["net_bps"] > 0,
    }
    md.append("\n### Pre-registered pass checks\n")
    for k, ok in checks.items():
        md.append(f"- {'PASS' if ok else 'FAIL'}: {k}")
    verdict = "PASS" if all(checks.values()) else "NONE (does not clear the pre-registered bar)"
    md.append(f"\n**Verdict: {verdict}**\n")

    # ---- post-hoc diagnostics on the chosen cell (NOT part of the pre-registered family) ----
    if v == "NOISE":
        md.append("\n## Post-hoc diagnostics on the chosen cell (descriptive, not used for selection)\n")
        md.append("| Diagnostic | Period | Trades | Net bps/tr (fut) | t (NW) | Ann ret | Sharpe | MaxDD |\n|---|---|---|---|---|---|---|---|")
        full = sims[sym]
        cb = cost_bps(sym, full["open"], "fut")
        series = {
            "base": (full["g_NOISE"], full["s_NOISE"]),
            "fill one 5m bar late": (full["g_NOISE_d1"], full["s_NOISE_d1"]),
            "long legs only (gross)": (full["g_NOISE_long"], full["s_NOISE"] * 0),
            "short legs only (gross)": (full["g_NOISE_short"], full["s_NOISE"] * 0),
        }
        for nm, (g, sd_) in series.items():
            net = g - sd_ * cb
            for pn, per in (("Discovery", DISC), ("Disc ex-2018", None), ("Confirmation", CONF), ("Lockbox", LOCK)):
                if per is None:
                    m = (net.index <= DISC[1]) & (net.index.year != 2018)
                    n_, g_, s_ = net[m], g[m], sd_[m]
                else:
                    n_, g_, s_ = net.loc[per[0]:per[1]], g.loc[per[0]:per[1]], sd_.loc[per[0]:per[1]]
                r = stats(n_, g_, s_)
                if "legs only" in nm:
                    r["trades"], r["net_bps"] = "-", float("nan")
                md.append(f"| {nm} | {pn} | {r['trades']} | {r['net_bps']:+.2f} | {r['t_nw']:+.2f} | {r['ann_ret']:+.1%} | {r['sharpe']:+.2f} | {r['maxdd']:.1%} |")
        d2 = full.loc[POOL[0]:POOL[1]]
        net2 = d2["g_NOISE"] - d2["s_NOISE"] * cost_bps(sym, d2["open"], "fut")
        top = net2.sort_values(ascending=False)
        md.append(f"\nConcentration (pooled, fut): total net {net2.sum():+.1%}; top 10 days {top.head(10).sum():+.1%}; "
                  f"top 20 days {top.head(20).sum():+.1%}; without top 20 days NW t = {nw_t(net2.drop(top.head(20).index).to_numpy()):+.2f}. "
                  f"Corr with QQQ intraday return {np.corrcoef(net2, d2['intraday'].fillna(0))[0,1]:+.2f}; "
                  f"corr with |intraday| {np.corrcoef(net2, d2['intraday'].abs().fillna(0))[0,1]:+.2f}.")
        px_now = float(full["open"].iloc[-1])
        md.append(f"\nSizing reality: 1 MNQ ~ 82 x QQQ = ${82*px_now:,.0f} notional at QQQ {px_now:.0f}. A 5-20k EUR account "
                  f"cannot hold 1x notional; one contract is roughly {82*px_now/21000:.1f}x (20k EUR) to {82*px_now/5300:.1f}x (5k EUR) leverage, "
                  "which scales the drawdowns above by the same factor.")

    md.append(NOTES)
    OUT.mkdir(exist_ok=True)
    pd.DataFrame(rows).to_csv(OUT / "hunt_E_all_variants.csv", index=False)
    by.to_csv(OUT / "hunt_E_by_year.csv", index=False)
    (OUT / "hunt_E.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
