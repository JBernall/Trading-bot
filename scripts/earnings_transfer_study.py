#!/usr/bin/env python
"""Earnings information transfer ("collateral damage, slow version"): do not-yet-reported industry peers drift after the first
reporters' reaction?  CACHE ONLY, NO NETWORK.

Run:  .venv/bin/python scripts/earnings_transfer_study.py
Inputs (read-only): data/edgar_pilot/daily (daily bars), data/edgar_pilot/filings_8k.csv.gz (8-K acceptance ts, ns UTC),
  data/edgar_pilot/sub/CIK*.json (SIC code).  Cache: data/earnings_transfer/.  Outputs: results/earnings_transfer.md,
  results/earnings_transfer_*.csv.

PRE-SPECIFIED DESIGN (fixed before any return was computed)
Earnings event = 8-K with item 2.02.  d0 = first session whose close is after the acceptance time (after-close -> next session).
  Per company, consecutive 2.02 events are kept only if >= 60 calendar days after the last kept one = its earnings dates.
  R = (stock - SPY) return close(d0-1) -> close(d0).  Announcer ("early peer") needs 20-session median dollar volume
  (sessions d0-20..d0-1) >= $25M and close(d0-1) >= $5.
Peers of P (own earnings day e_P): same 3-digit SIC announcers (not P) with d0 in [e_P - 45 calendar days, e_P - 2 sessions].
  Secondary: P is in the top-10 abnormal-return correlation peers (corr >= 0.3, 250 sessions ending d0-5, candidates must have
  >= 200 valid returns and >= $10M / >= $5 at d0-5) of the announcer X, and e_P is X's following earnings of P within 45 days.
Signal: S(t) = equal weight mean of R over peers with d0 <= t.  Trigger = FIRST day t with |S| >= thr (3% primary; 2%, 5% secondary).
  Entry open of t+1, direction sign(S); exit close of min(e_P - 1, entry + 14); skip if < 2 sessions (entry..exit inclusive).
  P needs 20-session median dollar volume >= $10M and prior close >= $5 at entry.  A skipped first trigger is not replaced.
Returns: SPY-abnormal (beta 1), entry open -> exit close, signed.  Also first 1/3/5 sessions (truncated at exit), and P's own earnings
  reaction in the signal direction (NOT tradable).
Costs round trip: $10-25M 30 bps, $25-100M 20, >$100M 12; +5 bps entry leg; +2 bps fees; shorts + 3 bps per session held.
Split: discovery entry < 2024-01-01 <= confirmation.  SE clustered by entry day (primary) and by industry-quarter (SIC3 x quarter of e_P).
Cells: direction x threshold x liquidity bucket (18), BH 10% on one-sided p of discovery net t.
Bar "established": primary rule pooled net t > 2.5 in discovery AND net > 0 with t > 1.5 in confirmation.
Placebo: peers drawn from a seeded random different SIC3 group (first of a random order with >= 1 announcer in the window).
Portfolio (confirmation, primary rule): 1/10 of capital per position, max 10, no leverage, no dollar-neutrality, raw (unhedged)
  stock returns, ties broken by seeded shuffle.
"""
import json
import sys
import time
from math import erfc, sqrt
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "edgar_pilot"
CACHE = ROOT / "data" / "earnings_transfer"
RES = ROOT / "results"
SEED = 42
NY = "America/New_York"
SPLIT = pd.Timestamp("2024-01-01")
THRS = [0.02, 0.03, 0.05]
PRIMARY = 0.03
LIQB = ["10-25M", "25-100M", ">100M"]
BASE_COST = {"10-25M": 30.0, "25-100M": 20.0, ">100M": 12.0}
ENTRY_EXTRA, FEES, BORROW = 5.0, 2.0, 3.0
MAXHOLD = 15
T0 = time.time()


def log(*a):
    print(f"[{time.time() - T0:6.0f}s]", *a, flush=True)


def to_ns(idx):
    return pd.DatetimeIndex(idx).tz_convert("UTC").tz_localize(None).as_unit("ns").asi8


