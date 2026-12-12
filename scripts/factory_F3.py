#!/usr/bin/env python
"""Hypothesis factory F3 (free-form): PATIENT event drift (60 sessions) after disclosures, cache only, no network.

Run:  .venv/bin/python scripts/factory_F3.py --stage events   (event tables + counts only, no returns)
      .venv/bin/python scripts/factory_F3.py --stage run      (returns; pre-registration in results/factory_F3_prereg.md)
Inputs (read-only): data/edgar_pilot/daily (daily o/c/v), data/edgar_pilot/filings_8k.csv.gz, data/edgar_pilot/sub/*.json.
Outputs: data/factory_F3/ (cache), results/factory_F3.md, results/factory_F3_*.csv.
LOCKBOX: every price / filing dated >= 2026-09-01 is dropped at load; nothing is computed on those dates.
"""
import argparse
import glob
import json
import os
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "edgar_pilot"
CACHE = ROOT / "data" / "factory_F3"
RES = ROOT / "results"
NY = "America/New_York"
LOCK = pd.Timestamp("2026-09-01")
SPLIT = pd.Timestamp("2024-01-01")
START = pd.Timestamp("2019-01-01")
H = 60
SEED = 11
EXCH = {"NYSE", "Nasdaq", "NYSE American", "NYSE MKT", "NYSE Amex"}
NONROUTINE = {"1.01", "1.02", "1.03", "2.01", "2.03", "2.04", "2.05", "2.06", "3.01", "3.02", "3.03", "4.01", "4.02",
              "5.01", "5.02", "5.03"}
CACHE.mkdir(parents=True, exist_ok=True)


