#!/usr/bin/env python
"""Adversarial audit of study #4 (scripts/gap_fade_study.py) + pre-specified 'news-gap continuation' test.

Cache only (data/gap_fade, data/edgar_pilot); no network. Run:  .venv/bin/python scripts/gap_fade_audit.py
Outputs: results/gap_fade_audit.md (hand-written head above MARK preserved), results/gap_fade_audit_*.csv

PART B, PRE-SPECIFIED (fixed before any Part B outcome was computed; do not vary):
 Population: sampled NEWS gap-days of study #4 (8-K accepted in [previous close, 09:30) NY), |abnormal gap G| >= 4%, dv20 >= 5M,
   usable minute bars (09:30 bar present, est. raw prev close >= 5, 09:35 entry and the exit bar present).
 Trade: enter at the OPEN of the 09:35 bar IN the gap direction (long up-gaps, short down-gaps); exit at the CLOSE of the 15:55
   bar (primary); 10:30 and 12:00 exits are SECONDARY.
 Return: abnormal vs SPY over the same interval (= minus the study's fade 'abn_' column). Net = gross - study round-trip cost
   c1 (half median quoted spread at entry + half at exit, liquidity x gap bucket x period cell, + 2 bps) - 5 bps for shorts.
 Estimator: the sample is stratified (period x dir x gap bucket, ~333 per stratum from pools of 1.2k-3.5k), so pooled rows use
   the stratum weights w = pool/sampled (weighted mean, day-clustered SE of the weighted mean). Unweighted shown alongside.
   Rows inside a single stratum (one dir x one gap bucket) are equal-weighted anyway.
 Bar: primary row (all, 09:35->15:55, weighted net) needs t > 2.5 in DISCOVERY (< 2024-01-01) AND mean > 0 with t > 1.5 in
   CONFIRMATION; otherwise "not established".
 Portfolio (CONFIRMATION, primary rule): each day take the sampled NEWS gap-days, at most 5 by largest |G|, each 1/5 of capital
   (unused slots in cash at 0), abnormal net returns (SPY hedge assumed free); raw net shown for reference; 1/n sizing as a
   labelled sensitivity. Note: only ~15-25% of the qualifying population was sampled, so this trades a random subset.
"""
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gap_fade_study as gf  # noqa: E402

RES = gf.RES
GF = gf.GF
MARK = "<!-- GENERATED TABLES BELOW (scripts/gap_fade_audit.py) -->"
BORROW = 5.0
md = gf.md


def wstat(x, w, g, minc=30):
    x, w, g = np.asarray(x, float), np.asarray(w, float), np.asarray(g)
    m = np.isfinite(x) & np.isfinite(w)
    x, w, g = x[m], w[m], g[m]
    n = len(x)
    if n < 2:
        return dict(n=n, mean=np.nan, t=np.nan, median=np.nan, pos=np.nan)
    W = w.sum()
    mu = (w * x).sum() / W
    e = np.bincount(pd.factorize(g)[0], weights=w * (x - mu) / W)
    G = len(e)
    se = math.sqrt((e ** 2).sum() * G / max(G - 1, 1))
    o = np.argsort(x)
    cw = np.cumsum(w[o]) / W
    med = float(x[o][np.searchsorted(cw, 0.5)])
    return dict(n=n, mean=mu, t=mu / se if (se > 0 and G >= minc) else np.nan, median=med, pos=float((w * (x > 0)).sum() / W))


def f(v, d=0):
    return "nan" if v is None or (isinstance(v, float) and not np.isfinite(v)) else f"{v:+.{d}f}"


# ------------------------------------------------------------------ data
A, fun = gf.build_trades()
SP, _ = gf.load_spreads()
C = gf.Costs(SP)
A = gf.add_costs(A, C)
A["liq"] = A["liq"].astype(str)
RAW = gf.load_feat()  # before filters (for drop-rate audit)
W = []
w = W.append

# ================================================================== PART A checks
w("## A. Audit checks (numbers behind the head section)\n")