def md(df):
    cols = list(df.columns)
    out = ["| " + " | ".join(map(str, cols)) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        out.append("| " + " | ".join(str(r[c]) for c in cols) + " |")
    return "\n".join(out)


# ------------------------------------------------------------------ stats (copied conventions)
def cl_mean(x, g):
    x = np.asarray(x, float)
    m = np.isfinite(x)
    x, g = x[m], np.asarray(g)[m]
    n = len(x)
    if n < 2:
        return n, np.nan, np.nan
    mu = x.mean()
    e = np.bincount(pd.factorize(g)[0], weights=(x - mu))
    G = len(e)
    se = np.sqrt((e ** 2).sum() * G / max(G - 1, 1)) / n
    return n, mu, se


def tv(mu, se):
    return mu / se if se and np.isfinite(se) and se > 0 else np.nan


def pval1(t):
    return 0.5 * erfc(t / sqrt(2)) if np.isfinite(t) else 1.0


def bh(p, q=0.10):
    p = np.asarray(p, float)
    n = len(p)
    if n == 0:
        return np.zeros(0, bool)
    order = np.argsort(p)
    ok = p[order] <= q * np.arange(1, n + 1) / n
    keep = np.zeros(n, bool)
    if ok.any():
        keep[order[:np.nonzero(ok)[0].max() + 1]] = True
    return keep


# ------------------------------------------------------------------ calendar + panel
class Cal:
    def __init__(self):
        import exchange_calendars as xcals
        s = xcals.get_calendar("XNYS").schedule.loc["2018-10-01":"2026-12-31"]
        self.sdates = s.index.date
        self.sd64 = np.array(self.sdates, dtype="datetime64[D]")
        self.so, self.sc = to_ns(s["open"]), to_ns(s["close"])
        self.dmap = {d: i for i, d in enumerate(self.sdates)}
        self.S = len(self.sdates)


def load_panel(cal):
    df = pd.concat([pd.read_csv(f) for f in sorted((DATA / "daily").glob("b_*.csv.gz"))], ignore_index=True)
    df["j"] = pd.to_datetime(df["t"], utc=True).dt.tz_convert(NY).dt.date.map(cal.dmap)
    df = df.dropna(subset=["j"]).drop_duplicates(["sym", "j"])
    syms = np.array(sorted(df["sym"].unique()))
    si = {s: k for k, s in enumerate(syms)}
    n, S = len(syms), cal.S
    O, C, V = (np.full((n, S), np.nan) for _ in range(3))
    r, c = df["sym"].map(si).to_numpy(), df["j"].astype(int).to_numpy()
    O[r, c], C[r, c], V[r, c] = df["o"].to_numpy(), df["c"].to_numpy(), df["v"].to_numpy()
    return syms, si, O, C, V


def load_sic(filings):
    p = CACHE / "sic.csv"
    if p.exists():
        return pd.read_csv(p, dtype={"sic": str}, keep_default_na=False)
    rows = []
    for cik in sorted(filings["cik"].unique()):
        f = DATA / "sub" / f"CIK{int(cik):010d}.json"
        try:
            d = json.loads(f.read_text() or "{}")
        except Exception:
            d = {}
        rows.append((int(cik), str(d.get("sic") or ""), d.get("sicDescription") or ""))
    out = pd.DataFrame(rows, columns=["cik", "sic", "sicdesc"])
    out.to_csv(p, index=False)
    return out


# ------------------------------------------------------------------ earnings events
def build_events(cal, syms, si, C, V, SIC):
    f = pd.read_csv(DATA / "filings_8k.csv.gz", keep_default_na=False)
    f = f[f["sym"].isin(si)]
    fun = {"8-K filings (usable tickers, 2019-2026)": len(f)}
    f = f[f["items"].str.contains("2.02", regex=False)].copy()
    fun["8-K with item 2.02"] = len(f)
    t = f["ts"].to_numpy(np.int64)
    f["d0"] = np.searchsorted(cal.sc, t, "right")
    f = f[(f["d0"] >= 22) & (f["d0"] < cal.S)]
    f["i"] = f["sym"].map(si)
    f = f.sort_values(["i", "d0"]).drop_duplicates(["i", "d0"])
    fun["2.02 events (symbol x d0), d0 valid"] = len(f)
    kept = []
    for i, g in f.groupby("i", sort=False):
        last = None
        for d0 in g["d0"].to_numpy():
            dt = cal.sd64[d0]
            if last is None or (dt - last).astype("timedelta64[D]").astype(int) >= 60:
                kept.append((i, d0))
                last = dt
    EV = pd.DataFrame(kept, columns=["i", "e"]).sort_values(["e", "i"]).reset_index(drop=True)
    fun["earnings dates (>= 60 calendar days apart per company)"] = len(EV)
    cik = f.drop_duplicates("i").set_index("i")["cik"]
    EV["cik"] = EV["i"].map(cik)
    sm = SIC.set_index("cik")
    EV["sic"] = EV["cik"].map(sm["sic"]).fillna("")
    EV["sicdesc"] = EV["cik"].map(sm["sicdesc"]).fillna("")
    EV["sic3"] = EV["sic"].str[:3].where(EV["sic"].str.len() >= 3, "")
    EV["sym"] = syms[EV["i"].to_numpy()]
    # reaction and liquidity
    DV = pd.DataFrame((C * V).T).rolling(20, min_periods=15).median().to_numpy().T  # [i, j]: median of j-19..j
    SC = C[si["SPY"]]
    ii, e = EV["i"].to_numpy(), EV["e"].to_numpy()
    EV["R"] = (C[ii, e] / C[ii, e - 1] - 1) - (SC[e] / SC[e - 1] - 1)
    EV["dvol"] = DV[ii, e - 1]
    EV["px"] = C[ii, e - 1]
    EV["ann"] = np.isfinite(EV["R"]) & (EV["dvol"] >= 25e6) & (EV["px"] >= 5)
    EV["id"] = np.arange(len(EV))
    fun["announcer-eligible (R finite, $25M median dollar vol, close >= $5)"] = int(EV["ann"].sum())
    return EV, DV, fun


# ------------------------------------------------------------------ peer generators
def primary_groups(EV):
    A = EV[EV["ann"] & (EV["sic3"] != "")].sort_values(["e", "i"])
    return {g: (x["e"].to_numpy(), x["R"].to_numpy(), x["i"].to_numpy()) for g, x in A.groupby("sic3")}


def window(cal, e):
    lo = int(np.searchsorted(cal.sd64, cal.sd64[e] - np.timedelta64(45, "D"), "left"))
    return lo, e - 2


def gen_primary(EV, cal, groups, placebo=False):
    keys = sorted(groups)
    rng = np.random.default_rng(SEED)
    for r in EV.itertuples():
        if r.sic3 == "":
            continue
        lo, hi = window(cal, r.e)
        if placebo:
            order = rng.permutation(len(keys))
            hit = None
            for o in order[:60]:
                g = keys[o]
                if g == r.sic3:
                    continue
                d, R, x = groups[g]
                a, b = np.searchsorted(d, lo, "left"), np.searchsorted(d, hi, "right")
                if b > a:
                    hit = (d[a:b], R[a:b], x[a:b])
                    break
            if hit is None:
                continue
            yield r.id, hit[0], hit[1], hit[2]
        else:
            if r.sic3 not in groups:
                continue
            d, R, x = groups[r.sic3]
            a, b = np.searchsorted(d, lo, "left"), np.searchsorted(d, hi, "right")
            m = x[a:b] != r.i
            if m.any():
                yield r.id, d[a:b][m], R[a:b][m], x[a:b][m]


def corr_links(EV, cal, C, DV, si):
    p = CACHE / "corr_links.pkl"
    if p.exists():
        return pd.read_pickle(p)
    n, S = C.shape
    spy = C[si["SPY"]]
    with np.errstate(all="ignore"):
        RET = C[:, 1:] / C[:, :-1] - 1
        AR = np.full((n, S), np.nan)
        AR[:, 1:] = RET - (spy[1:] / spy[:-1] - 1)[None, :]
    spyi = si["SPY"]
    # earnings of each symbol for next-earnings lookup
    byI = {i: g["e"].to_numpy() for i, g in EV.groupby("i")}
    idmap = {(i, e): k for i, e, k in zip(EV["i"], EV["e"], EV["id"])}
    A = EV[EV["ann"] & (EV["e"] >= 262)]
    rows = []
    for d0, g in A.groupby("e", sort=True):
        B = AR[:, d0 - 254:d0 - 4]
        cnt = np.isfinite(B).sum(1)
        mu = np.nanmean(np.where(np.isfinite(B), B, np.nan), 1)
        sd = np.nanstd(np.where(np.isfinite(B), B, np.nan), 1)
        okr = (cnt >= 200) & (sd > 0)
        Z = np.where(np.isfinite(B), (B - mu[:, None]) / np.where(sd > 0, sd, 1)[:, None], 0.0)
        cand = okr & (DV[:, d0 - 5] >= 10e6) & (C[:, d0 - 5] >= 5)
        cand[spyi] = False
        cidx = np.nonzero(cand)[0]
        gi = g["i"].to_numpy()
        gi = gi[okr[gi]]
        if not len(gi) or len(cidx) < 11:
            continue
        M = (Z[gi] @ Z[cidx].T) / np.sqrt(cnt[gi][:, None] * cnt[cidx][None, :])
        M[gi[:, None] == cidx[None, :]] = -9
        top = np.argpartition(-M, 10, axis=1)[:, :10]
        for a, xi in enumerate(gi):
            xr = idmap[(xi, d0)]
            for b in top[a]:
                c_ = M[a, b]
                if c_ < 0.3:
                    continue
                pi = cidx[b]
                ea = byI.get(pi)
                if ea is None:
                    continue
                k = np.searchsorted(ea, d0 + 2, "left")
                if k >= len(ea):
                    continue
                ep = ea[k]
                if (cal.sd64[ep] - cal.sd64[d0]).astype("timedelta64[D]").astype(int) > 45:
                    continue
                rows.append((idmap[(pi, ep)], d0, xr, c_))
    L = pd.DataFrame(rows, columns=["pid", "d0", "xid", "corr"])
    L.to_pickle(p)
    return L


def gen_corr(EV, L):
    R = EV["R"].to_numpy()
    xi = EV["i"].to_numpy()
    L = L.sort_values(["pid", "d0"])
    pid = L["pid"].to_numpy()
    b = np.nonzero(np.r_[True, pid[1:] != pid[:-1], True])[0] if len(L) else []
    d0, xid = L["d0"].to_numpy(), L["xid"].to_numpy()
    for s, e in zip(b[:-1], b[1:]):
        yield int(pid[s]), d0[s:e], R[xid[s:e]], xi[xid[s:e]]


# ------------------------------------------------------------------ signal engine
def run_engine(gen, EV, cal, syms, O, C, DVm, spyi, label, thrs=THRS):
    SO, SCl = O[spyi], C[spyi]
    evi, eve, evsic = EV["i"].to_numpy(), EV["e"].to_numpy(), EV["sic3"].to_numpy()
    evR, evsd = EV["R"].to_numpy(), EV["sicdesc"].to_numpy()
    cnt = {t: dict(fired=0, short_time=0, fail_liq=0, traded=0) for t in thrs}
    npeer_events = 0
    rows = []
    for pid, d0s, Rs, xs in gen:
        pi, ep = evi[pid], eve[pid]
        npeer_events += 1
        cum = np.cumsum(Rs)
        n = np.arange(1, len(Rs) + 1)
        S_ = cum / n
        last = np.r_[d0s[1:] != d0s[:-1], True]
        Sd, td, nd = S_[last], d0s[last], n[last]
        for thr in thrs:
            hit = np.abs(Sd) >= thr
            if not hit.any():
                continue
            cnt[thr]["fired"] += 1
            m = int(np.argmax(hit))
            t, s, npr = int(td[m]), float(Sd[m]), int(nd[m])
            entry = t + 1
            exit_ = min(ep - 1, entry + MAXHOLD - 1)
            if exit_ - entry + 1 < 2:
                cnt[thr]["short_time"] += 1
                continue
            dv = DVm[pi, entry - 1]
            o_, c_prev = O[pi, entry], C[pi, entry - 1]
            if not (np.isfinite(dv) and dv >= 10e6 and c_prev >= 5 and np.isfinite(o_) and np.isfinite(C[pi, exit_])
                    and np.isfinite(SO[entry]) and np.isfinite(SCl[exit_])):
                cnt[thr]["fail_liq"] += 1
                continue
            cnt[thr]["traded"] += 1
            k = exit_ - entry + 1
            row = dict(thr=thr, pid=pid, sym=syms[pi], sic3=evsic[pid], sicdesc=evsd[pid], trig=t, entry=entry, exit=exit_, e=ep,
                       k=k, S=s, dir=1 if s > 0 else -1, npeers=npr, dvol=float(dv),
                       own_R=float(evR[pid]),
                       peers=";".join(f"{syms[xs[q]]}:{Rs[q] * 100:+.1f}%" for q in range(min(npr, 8))) + ("..." if npr > 8 else ""))
            for h in (1, 3, 5, 0):
                hh = k if h == 0 else min(h, k)
                x = exit_ if h == 0 else entry + hh - 1
                cx, sx = C[pi, x], SCl[x]
                row[f"raw_{h}"] = cx / o_ - 1 if np.isfinite(cx) else np.nan
                row[f"ab_{h}"] = (cx / o_ - 1) - (sx / SO[entry] - 1) if np.isfinite(cx) and np.isfinite(sx) else np.nan
                row[f"sess_{h}"] = hh
            rows.append(row)
    T = pd.DataFrame(rows)
    log(f"engine[{label}]: P events with peers {npeer_events:,}; " + "; ".join(f"{t:.0%}: {cnt[t]}" for t in thrs))
    return T, cnt, npeer_events


def add_cost(T, cal):
    T = T.copy()
    T["liq"] = pd.cut(T["dvol"], [10e6, 25e6, 100e6, np.inf], labels=LIQB, right=False).astype(str)
    T["base"] = T["liq"].map(BASE_COST)
    T["date"] = pd.to_datetime(cal.sd64[T["entry"].to_numpy()])
    T["period"] = np.where(T["date"] < SPLIT, "disc", "conf")
    T["side"] = np.where(T["dir"] > 0, "long", "short")
    T["day"] = T["entry"]
    qd = pd.to_datetime(cal.sd64[T["e"].to_numpy()])
    T["iq"] = T["sic3"] + "_" + qd.year.astype(str) + "Q" + qd.quarter.astype(str)
    for h in (1, 3, 5, 0):
        fixed = (T["base"] + ENTRY_EXTRA + FEES) / 1e4
        bor = np.where(T["dir"] < 0, BORROW * T[f"sess_{h}"] / 1e4, 0.0)
        T[f"gross_{h}"] = T["dir"] * T[f"ab_{h}"]
        T[f"graw_{h}"] = T["dir"] * T[f"raw_{h}"]
        T[f"cost_{h}"] = fixed + bor
        T[f"net_{h}"] = T[f"gross_{h}"] - T[f"cost_{h}"]
        T[f"nraw_{h}"] = T[f"graw_{h}"] - T[f"cost_{h}"]
    T["own_dir"] = T["dir"] * T["own_R"]
    return T


# ------------------------------------------------------------------ tables
def stat_row(g, h=0, raw=False):
    gc = f"graw_{h}" if raw else f"gross_{h}"
    nc = f"nraw_{h}" if raw else f"net_{h}"
    n, mg, sg = cl_mean(g[gc], g["day"])
    _, mn, sn = cl_mean(g[nc], g["day"])
    _, _, sq = cl_mean(g[nc], g["iq"])
    x = g[nc].to_numpy()
    return dict(n=n, gross_bps=mg * 1e4, net_bps=mn * 1e4, t_gross=tv(mg, sg), t_net=tv(mn, sn), t_net_iq=tv(mn, sq),
                hit_net=float((x > 0).mean()) if len(x) else np.nan, med_net_bps=float(np.median(x)) * 1e4 if len(x) else np.nan,
                clusters_day=g["day"].nunique(), clusters_iq=g["iq"].nunique())


def headline(T, thr, h=0, raw=False):
    rows = []
    for per in ("disc", "conf"):
        for sd in ("long", "short", "pooled"):
            g = T[(T["thr"] == thr) & (T["period"] == per)]
            if sd != "pooled":
                g = g[g["side"] == sd]
            rows.append(dict(period=per, side=sd, **stat_row(g, h, raw)))
    return pd.DataFrame(rows)


def fmt_tab(df):
    d = df.copy()
    for c in ("gross_bps", "net_bps", "med_net_bps"):
        if c in d:
            d[c] = d[c].map(lambda v: f"{v:+.1f}")
    for c in ("t_gross", "t_net", "t_net_iq"):
        if c in d:
            d[c] = d[c].map(lambda v: f"{v:+.2f}")
    if "hit_net" in d:
        d["hit_net"] = d["hit_net"].map(lambda v: f"{v:.0%}")
    return d.drop(columns=[c for c in ("clusters_day", "clusters_iq") if c in d])


# ------------------------------------------------------------------ portfolio
def simulate2(T, O, C, si, S_end, cal, start, longonly=False, hedge=False, maxpos=10):
    spyi = si["SPY"]
    tr = T[(T["thr"] == PRIMARY) & (T["period"] == "conf")]
    if longonly:
        tr = tr[tr["dir"] > 0]
    tr = tr.assign(_r=np.random.default_rng(SEED).random(len(tr))).sort_values(["entry", "_r"])
    w = 1.0 / maxpos
    L = cal.S + 2
    pnl, nl, nsh, npos = np.zeros(L), np.zeros(L), np.zeros(L), np.zeros(L)
    SO, SC = O[spyi], C[spyi]
    openx, ntr, nskip = [], 0, 0
    for r in tr.itertuples():
        openx = [x for x in openx if x >= r.entry]
        if len(openx) >= maxpos:
            nskip += 1
            continue
        pi = si[r.sym]
        prev_c, prev_s = None, None
        for d in range(r.entry, r.exit + 1):
            if d == r.entry:
                ret = C[pi, d] / O[pi, d] - 1
                sret = SC[d] / SO[d] - 1
            else:
                ret = C[pi, d] / C[pi, d - 1] - 1
                sret = SC[d] / SC[d - 1] - 1
            if not np.isfinite(ret):
                ret = 0.0
            if not np.isfinite(sret):
                sret = 0.0
            if hedge:
                ret -= sret
            pnl[d] += w * r.dir * ret
            nl[d] += w * (r.dir > 0)
            nsh[d] += w * (r.dir < 0)
            npos[d] += 1
            if r.dir < 0:
                pnl[d] -= w * BORROW / 1e4
        pnl[r.entry] -= w * (r.base + ENTRY_EXTRA + FEES) / 1e4
        openx.append(r.exit)
        ntr += 1
    s = pnl[start:S_end + 1]
    eq = np.cumprod(1 + s)
    years = (cal.sd64[S_end] - cal.sd64[start]).astype("timedelta64[D]").astype(int) / 365.25
    sd = s.std()
    return dict(trades=ntr, skipped_cap=nskip, trades_per_year=ntr / years, years=years,
                ann_arith=s.mean() * 252, ann_compound=eq[-1] ** (1 / years) - 1,
                sharpe=s.mean() / sd * np.sqrt(252) if sd > 0 else np.nan,
                maxdd=(eq / np.maximum.accumulate(eq) - 1).min(), worst_day=s.min(), avg_open=npos[start:S_end + 1].mean(),
                avg_long_exp=nl[start:S_end + 1].mean(), avg_short_exp=nsh[start:S_end + 1].mean(),
                avg_net_exp=(nl - nsh)[start:S_end + 1].mean(), days_invested=float((npos[start:S_end + 1] > 0).mean())), s


# ------------------------------------------------------------------ main
def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    RES.mkdir(exist_ok=True)
    cal = Cal()
    syms, si, O, C, V = load_panel(cal)
    spyi = si["SPY"]
    S_end = int(np.nonzero(np.isfinite(C[spyi]))[0].max())
    log(f"panel {len(syms)} symbols, last SPY session {cal.sdates[S_end]}")
    fl = pd.read_csv(DATA / "filings_8k.csv.gz", keep_default_na=False, usecols=["sym", "cik"]).drop_duplicates("sym")
    SIC = load_sic(fl)
    EV, DVm, fun = build_events(cal, syms, si, C, V, SIC)
    log("events", fun)
    fun["announcers with a 3-digit SIC"] = int((EV["ann"] & (EV["sic3"] != "")).sum())
    fun["earnings events with a 3-digit SIC"] = int((EV["sic3"] != "").sum())

    groups = primary_groups(EV)
    T1, c1, ne1 = run_engine(gen_primary(EV, cal, groups), EV, cal, syms, O, C, DVm, spyi, "primary SIC3")
    T1 = add_cost(T1, cal)
    L = corr_links(EV, cal, C, DVm, si)
    log(f"corr links {len(L):,}")
    T2, c2, ne2 = run_engine(gen_corr(EV, L), EV, cal, syms, O, C, DVm, spyi, "corr peers")
    T2 = add_cost(T2, cal)
    T3, c3, ne3 = run_engine(gen_primary(EV, cal, groups, placebo=True), EV, cal, syms, O, C, DVm, spyi, "placebo")
    T3 = add_cost(T3, cal)
    T1.assign(construction="sic3").to_csv(RES / "earnings_transfer_signals.csv", index=False)
    T2.assign(construction="corr").to_csv(RES / "earnings_transfer_signals_corr.csv", index=False)
    T3.assign(construction="placebo").to_csv(RES / "earnings_transfer_signals_placebo.csv", index=False)

    out = []
    W = out.append
    W("# Earnings information transfer: do not-yet-reported industry peers drift after the first reporters' reaction?\n")
    W("Cache-only study (daily bars 2018-10..2026-11, ~4.4k currently listed US tickers, 8-K 2.02 acceptance times, current SIC). "
      "Re-run: `.venv/bin/python scripts/earnings_transfer_study.py`. Design is pre-specified in the script docstring; nothing was tuned "
      "after seeing returns. Anything labelled EXPLORATORY is not part of the pre-specified test.\n")

    # ---------------- funnel
    W("## 1. Funnel\n")
    fr = [(k, f"{v:,}") for k, v in fun.items()]
    fr += [("P earnings events with >= 1 early SIC3 peer in window", f"{ne1:,}")]
    for thr in THRS:
        c = c1[thr]
        fr += [(f"thr {thr:.0%}: first trigger exists", f"{c['fired']:,}"),
               (f"thr {thr:.0%}: skipped, < 2 sessions left at entry", f"{c['short_time']:,}"),
               (f"thr {thr:.0%}: skipped, P fails $10M / $5 / price-data check at entry", f"{c['fail_liq']:,}"),
               (f"thr {thr:.0%}: TRADES", f"{c['traded']:,}")]
    W(md(pd.DataFrame(fr, columns=["step", "count"])))
    W(f"\nSecondary (correlation peers): P events with >= 1 early corr peer {ne2:,}; trades "
      + ", ".join(f"{t:.0%}: {c2[t]['traded']:,}" for t in THRS) + f". Placebo: P events with a random-industry peer set {ne3:,}; trades "
      + ", ".join(f"{t:.0%}: {c3[t]['traded']:,}" for t in THRS) + ".\n")

    # ---------------- frequency
    W("## 2. How often it fires (primary: SIC3, threshold 3%)\n")
    P3 = T1[T1["thr"] == PRIMARY]
    qs = P3.groupby(P3["date"].dt.to_period("Q")).size()
    full = qs[(qs.index >= pd.Period("2019Q4")) & (qs.index <= pd.Period("2026Q3"))]
    W(f"Trades per calendar quarter of entry (2019Q4-2026Q3, {len(full)} quarters): mean {full.mean():.0f}, median {full.median():.0f}, "
      f"min {full.min()}, max {full.max()}. Per threshold, total trades / mean per quarter: "
      + ", ".join(f"{t:.0%}: {int((T1['thr'] == t).sum()):,} / {(T1[T1['thr'] == t].groupby(T1[T1['thr'] == t]['date'].dt.to_period('Q')).size()).reindex(full.index, fill_value=0).mean():.0f}" for t in THRS) + ".")
    W(f"\nMedian holding period (sessions, entry open to exit close, inclusive): {P3['k'].median():.0f} "
      f"(mean {P3['k'].mean():.1f}; share capped at 15 sessions {(P3['k'] == MAXHOLD).mean():.0%}). Mean number of early peers at trigger: {P3['npeers'].mean():.1f} (median {P3['npeers'].median():.0f}). "
      f"Direction split: long {(P3['dir'] > 0).mean():.0%} / short {(P3['dir'] < 0).mean():.0%}. Discovery trades {int((P3['period'] == 'disc').sum()):,}, confirmation {int((P3['period'] == 'conf').sum()):,}.\n")
    qtab = full.rename("trades").reset_index().rename(columns={"date": "quarter"})
    qtab["quarter"] = qtab["quarter"].astype(str)
    qtab.to_csv(RES / "earnings_transfer_per_quarter.csv", index=False)

    # ---------------- headline
    W("## 3. Headline: primary rule (threshold 3%, SIC3 peers), entry open -> exit close, SPY-abnormal\n")
    W("bps per trade. Net = gross - costs (30/20/12 bps by liquidity + 5 entry + 2 fees, shorts +3 bps/session). t clustered by entry day; "
      "`t_net_iq` clustered by industry-quarter. `disc` = entry < 2024-01-01.\n")
    HL = headline(T1, PRIMARY)
    HL.to_csv(RES / "earnings_transfer_headline.csv", index=False)
    W(md(fmt_tab(HL)))
    HR = headline(T1, PRIMARY, raw=True)
    W("\nSame trades, RAW (unhedged) stock returns (what the portfolio below actually earns):\n")
    W(md(fmt_tab(HR)))
    W("\n### Horizons (first 1 / 3 / 5 sessions; truncated at exit when the hold is shorter), pooled and by side\n")
    hz = []
    for h in (1, 3, 5, 0):
        for per in ("disc", "conf"):
            for sd in ("long", "short", "pooled"):
                g = P3[P3["period"] == per]
                if sd != "pooled":
                    g = g[g["side"] == sd]
                hz.append(dict(horizon=("full hold" if h == 0 else f"first {h}"), period=per, side=sd, **stat_row(g, h)))
    HZ = pd.DataFrame(hz)
    HZ.to_csv(RES / "earnings_transfer_horizons.csv", index=False)
    W(md(fmt_tab(HZ)))
    W("\n### Own earnings reaction in the signal direction (NOT tradable; for context only)\n")
    own = []
    for per in ("disc", "conf"):
        for sd in ("long", "short", "pooled"):
            g = P3[P3["period"] == per]
            if sd != "pooled":
                g = g[g["side"] == sd]
            n, m, s = cl_mean(g["own_dir"], g["day"])
            own.append(dict(period=per, side=sd, n=n, own_reaction_bps=f"{m * 1e4:+.1f}", t=f"{tv(m, s):+.2f}"))
    W(md(pd.DataFrame(own)))

    # ---------------- thresholds
    W("\n## 4. Thresholds (secondary) and correlation-peer construction (secondary), full hold, pooled and by side\n")
    th = []
    for name, TT in (("SIC3", T1), ("corr", T2)):
        for thr in THRS:
            for per in ("disc", "conf"):
                for sd in ("pooled", "long", "short"):
                    g = TT[(TT["thr"] == thr) & (TT["period"] == per)]
                    if sd != "pooled":
                        g = g[g["side"] == sd]
                    th.append(dict(construction=name, thr=f"{thr:.0%}", period=per, side=sd, **stat_row(g)))
    TH = pd.DataFrame(th)
    TH.to_csv(RES / "earnings_transfer_thresholds.csv", index=False)
    W(md(fmt_tab(TH)))

    # ---------------- cells
    W("\n## 5. Cells: direction x threshold x liquidity bucket (SIC3 construction)\n")
    cells = []
    for sd in ("long", "short"):
        for thr in THRS:
            for lq in LIQB:
                gd = T1[(T1["thr"] == thr) & (T1["side"] == sd) & (T1["liq"] == lq)]
                a, b = gd[gd["period"] == "disc"], gd[gd["period"] == "conf"]
                ra, rb = stat_row(a), stat_row(b)
                cells.append(dict(cell=f"{sd} / {thr:.0%} / {lq}", **{k + "_d": v for k, v in ra.items()},
                                  **{k + "_c": v for k, v in rb.items()}))
    CE = pd.DataFrame(cells)
    CE["p_d"] = CE["t_net_d"].map(pval1)
    CE["bh"] = bh(CE["p_d"].fillna(1).to_numpy())
    CE.to_csv(RES / "earnings_transfer_cells.csv", index=False)
    surv = CE[CE["bh"]]
    W(f"Cells examined: **{len(CE)}** (2 directions x 3 thresholds x 3 liquidity buckets; the thresholds are nested, so effective independent tests are fewer). "
      f"Expected false positives at one-sided p < 0.10 BH level: about {0.1 * len(CE):.1f} if all were null-but-selected at 10% FDR. "
      f"Benjamini-Hochberg 10% survivors in discovery (one-sided p of NET t, entry-day clustered): **{len(surv)}**.\n")
    ct = pd.DataFrame({"cell": CE["cell"], "n_d": CE["n_d"], "net_d": CE["net_bps_d"].map("{:+.1f}".format),
                       "t_net_d": CE["t_net_d"].map("{:+.2f}".format), "BH": np.where(CE["bh"], "BH", ""),
                       "n_c": CE["n_c"], "gross_c": CE["gross_bps_c"].map("{:+.1f}".format),
                       "net_c": CE["net_bps_c"].map("{:+.1f}".format), "t_net_c": CE["t_net_c"].map("{:+.2f}".format)})
    W(md(ct))
    if len(surv):
        W("\nBH survivors and their confirmation read-off (no re-selection):\n")
        for _, r in surv.iterrows():
            W(f"- {r['cell']}: discovery net {r['net_bps_d']:+.1f} bps (t {r['t_net_d']:+.2f}, n {r['n_d']}); confirmation net {r['net_bps_c']:+.1f} bps "
              f"(t {r['t_net_c']:+.2f}, n {r['n_c']}) -> {'confirms (net>0, t>1.5)' if r['net_bps_c'] > 0 and r['t_net_c'] > 1.5 else 'does not confirm'}")
    else:
        W("\nNo cell survives BH 10% in discovery, so there is nothing to confirm.")

    # ---------------- placebo
    W("\n## 6. Placebo: early peers drawn from a random different SIC3 (seeded)\n")
    pl = []
    for thr in THRS:
        for per in ("disc", "conf"):
            g = T3[(T3["thr"] == thr) & (T3["period"] == per)]
            pl.append(dict(thr=f"{thr:.0%}", period=per, side="pooled", **stat_row(g)))
    PLd = pd.DataFrame(pl)
    PLd.to_csv(RES / "earnings_transfer_placebo.csv", index=False)
    W(md(fmt_tab(PLd)))

    # ---------------- portfolio
    W("\n## 7. Portfolio simulation, confirmation period, primary rule\n")
    start = int(np.searchsorted(cal.sd64, np.datetime64("2024-01-01"), "left"))
    W(f"Window: {cal.sdates[start]} to {cal.sdates[S_end]} (all sessions, zero P&L on idle days). 1/10 of capital per position, max 10, no leverage, "
      "no dollar-neutrality, unhedged stock returns, costs and borrow as above; ties on entry day broken by a seeded shuffle; "
      "positions skipped when 10 are open.\n")
    pr = []
    series = {}
    for name, kw in (("long+short", {}), ("long-only", dict(longonly=True)),
                     ("EXPLORATORY long+short, SPY-hedged (hedge cost ignored)", dict(hedge=True))):
        m, s = simulate2(T1, O, C, si, S_end, cal, start, **kw)
        series[name] = s
        pr.append(dict(variant=name, trades=m["trades"], skipped_cap=m["skipped_cap"], trades_per_year=f"{m['trades_per_year']:.0f}",
                       ann_arith=f"{m['ann_arith']:.1%}", ann_compound=f"{m['ann_compound']:.1%}", sharpe=f"{m['sharpe']:.2f}",
                       max_dd=f"{m['maxdd']:.1%}", worst_day=f"{m['worst_day']:.2%}", avg_open=f"{m['avg_open']:.2f}",
                       avg_long_exp=f"{m['avg_long_exp']:.0%}", avg_short_exp=f"{m['avg_short_exp']:.0%}", avg_net_exp=f"{m['avg_net_exp']:+.0%}"))
    PF = pd.DataFrame(pr)
    PF.to_csv(RES / "earnings_transfer_portfolio.csv", index=False)
    W(md(PF))
    pd.DataFrame({"date": cal.sd64[start:S_end + 1], **{k: v for k, v in series.items()}}).to_csv(
        RES / "earnings_transfer_portfolio_daily.csv", index=False)

    # ---------------- recent signals
    W("\n## 8. Ten most recent primary signals (illustration)\n")
    rec = P3.sort_values(["entry", "pid"]).tail(10).iloc[::-1]
    rt = pd.DataFrame({"trigger day": pd.to_datetime(cal.sd64[rec["trig"].to_numpy()]).strftime("%Y-%m-%d"),
                       "P": rec["sym"], "industry": rec["sic3"] + " " + rec["sicdesc"].str[:28],
                       "early peers: reaction": rec["peers"], "S": (rec["S"] * 100).map("{:+.1f}%".format), "dir": rec["side"],
                       "sessions": rec["k"], "gross abn (bps)": (rec["gross_0"] * 1e4).map("{:+.0f}".format),
                       "net (bps)": (rec["net_0"] * 1e4).map("{:+.0f}".format),
                       "P own earnings reaction, signed (not tradable)": (rec["own_dir"] * 1e4).map("{:+.0f}".format)})
    W(md(rt))

    # ---------------- verdict
    d = HL[(HL["period"] == "disc") & (HL["side"] == "pooled")].iloc[0]
    c = HL[(HL["period"] == "conf") & (HL["side"] == "pooled")].iloc[0]
    ok1 = d["t_net"] > 2.5
    ok2 = c["net_bps"] > 0 and c["t_net"] > 1.5
    W("\n## 9. Verdict against the pre-specified bar\n")
    W(f"Primary rule pooled: discovery net {d['net_bps']:+.1f} bps, t {d['t_net']:+.2f} (need > 2.5): **{'PASS' if ok1 else 'FAIL'}**; "
      f"confirmation net {c['net_bps']:+.1f} bps, t {c['t_net']:+.2f} (need net > 0 and t > 1.5): **{'PASS' if ok2 else 'FAIL'}**. "
      f"=> **{'ESTABLISHED' if ok1 and ok2 else 'NOT ESTABLISHED'}**.\n")
    W("## 10. Caveats\n")
    W("- **Survivorship**: only tickers currently listed on NYSE/Nasdaq/NYSE American (delisted and renamed companies are absent, about half of the candidate CIKs); "
      "peers that later failed are missing, which thins industries and can bias both R and the drift of survivors.\n"
      "- **SIC codes are today's**, not historical; reclassified companies are mapped to their current industry. Blank-check/holding SICs add noise.\n"
      "- **2.02 timing is the 8-K filing time, not the press-release time.** Releases often precede the 8-K by minutes to hours (sometimes the filing is the next morning). "
      "Consequently d0 can be assigned a session too late (a release at 16:05 whose 8-K is accepted 16:40 is correctly d0+1 anyway, but a release at 15:00 filed at 17:00 gets d0 = next day, "
      "so R then measures two days of reaction, including the actual reaction day) and R can include pre-filing movement. This makes R a noisy/too-wide measure but does not create look-ahead for P: "
      "S is computed only from sessions whose close is at or after the acceptance time of the peer filing, and P is entered at the next session's open, so every input was public before the entry.\n"
      "- **Confirmation period is not fully fresh**: 2024-2026 data were seen in earlier project studies (not for this hypothesis).\n"
      "- Other: split-adjusted prices (adjustment=all) make the $5 and dollar-volume screens slightly off for old dates; the daily open print is not a guaranteed fill (5 bps allowance); "
      "abnormal returns assume beta 1 and ignore SPY hedge costs; the correlation-peer construction uses a zero-fill standardisation (approximate correlations); "
      "quarter-end clustering of reports means signals overlap heavily within a few days.\n")
    (RES / "earnings_transfer.md").write_text("\n".join(out))
    log("report written")
    print("\nHEADLINE\n", fmt_tab(HL).to_string())
    print(PF.to_string())


if __name__ == "__main__":
    main()