def log(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------ calendar / panel
class Cal:
    def __init__(self):
        import exchange_calendars as xcals
        s = xcals.get_calendar("XNYS").schedule.loc["2018-10-01":"2026-08-31"]
        self.sdates = s.index.date
        self.dts = pd.to_datetime(pd.Series(self.sdates)).to_numpy()
        to_ns = lambda x: pd.DatetimeIndex(x).tz_convert("UTC").tz_localize(None).as_unit("ns").asi8
        self.so, self.sc = to_ns(s["open"]), to_ns(s["close"])
        self.dmap = {d: i for i, d in enumerate(self.sdates)}
        self.S = len(self.sdates)

    def info_session(self, ts_ns):
        """session whose prices first reflect a filing accepted at ts (UTC ns): same session if during regular hours,
        else the next session."""
        t = np.asarray(ts_ns, np.int64)
        jr = np.searchsorted(self.so, t, "right") - 1
        reg = (jr >= 0) & (t < self.sc[np.clip(jr, 0, self.S - 1)])
        jn = np.searchsorted(self.so, t, "right")
        return np.where(reg, jr, jn)


def load_panel(cal):
    p = CACHE / "panel.npz"
    if p.exists():
        z = np.load(p, allow_pickle=True)
        return z["syms"], z["O"], z["C"], z["V"]
    files = sorted((DATA / "daily").glob("b_*.csv.gz"))
    df = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
    d = pd.to_datetime(df["t"], utc=True).dt.tz_convert(NY).dt.date
    df = df[pd.to_datetime(d) < LOCK]  # LOCKBOX dropped at load
    df["j"] = d[df.index].map(cal.dmap)
    df = df.dropna(subset=["j"]).drop_duplicates(["sym", "j"])
    syms = np.array(sorted(df["sym"].unique()))
    si = {s: k for k, s in enumerate(syms)}
    O, C, V = (np.full((len(syms), cal.S), np.nan) for _ in range(3))
    r, c = df["sym"].map(si).to_numpy(), df["j"].astype(int).to_numpy()
    O[r, c], C[r, c], V[r, c] = df["o"].to_numpy(), df["c"].to_numpy(), df["v"].to_numpy()
    np.savez_compressed(p, syms=syms, O=O, C=C, V=V)
    return syms, O, C, V


# ------------------------------------------------------------------ filings
def pick_ticker(d):
    for t, e in zip(d.get("tickers") or [], d.get("exchanges") or []):
        if e in EXCH and re.fullmatch(r"[A-Z]{1,5}", t or ""):
            return t
    return None


def load_subs():
    """All filings 2019-01-01..2026-08-31 of the universe CIKs (recent + page files): cik, sym, sic, form, ts, acc."""
    p = CACHE / "subs.csv.gz"
    if p.exists():
        return pd.read_csv(p, keep_default_na=False, dtype={"acc": str, "sic": str})
    rows = []
    for f in sorted(glob.glob(str(DATA / "sub" / "CIK??????????.json"))):
        d = json.load(open(f))
        sym = pick_ticker(d)
        if not sym:
            continue
        cik = int(d["cik"])
        sic = d.get("sic") or ""
        parts = [d["filings"]["recent"]]
        for x in d["filings"].get("files", []):
            q = DATA / "sub" / x["name"]
            if q.exists():
                parts.append(json.load(open(q)))
        for r in parts:
            for fm, acc, at, it in zip(r["form"], r["accessionNumber"], r["acceptanceDateTime"], r["items"]):
                if fm in ("SC 13D", "SCHEDULE 13D", "NT 10-K", "NT 10-Q", "424B4", "8-K") and at[:10] >= "2019-01-01":
                    rows.append((cik, sym, sic, fm, at, acc, it))
    df = pd.DataFrame(rows, columns=["cik", "sym", "sic", "form", "at", "acc", "items"])
    df["ts"] = pd.to_datetime(df["at"], utc=True).dt.tz_localize(None).dt.as_unit("ns").astype("int64")
    df = df[pd.to_datetime(df["at"].str[:10]) < LOCK].drop_duplicates("acc")
    df.to_csv(p, index=False, compression="gzip")
    return df


def build_events(cal, syms):
    """One row per (hypothesis, symbol, info session). Uses only filing metadata (no prices)."""
    si = {s: k for k, s in enumerate(syms)}
    S = load_subs()
    S = S[S["sym"].isin(si)].copy()
    S["i"] = S["sym"].map(si)
    S["j"] = cal.info_session(S["ts"].to_numpy(np.int64))
    S = S[(S["j"] >= 0) & (S["j"] < cal.S)]
    S["sic"] = pd.to_numeric(S["sic"], errors="coerce")
    fin = S["sic"].between(6000, 6799)
    ev = []
    # 8-K from the audited pilot file (items, UTC acceptance)
    F = pd.read_csv(DATA / "filings_8k.csv.gz", keep_default_na=False)
    F = F[F["sym"].isin(si)].copy()
    F["i"] = F["sym"].map(si)
    F["j"] = cal.info_session(F["ts"].to_numpy(np.int64))
    F = F[(F["j"] >= 0) & (F["j"] < cal.S)]
    F["it"] = F["items"].map(lambda s: set(x for x in s.replace(" ", "").split(",") if x) - {"9.01"})
    sicmap = S.drop_duplicates("i").set_index("i")["sic"]
    F["fin"] = F["i"].map(sicmap).between(6000, 6799)
    # H1/H2 earnings: 8-K with 2.02
    e = F[F["it"].map(lambda s: "2.02" in s)][["i", "j"]].drop_duplicates()
    ev.append(e.assign(h="EARN"))
    # H3 distress disclosures: NT 10-K / NT 10-Q, 8-K 4.02, 8-K 3.01
    a = S[S["form"].isin(["NT 10-K", "NT 10-Q"])][["i", "j"]]
    b = F[F["it"].map(lambda s: bool(s & {"4.02", "3.01"}))][["i", "j"]]
    ev.append(pd.concat([a, b]).drop_duplicates().assign(h="DISTRESS"))
    # H4 activist / blockholder 13D initial (not self-filed; serial-filer CIKs excluded)
    d13 = S[S["form"].isin(["SC 13D", "SCHEDULE 13D"])].copy()
    d13 = d13[d13["acc"].str[:10].astype(int) != d13["cik"]]
    nper = d13.groupby("i").size()
    d13 = d13[d13["i"].map(nper) <= 10]
    ev.append(d13[["i", "j"]].drop_duplicates().assign(h="13D"))
    # H5 equity financing: 8-K item 3.02 or 424B4, non-financial SIC
    a = F[F["it"].map(lambda s: "3.02" in s) & ~F["fin"]][["i", "j"]]
    b = S[(S["form"] == "424B4") & ~fin][["i", "j"]]
    ev.append(pd.concat([a, b]).drop_duplicates().assign(h="DILUTE"))
    # H6 drip cluster: info session of the 3rd non-routine 8-K within a trailing 20-session window
    nr = F[F["it"].map(lambda s: bool(s & NONROUTINE))][["i", "j"]].drop_duplicates().sort_values(["i", "j"])
    out = []
    for i, g in nr.groupby("i"):
        js = g["j"].to_numpy()
        for k in range(2, len(js)):
            if js[k] - js[k - 2] <= 19:
                out.append((i, js[k]))
    ev.append(pd.DataFrame(out, columns=["i", "j"]).assign(h="DRIP"))
    E = pd.concat(ev, ignore_index=True)
    E["date"] = cal.dts[E["j"].to_numpy()]
    return E


# ------------------------------------------------------------------ trades
def liq_tier(dv):
    return np.select([dv >= 100e6, dv >= 25e6, dv >= 10e6, dv >= 5e6], [">100M", "25-100M", "10-25M", "5-10M"], "lt5M")


LEG = {">100M": 4.0, "25-100M": 4.0, "10-25M": 15.0, "5-10M": 25.0}  # bps per auction leg incl. 1 bp fee
BORROW = 3.0  # bps per night held short
SPEC = {  # hypothesis -> (min dv20, direction rule)
    "H1_EARN_UP_LONG": dict(src="EARN", mindv=25e6, side="long"),
    "H2_EARN_DN_SHORT": dict(src="EARN", mindv=25e6, side="short"),
    "H3_DISTRESS_SHORT": dict(src="DISTRESS", mindv=5e6, side="short"),
    "H4_13D_LONG": dict(src="13D", mindv=5e6, side="long"),
    "H5_DILUTE_SHORT": dict(src="DILUTE", mindv=5e6, side="short"),
    "H6_DRIP_SHORT": dict(src="DRIP", mindv=25e6, side="short"),
}


def make_trades(E, P, cal, shift=0):
    """Entry: opening auction of session j+1 (j = information session); exit: closing auction of session j+H.
    One trade per symbol per hypothesis while a position is open (signals during an open hold are ignored).
    shift != 0 moves every signal session by `shift` sessions (placebo)."""
    O, C, sO, sC, dv20, prevC = P["O"], P["C"], P["sO"], P["sC"], P["dv20"], P["prevC"]
    S = cal.S
    rows = []
    for name, sp in SPEC.items():
        e = E[E["h"] == sp["src"]][["i", "j"]].drop_duplicates()
        e = e.assign(j=e["j"] + shift)
        e = e[(e["j"] >= 1) & (e["j"] + H < S)].sort_values(["i", "j"])
        i, j = e["i"].to_numpy(), e["j"].to_numpy()
        je, jx = j + 1, j + H
        with np.errstate(invalid="ignore", divide="ignore"):
            # earnings reaction: abnormal close(j-1) -> close(j), known at the close of j (before entry at j+1 open)
            R = (C[i, j] / C[i, j - 1] - 1) - (sC[j] / sC[j - 1] - 1)
            gross = (C[i, jx] / O[i, je] - 1) - (sC[jx] / sO[je] - 1)
        d = pd.DataFrame(dict(h=name, i=i, j=j, je=je, jx=jx, R=R, dv=dv20[i, je], pc=C[i, j], gross=gross))
        d = d[(d["dv"] >= sp["mindv"]) & (d["pc"] >= 5) & np.isfinite(d["gross"]) & (O[i, je] > 0)]
        if sp["src"] == "EARN":
            d = d[d["R"] >= 0.04] if sp["side"] == "long" else d[d["R"] <= -0.04]
        # non-overlap per symbol
        keep, last = [], {}
        for k, (ii, jj) in enumerate(zip(d["i"].to_numpy(), d["j"].to_numpy())):
            if jj + 1 > last.get(ii, -1):
                keep.append(k)
                last[ii] = jj + H
        d = d.iloc[keep].copy()
        sgn = 1.0 if sp["side"] == "long" else -1.0
        d["tier"] = liq_tier(d["dv"].to_numpy())
        d["cost"] = 2 * np.array([LEG[t] for t in d["tier"]], float) + (BORROW * (H - 1) if sgn < 0 else 0.0)
        d["gross"] = sgn * d["gross"] * 1e4
        d["net"] = d["gross"] - d["cost"]
        d["side"] = sgn
        rows.append(d)
    T = pd.concat(rows, ignore_index=True)
    T["edate"] = cal.dts[T["je"].to_numpy()]
    T["year"] = pd.DatetimeIndex(T["edate"]).year
    T["per"] = np.where(T["edate"] < np.datetime64(SPLIT), "DISC", "CONF")
    return T


def prep_prices(cal):
    syms, O, C, V = load_panel(cal)
    si = {s: k for k, s in enumerate(syms)}
    sp = si["SPY"]
    dv = C * V
    dv20 = pd.DataFrame(dv.T).rolling(20, min_periods=15).median().shift(1).to_numpy().T  # sessions j-20..j-1
    prevC = np.full_like(C, np.nan)
    prevC[:, 1:] = C[:, :-1]
    return syms, dict(O=O, C=C, sO=O[sp], sC=C[sp], dv20=dv20, prevC=prevC, sp=sp)


def stage_events():
    cal = Cal()
    syms, P = prep_prices(cal)
    E = build_events(cal, syms)
    E.to_csv(CACHE / "events.csv.gz", index=False, compression="gzip")
    E["year"] = pd.DatetimeIndex(E["date"]).year
    log("raw signal counts by year:\n", E.pivot_table(index="h", columns="year", values="i", aggfunc="size"))
    T = make_trades(E, P, cal)
    log("TRADES (after filters, non-overlap) by year (counts only):\n",
        T.pivot_table(index="h", columns="year", values="i", aggfunc="size"))
    log("tiers:\n", T.groupby(["h", "tier"]).size().unstack())


# ------------------------------------------------------------------ statistics
def cl_t(x, g):
    x = np.asarray(x, float)
    m = np.isfinite(x)
    x, g = x[m], np.asarray(g)[m]
    n = len(x)
    if n < 10:
        return n, np.nan, np.nan
    mu = x.mean()
    e = np.bincount(pd.factorize(g)[0], weights=x - mu)
    G = len(e)
    se = np.sqrt((e ** 2).sum() * G / (G - 1)) / n
    return n, mu, mu / se


def nw_t(r, lags=H):
    r = np.asarray(r, float)
    r = r[np.isfinite(r)]
    n = len(r)
    if n < 50:
        return np.nan, np.nan
    mu = r.mean()
    e = r - mu
    v = (e @ e) / n
    for L in range(1, min(lags, n - 1) + 1):
        v += 2 * (1 - L / (lags + 1)) * (e[L:] @ e[:-L]) / n
    return mu, mu / np.sqrt(v / n)


def daily_abn(P):
    O, C, sO, sC = P["O"], P["C"], P["sO"], P["sC"]
    with np.errstate(invalid="ignore", divide="ignore"):
        A = np.full_like(C, np.nan)
        A[:, 1:] = (C[:, 1:] / C[:, :-1] - 1) - (sC[1:] / sC[:-1] - 1)[None, :]
        A0 = (C / O - 1) - (sC / sO - 1)[None, :]
    return np.nan_to_num(A), np.nan_to_num(A0)


def ct_series(T, A, A0, S):
    """calendar-time equal-weight daily net return series over sessions with >= 1 open trade."""
    sm, ct = np.zeros(S), np.zeros(S)
    for i, je, jx, sg, cost, tier in zip(T["i"], T["je"], T["jx"], T["side"], T["cost"], T["tier"]):
        leg = LEG[tier]
        r = np.empty(jx - je + 1)
        r[0] = A0[i, je]
        r[1:] = A[i, je + 1:jx + 1]
        r = sg * r * 1e4
        r[0] -= leg
        r[-1] -= leg
        if sg < 0:
            r[1:] -= BORROW
        sm[je:jx + 1] += r
        ct[je:jx + 1] += 1
    with np.errstate(invalid="ignore"):
        return np.where(ct > 0, sm / ct, np.nan), ct


def bench_drift(P, cal):
    """mean 60-session SPY-abnormal open(j+1)->close(j+60) of all eligible symbol-days (every 5th session)."""
    O, C, sO, sC, dv = P["O"], P["C"], P["sO"], P["sC"], P["dv20"]
    S = cal.S
    j = np.arange(21, S - H - 1, 5)
    with np.errstate(invalid="ignore", divide="ignore"):
        g = (C[:, j + H] / O[:, j + 1] - 1) - (sC[j + H] / sO[j + 1] - 1)[None, :]
    d = dv[:, j + 1]
    ok = np.isfinite(g) & (C[:, j] >= 5)
    ok[P["sp"]] = False
    per = np.where(cal.dts[j + 1] < np.datetime64(SPLIT), "DISC", "CONF")
    out = {}
    for lab, mn in (("ge25M", 25e6), ("ge5M", 5e6)):
        for pr in ("DISC", "CONF"):
            m = ok & (d >= mn) & (per == pr)[None, :]
            out[(lab, pr)] = float(np.nanmean(g[m]) * 1e4)
    return out


def shifted(T, P, cal, k):
    O, C, sO, sC = P["O"], P["C"], P["sO"], P["sC"]
    d = T.copy()
    d["je"], d["jx"] = d["je"] + k, d["jx"] + k
    d = d[(d["je"] >= 1) & (d["jx"] < cal.S)]
    i, je, jx = d["i"].to_numpy(), d["je"].to_numpy(), d["jx"].to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        g = (C[i, jx] / O[i, je] - 1) - (sC[jx] / sO[je] - 1)
    d["gross"] = d["side"] * g * 1e4
    d["net"] = d["gross"] - d["cost"]
    d = d[np.isfinite(d["net"])]
    d["edate"] = cal.dts[d["je"].to_numpy()]
    d["per"] = np.where(d["edate"] < np.datetime64(SPLIT), "DISC", "CONF")
    return d


def portfolio(T, P, cal, A, A0, hedged=True):
    """CONFIRMATION, max 10 slots of 1/10 capital, time order; daily net equity returns."""
    O, C, sO, sC = P["O"], P["C"], P["sO"], P["sC"]
    rng = np.random.default_rng(SEED)
    T = T.assign(u=rng.random(len(T)), aR=-T["R"].abs().fillna(0)).sort_values(["je", "aR", "u"])
    S = cal.S
    port = np.zeros(S)
    busy = []  # exit sessions of open slots
    act = np.zeros(S, bool)
    ntr = 0
    with np.errstate(invalid="ignore", divide="ignore"):
        Ar = np.nan_to_num(np.where(np.isfinite(C[:, 1:] / C[:, :-1]), C[:, 1:] / C[:, :-1] - 1, 0))
        A0r = np.nan_to_num(C / O - 1)
    for r in T.itertuples():
        busy = [x for x in busy if x >= r.je]
        if len(busy) >= 10:
            continue
        busy.append(r.jx)
        ntr += 1
        leg = LEG[r.tier]
        x = np.empty(r.jx - r.je + 1)
        if hedged:
            x[0] = A0[r.i, r.je]
            x[1:] = A[r.i, r.je + 1:r.jx + 1]
        else:
            x[0] = A0r[r.i, r.je]
            x[1:] = Ar[r.i, r.je:r.jx]
        x = r.side * x
        x[0] -= leg / 1e4
        x[-1] -= leg / 1e4
        if r.side < 0:
            x[1:] -= BORROW / 1e4
        port[r.je:r.jx + 1] += 0.1 * x
        act[r.je:r.jx + 1] = True
    first = T["je"].min()
    last = T["jx"].max()
    r = port[first:last + 1]
    yrs = len(r) / 252
    eq = np.cumprod(1 + r)
    dd = (eq / np.maximum.accumulate(eq) - 1).min()
    return dict(trades=ntr, ann_arith=r.mean() * 252, ann_comp=eq[-1] ** (1 / yrs) - 1,
                sharpe=r.mean() / r.std() * np.sqrt(252) if r.std() > 0 else np.nan, maxdd=dd, worst_day=r.min(),
                days_active=int(act[first:last + 1].sum()), days=len(r))


def stage_run():
    cal = Cal()
    syms, P = prep_prices(cal)
    E = pd.read_csv(CACHE / "events.csv.gz")
    T = make_trades(E, P, cal)
    T.to_csv(CACHE / "trades.csv.gz", index=False, compression="gzip")
    A, A0 = daily_abn(P)
    BD = bench_drift(P, cal)
    rows, yrs_rows, plc_rows = [], [], []
    for h, sp in SPEC.items():
        Th = T[T["h"] == h]
        blab = "ge25M" if sp["mindv"] >= 25e6 else "ge5M"
        sgn = 1 if sp["side"] == "long" else -1
        res = {"h": h}
        for per in ("DISC", "CONF"):
            d = Th[Th["per"] == per]
            n, mg, tg = cl_t(d["gross"], d["edate"])
            _, mn, tn = cl_t(d["net"], d["edate"])
            ser, _ = ct_series(d, A, A0, cal.S)
            mct, tct = nw_t(ser)
            res.update({f"{per}_n": n, f"{per}_gross": mg, f"{per}_t_gross": tg, f"{per}_net": mn, f"{per}_t_ed": tn,
                        f"{per}_t_ct": tct, f"{per}_ct_bps_day": mct, f"{per}_bench_signed": sgn * BD[(blab, per)]})
        ym = {}
        for y in range(2019, 2026):
            d = Th[Th["year"] == y]
            ym[y] = d["net"].mean() if len(d) else np.nan
            yrs_rows.append(dict(h=h, year=y, n=len(d), gross=d["gross"].mean(), net=d["net"].mean()))
        res["years_pos"] = int(sum(v > 0 for v in ym.values() if np.isfinite(v)))
        res["PASS"] = bool(res["DISC_net"] > 0 and min(res["DISC_t_ed"], res["DISC_t_ct"]) > 3.0 and res["CONF_net"] > 0
                           and min(res["CONF_t_ed"], res["CONF_t_ct"]) > 2.0 and res["years_pos"] >= 5)
        for k in (120, -120):
            pl = shifted(Th, P, cal, k)
            for per in ("DISC", "CONF"):
                d = pl[pl["per"] == per]
                n, m, t = cl_t(d["net"], d["edate"])
                plc_rows.append(dict(h=h, shift=k, per=per, n=n, gross=d["gross"].mean(), net=m, t_ed=t))
        rows.append(res)
    R = pd.DataFrame(rows)
    Y = pd.DataFrame(yrs_rows)
    PL = pd.DataFrame(plc_rows)
    tiers = T.groupby(["h", "per", "tier"]).agg(n=("net", "size"), gross=("gross", "mean"), net=("net", "mean")).reset_index()
    R.to_csv(RES / "factory_F3_results.csv", index=False)
    Y.to_csv(RES / "factory_F3_years.csv", index=False)
    PL.to_csv(RES / "factory_F3_placebo.csv", index=False)
    tiers.to_csv(RES / "factory_F3_tiers.csv", index=False)
    # POST-HOC diagnostic (added after seeing results; not part of the bar): outlier sensitivity
    rob = T.groupby(["h", "per"])["gross"].agg(
        n="size", mean="mean", median="median",
        wins1=lambda x: x.clip(x.quantile(.01), x.quantile(.99)).mean(), hit=lambda x: (x > 0).mean()).reset_index()
    rob.to_csv(RES / "factory_F3_robust_posthoc.csv", index=False)
    log(rob.round(2))
    port = []
    for h in R.loc[R["PASS"], "h"]:
        Th = T[(T["h"] == h) & (T["per"] == "CONF")]
        for hed in (True, False):
            port.append(dict(h=h, hedged=hed, **portfolio(Th, P, cal, A, A0, hed)))
    PO = pd.DataFrame(port)
    PO.to_csv(RES / "factory_F3_portfolio.csv", index=False)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 40)
    log(R.round(2).T)
    log(Y.pivot(index="h", columns="year", values="net").round(0))
    log(PL.round(1))
    log(tiers.round(0))
    log(BD)
    log(PO)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="run")
    a = ap.parse_args()
    if a.stage == "events":
        stage_events()
    else:
        stage_run()