# A1 rawprev / adjustment factor
af = A["adjf"]
near1 = af[(af > 0.8) & (af < 1.25)]
w("### A1 Unadjusted prior-close estimate\n")
w(f"adjf = raw 09:30 minute open / adjusted daily open on usable rows: median {near1.median():.4f}, "
  f"IQR {near1.quantile(.25):.4f}-{near1.quantile(.75):.4f} (rows inside 0.8-1.25); outside 0.8-1.25 (later split): "
  f"{int(((af <= 0.8) | (af >= 1.25)).sum())} of {len(A)}. Rows with adjf < 1 by arm: "
  + ", ".join(f"{a} {(g['adjf'] < 0.8).mean():.1%}" for a, g in A.groupby("arm")) + ".\n")
w("The candidate pool was already cut at ADJUSTED prev close >= 5 in stage prep (before the raw correction), so a pre-split day "
  "with raw price >= 5 but adjusted < 5 (later forward split) can never enter; the raw correction can only remove rows. "
  "One-sided, biases DISC away from later-split winners. Small.\n")

# A2 drop rates (late openers etc.)
w("### A2 Drop rates by arm x gap bucket (sampled rows -> usable 09:35->15:55 trade)\n")
R = RAW.copy()
R["ok_min"] = R["has_min"]
R["ok_px"] = R["ok_min"] & (R["rawprev"] >= 5)
R["ok_trade"] = R["ok_px"] & R["E35"].notna() & R["X35_1555"].notna()
dr = R.groupby(["period", "arm", "gb"]).agg(n=("key", "size"), no_0930_bar=("ok_min", lambda s: 1 - s.mean()),
                                            usable=("ok_trade", "mean")).reset_index()
dr2 = R[R["ok_px"]].groupby(["period", "arm", "gb"]).apply(
    lambda g: 1 - (g["E35"].notna() & g["X35_1555"].notna()).mean(), include_groups=False).rename("no_entry_or_exit_given_bar").reset_index()
dr = dr.merge(dr2)
for c in ("no_0930_bar", "usable", "no_entry_or_exit_given_bar"):
    dr[c] = dr[c].map(lambda v: f"{v:.1%}")
w(md(dr))
w("")

# A3 spreads: median vs mean
w("### A3 Spread: median (used) vs mean (expected cost) of the time-weighted quoted spread, NO-NEWS quote sample\n")
rows = []
for (per, liq), g in SP.groupby(["period", "liq"]):
    rows.append((per, liq, len(g), *[f"{g['sp' + k].median():.1f} / {g['sp' + k].mean():.1f}" for k in ("0931", "0935", "1555")]))
w(md(pd.DataFrame(rows, columns=["period", "liq", "n", "09:31 med/mean", "09:35 med/mean", "15:55 med/mean"])))
w("\nCost per trade = 0.5 x entry spread + 0.5 x exit spread + 2 bps, i.e. one full spread per round trip (correct for "
  "marketable orders around the mid). Using the cell MEDIAN instead of the mean understates the expected cost by the "
  "difference above; NEWS trades are charged NO-NEWS spreads (not measured on NEWS days).\n")

# A4 benchmark: beta of the gap stocks vs SPY intraday, and placebo drift
w("### A4 Abnormal-return benchmark (beta 1 vs SPY)\n")
k = "35_1555"
rs = A[f"X{k}"] / A["E35"] - 1
rb = A[f"SX{k}"] / A["SE35"] - 1
rows = []
for lab, m in (("all usable", np.ones(len(A), bool)), ("NO-NEWS", (A["arm"] == "NONEWS").to_numpy()),
               ("NEWS", (A["arm"] == "NEWS").to_numpy()), ("market-wide days", A["mw"].to_numpy()),
               ("other days", ~A["mw"].to_numpy())):
    x, y = rb[m].to_numpy(), rs[m].to_numpy()
    ok = np.isfinite(x) & np.isfinite(y)
    x, y = x[ok], y[ok]
    # winsorise stock returns 1% to keep the slope from being one or two names
    lo, hi = np.percentile(y, [1, 99])
    yc = np.clip(y, lo, hi)
    b = np.cov(x, yc)[0, 1] / np.var(x, ddof=1)
    rows.append((lab, len(x), f"{b:.2f}", f"{np.mean(x) * 1e4:+.1f}"))
w(md(pd.DataFrame(rows, columns=["subset", "N", "beta of stock 09:35->15:55 on SPY (1%-winsorised)", "mean SPY 09:35->15:55 bps"])))
mwd = A[A["mw"]]
w(f"\nOn market-wide DOWN-gap days (median gap < -1%) SPY 09:35->15:55 averaged "
  f"{(rb[A['mw'] & (A['medgap'] < 0)].mean() * 1e4):+.1f} bps; on market-wide UP-gap days "
  f"{(rb[A['mw'] & (A['medgap'] > 0)].mean() * 1e4):+.1f} bps. With beta > 1 a beta-1 hedge leaves (beta-1) x SPY move in the "
  "'abnormal' return, which on market-wide days is in the reversion direction.\n")
PLB = pd.read_csv(GF / "placebo.csv.gz")
FT = pd.read_csv(GF / "features.csv.gz")
PL = PLB.merge(FT, on=["sym", "j"], how="inner")
u = ((PL[f"X{k}"] / PL["E35"] - 1) - (PL[f"SX{k}"] / PL["SE35"] - 1)) * 1e4
s_ = wstat(u, np.ones(len(u)), PL["j"])
w(f"Placebo, UNSIGNED abnormal 09:35->15:55 (stock minus SPY, no direction): mean {s_['mean']:+.1f} bps, day-clustered t "
  f"{s_['t']:+.1f}, N {s_['n']}. The study's '-10 long / +20 short' is this single negative intraday drift seen through the two "
  "signs (gap-prone names lag SPY intraday on ordinary days), not a direction effect.\n")

# beta-adjusted re-check of the market-wide claim (NO-NEWS down gaps, fade long)
NN = A[(A["arm"] == "NONEWS")].copy()
bfit = float(rows[1][2])
rows = []
for per in ("DISC", "CONF"):
    for gb in gf.GB_LAB:
        for lab, m in (("ex market-wide", ~NN["mw"]), ("market-wide", NN["mw"])):
            g = NN[(NN.period == per) & (NN.dir == "down") & (NN.gb == gb) & m]
            r1 = g[f"abn_{k}"]
            rr = (g[f"X{k}"] / g["E35"] - 1 - bfit * (g[f"SX{k}"] / g["SE35"] - 1)) * 1e4
            a1, a2 = wstat(r1, np.ones(len(g)), g["day"]), wstat(rr, np.ones(len(g)), g["day"])
            rows.append((per, gb, lab, a1["n"], f"{f(a1['mean'])} ({f(a1['t'], 1)})", f"{f(a2['mean'])} ({f(a2['t'], 1)})"))
w(f"NO-NEWS DOWN-gap long fade 09:35->15:55, gross abnormal with beta 1 vs with the pooled NO-NEWS beta {bfit:.2f}:\n")
w(md(pd.DataFrame(rows, columns=["period", "|G|", "days", "N", "beta-1 abn (t)", f"beta-{bfit:.2f} abn (t)"])))
w("")

# ================================================================== PART B
CONTRET = {"1555": "PRIMARY 09:35->15:55", "1030": "SECONDARY 09:35->10:30", "1200": "SECONDARY 09:35->12:00"}
NW = A[A["arm"] == "NEWS"].copy()
NW["short"] = NW["dir"] == "down"
NW["fam"] = np.where(NW["grp"] == "earnings", "2.02 earnings", np.where(NW["grp"] == "first-disclosure", "first-disclosure", "other"))
for x in ("1555", "1030", "1200"):
    kk = f"35_{x}"
    NW[f"cg_{x}"] = -NW[f"abn_{kk}"]
    NW[f"cn_{x}"] = NW[f"cg_{x}"] - NW[f"c1_{kk}"] - np.where(NW["short"], BORROW, 0.0)
    NW[f"cr_{x}"] = -NW[f"raw_{kk}"] - NW[f"c1_{kk}"] - np.where(NW["short"], BORROW, 0.0)

subsets = [("(i) all", lambda d: d)]
subsets += [("(ii) long-only (up gaps)", lambda d: d[d["dir"] == "up"]), ("(iii) short-only (down gaps)", lambda d: d[d["dir"] == "down"])]
subsets += [(f"(iv) gap {g}", (lambda g: lambda d: d[d["gb"] == g])(g)) for g in gf.GB_LAB]
subsets += [(f"(v) liq {l}", (lambda l: lambda d: d[d["liq"] == l])(l)) for l in gf.LIQ_LAB]
subsets += [(f"(vi) 8-K {fm}", (lambda fm: lambda d: d[d["fam"] == fm])(fm)) for fm in ("2.02 earnings", "first-disclosure", "other")]
subsets += [("(vii) ex market-wide days", lambda d: d[~d["mw"]])]

rows = []
for x, xl in CONTRET.items():
    for per in ("DISC", "CONF"):
        P = NW[(NW["period"] == per) & NW[f"cg_{x}"].notna()]
        for lab, fn in subsets:
            d = fn(P)
            g = wstat(d[f"cg_{x}"], d["w"], d["day"])
            n_ = wstat(d[f"cn_{x}"], d["w"], d["day"])
            nu = wstat(d[f"cn_{x}"], np.ones(len(d)), d["day"])
            rw = wstat(d[f"cr_{x}"], d["w"], d["day"])
            rows.append(dict(exit=xl, period=per, subset=lab, n=g["n"], days=int(d["day"].nunique()), gross=g["mean"], net=n_["mean"],
                             t_net=n_["t"], median_net=n_["median"], pos_net=n_["pos"], net_unweighted=nu["mean"], t_net_unweighted=nu["t"],
                             raw_net=rw["mean"], t_raw_net=rw["t"], cost=float(np.average(d[f"cg_{x}"].sub(d[f"cn_{x}"]), weights=d["w"])) if len(d) else np.nan))
BT = pd.DataFrame(rows)
BT.to_csv(RES / "gap_fade_audit_continuation.csv", index=False)


def show(df):
    d = df.copy()
    for c in ("gross", "net", "median_net", "net_unweighted", "raw_net", "cost"):
        d[c] = d[c].map(lambda v: f(v, 1))
    for c in ("t_net", "t_net_unweighted", "t_raw_net"):
        d[c] = d[c].map(lambda v: f(v, 2))
    d["pos_net"] = d["pos_net"].map(lambda v: f"{v:.1%}")
    return md(d.drop(columns=["exit"]))


prim = BT[(BT["exit"] == CONTRET["1555"]) & (BT["subset"] == "(i) all")].set_index("period")
dpass = prim.loc["DISC", "t_net"] > 2.5
cpass = (prim.loc["CONF", "net"] > 0) and (prim.loc["CONF", "t_net"] > 1.5)
w("## B. News-gap continuation (pre-specified; see script docstring)\n")
w(f"**Bar: DISC weighted net t > 2.5 -> {'PASS' if dpass else 'FAIL'} (t {prim.loc['DISC', 't_net']:+.2f}); CONF net > 0 and t > 1.5 -> "
  f"{'PASS' if cpass else 'FAIL'} (net {prim.loc['CONF', 'net']:+.1f} bps, t {prim.loc['CONF', 't_net']:+.2f}). "
  f"Verdict: {'ESTABLISHED' if dpass and cpass else 'NOT ESTABLISHED'}.**\n")
w("Columns: gross / net = stratum-weighted mean abnormal continuation return (bps); t_net day-clustered; median and % positive "
  "of net (weighted); unweighted net and t for reference; raw_net = unhedged; cost = mean spread+fees(+borrow) charged.\n")
for x, xl in CONTRET.items():
    w(f"### {xl}{' (secondary, not used for the verdict)' if x != '1555' else ''}\n")
    w(show(BT[BT["exit"] == xl]))
    w("")

# placebo-implied drift per side for context
pl_long = -s_["mean"]  # continuation long earns the unsigned drift: long up-gap = +u ; short = -u
w(f"Placebo context: ordinary-day unsigned intraday abnormal drift of these symbols is {s_['mean']:+.1f} bps, so a continuation "
  f"LONG faces about {s_['mean']:+.1f} bps and a continuation SHORT gets about {-s_['mean']:+.1f} bps from generic drift alone.\n")

# ------------------------------------------------------------------ portfolio (CONF)
sess = pd.read_csv(GF / "sessions.csv.gz", parse_dates=["date"])
sess_c = sess[(sess["date"] >= pd.Timestamp(gf.SPLIT)) & (sess["date"] <= pd.Timestamp("2026-11-20"))].reset_index(drop=True)
CF = NW[(NW["period"] == "CONF") & NW["cn_1555"].notna()].copy()
CF["absG"] = CF["G"].abs()
pick = CF.sort_values(["day", "absG"], ascending=[True, False]).groupby("day").head(5)


def port(pick, col, sizing):
    pnl = pd.Series(0.0, index=sess_c["j"].to_numpy())
    g = pick.groupby("day")[col]
    daily = g.sum() / 5.0 if sizing == "1/5" else g.mean()
    daily = daily / 1e4
    pnl.loc[daily.index.intersection(pnl.index)] = daily.reindex(daily.index.intersection(pnl.index))
    p = pnl.to_numpy()
    eq = np.cumprod(1 + p)
    S = len(p)
    return dict(sizing=sizing, returns=col, trades=len(pick), days_with_position=int((pick.groupby("day").size() > 0).sum()),
                sessions=S, ann_return_arith=p.mean() * 252, cagr=eq[-1] ** (252 / S) - 1,
                sharpe=p.mean() / p.std() * math.sqrt(252) if p.std() > 0 else np.nan,
                max_dd=float((eq / np.maximum.accumulate(eq) - 1).min()), worst_day=float(p.min()), best_day=float(p.max()),
                mean_trade_bps=float(pick[col].mean()))


PR = pd.DataFrame([port(pick, "cn_1555", "1/5"), port(pick, "cr_1555", "1/5"), port(pick, "cn_1555", "1/n (sensitivity)")])
PR.to_csv(RES / "gap_fade_audit_portfolio.csv", index=False)
w("## B-portfolio: CONFIRMATION 2024-01-01..2026-11-20, primary rule, max 5/day by largest |G|, 09:35->15:55, net\n")
P2 = PR.copy()
for c in ("ann_return_arith", "cagr", "max_dd", "worst_day", "best_day"):
    P2[c] = P2[c].map(lambda v: f"{v:.1%}")
P2["sharpe"] = P2["sharpe"].round(2)
P2["mean_trade_bps"] = P2["mean_trade_bps"].round(1)
P2["returns"] = P2["returns"].map({"cn_1555": "abnormal net (SPY hedge free)", "cr_1555": "raw net (unhedged)"})
w(md(P2))
w(f"\nOnly sampled NEWS gap-days have minute data (about 1/5 of the CONF NEWS population; {len(CF)} usable of "
  f"{int(pd.read_csv(RES / 'gap_fade_strata.csv').query('stratum.str.startswith(\"CONF|NEWS\")', engine='python')['pool'].sum())} "
  "in the pool), so the portfolio trades a random subset: fewer days with positions than the real rule, same per-trade economics.\n")

# per-year breakdown of primary (both periods) for stability
CY = NW[NW["cn_1555"].notna()].copy()
CY["year"] = pd.to_datetime(CY["date"]).dt.year
rows = []
for y, g in CY.groupby("year"):
    s = wstat(g["cn_1555"], g["w"], g["day"])
    rows.append((y, s["n"], f(s["mean"], 1), f(s["t"], 2)))
w("### Primary net by calendar year (weighted)\n")
w(md(pd.DataFrame(rows, columns=["year", "N", "net bps", "t"])))
w("")

pth = RES / "gap_fade_audit.md"
old = pth.read_text() if pth.exists() else ""
head = old.split(MARK)[0] if MARK in old else "# Audit of study #4 (gap fade) + news-gap continuation test\n\n(head to be written)\n\n"
pth.write_text(head + MARK + "\n\n" + "\n".join(W) + "\n")
print("\n".join(W))
