#!/usr/bin/env python
"""Gap x 8-K news study (study #3) on the FULL daily-bar population + audit reproductions for studies #1/#2.

Run (cache only, no network):  .venv/bin/python scripts/gap_news_study.py
Inputs: data/edgar_pilot/daily (Alpaca SIP daily bars, adjustment=all), data/edgar_pilot/filings_8k.csv.gz (8-K acceptance
times, UTC), data/edgar_pilot/minute + results/edgar_pilot_events.csv (audit only).
Outputs: results/gap_news.md, results/gap_news_*.csv

PRE-REGISTERED DESIGN (fixed before any outcome was computed; hypothesis: Chan 2003, news gaps continue, no-news gaps revert)
Panel: every (symbol, trading day) 2019-01-01..2026-11-20 with prior-20-session median dollar volume (close x volume, >=15
  valid sessions, days j-20..j-1) >= 1M USD, prior close >= 2 USD, valid open today and valid close yesterday.
Gap: G = (open/prev_close - 1) - (SPY open/SPY prev_close - 1). Buckets on |G|: 2-4%, 4-7%, 7-12%, >12%; up and down separately.
NEWS: an 8-K for the symbol accepted in [previous session close, this session open) (exchange calendar, DST-aware; half days
  use the 13:00 close). Item group from the union of items of those filings (9.01 ignored):
  earnings = items subset of {2.02, 7.01} and contains 2.02; first-disclosure = contains any of 5.02 1.01 4.02 3.01 1.03 2.05
  2.06 3.02 2.01 and NOT 2.02; other = everything else (incl. 2.02 combined with other items).
NO-NEWS control: same bucket, and no 8-K by the company whose information day (acceptance session if during regular hours,
  else next session) lies within +/-3 trading days. (This already excludes every 8-K 2.02 within +/-3 days; a sensitivity
  also drops days with an 8-K 2.02 within +/-5 days to catch the 4-business-day filing lag.) Days that are neither are unused.
  "No 8-K" is NOT "no news": wire releases, analyst actions, sector news, 10-Q/10-K, Form 4, etc. are all in the control.
  That contaminates the control with news gaps and biases NEWS-minus-CONTROL toward zero.
Outcomes (abnormal = stock minus SPY over the same interval, beta 1, simple returns), all multiplied by sign(G):
  open-entry:  open D0 -> close D0, D+1, D+3, D+5, D+10 (the daily open print is NOT a realistic fill)
  close-entry: close D0 -> close D+1, D+3, D+5, D+10 (realistic: MOC order, signal known at the open)
Costs (round trip): liquidity 1-5M 80 bps, 5-25M 40, 25-100M 20, >100M 10.
Statistics: means with standard errors clustered by trading day; difference NEWS - CONTROL with the same day clustering
  (influence functions of both arms summed per day). DISCOVERY < 2024-01-01 <= CONFIRMATION.
Cells: period x direction x gap bucket x liquidity (all + 4) x item group (all + 3) x outcome (9).
Selection in DISCOVERY: N>=200 in both arms, NEWS arm net mean (gross - cost) > 0 and day-clustered t of the NEWS net
  mean > 3. Expected false positives = cells examined x P(t>3)=0.00135. Confirmation read-off for exactly those cells.
Tradable rule (only if a cell survives both periods), CONFIRMATION only: enter at the close of the gap day, hold to the
  cell horizon, equal weight 1/10, max 10 concurrent (ties broken by a seeded shuffle), costs as above at entry; short
  side adds 5%/yr borrow and excludes prev close < 5 USD; long-only and short-only separately; +1 day delayed variant.
Placebo: each NEWS (symbol, day) is moved to K=10 random other eligible days of the same symbol in the same calendar year
  (never a real NEWS day); PLACEBO - CONTROL must be ~0 per bucket.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edgar_event_study as ees  # noqa: E402  (calendar, paths; no network at import)

ROOT = ees.ROOT
DATA = ees.DATA
RES = ees.RES
NY = ees.NY
SEED = 7
EV_START, EV_END, SPLIT = ees.EV_START, ees.EV_END, ees.SPLIT
GB_EDGES = [0.02, 0.04, 0.07, 0.12, np.inf]
GB_LAB = ["2-4%", "4-7%", "7-12%", ">12%"]
LIQ_EDGES, LIQ_LAB, COST_BPS = ees.LIQ_EDGES, ees.LIQ_LAB, ees.COST_BPS
FD_ITEMS = {"5.02", "1.01", "4.02", "3.01", "1.03", "2.05", "2.06", "3.02", "2.01"}
OUT_OPEN = ["o0", "o1", "o3", "o5", "o10"]
OUT_CLOSE = ["c1", "c3", "c5", "c10"]
OUTS = OUT_OPEN + OUT_CLOSE
ONAME = {"o0": "open->close D0", "o1": "open->D+1", "o3": "open->D+3", "o5": "open->D+5", "o10": "open->D+10",
         "c1": "close->D+1", "c3": "close->D+3", "c5": "close->D+5", "c10": "close->D+10"}
HOLD = {"c1": 1, "c3": 3, "c5": 5, "c10": 10}
P_T3 = 0.0013499
MARK = "<!-- GENERATED TABLES BELOW (scripts/gap_news_study.py) -->"
md = ees.nes.md
log = ees.log


# ------------------------------------------------------------------ statistics
def cl_mean(x, g):
    """mean, day-clustered SE."""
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


def cl_diff(xa, ga, xb, gb):
    """mean(a) - mean(b) with SE clustered on the union of groups."""
    xa, xb = np.asarray(xa, float), np.asarray(xb, float)
    ma, mb = np.isfinite(xa), np.isfinite(xb)
    xa, ga, xb, gb = xa[ma], np.asarray(ga)[ma], xb[mb], np.asarray(gb)[mb]
    na, nb = len(xa), len(xb)
    if na < 2 or nb < 2:
        return np.nan, np.nan
    d = xa.mean() - xb.mean()
    codes, _ = pd.factorize(np.concatenate([ga, gb]))
    w = np.concatenate([(xa - xa.mean()) / na, -(xb - xb.mean()) / nb])
    e = np.bincount(codes, weights=w)
    G = len(e)
    se = np.sqrt((e ** 2).sum() * G / max(G - 1, 1))
    return d, se


def tval(m, s):
    return m / s if s and np.isfinite(s) and s > 0 else np.nan


# ------------------------------------------------------------------ data
def load_panel(cal):
    files = sorted((DATA / "daily").glob("b_*.csv.gz"))
    df = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
    df["j"] = pd.to_datetime(df["t"], utc=True).dt.tz_convert(NY).dt.date.map(cal.dmap)
    df = df.dropna(subset=["j"]).drop_duplicates(["sym", "j"])
    syms = np.array(sorted(df["sym"].unique()))
    si = {s: k for k, s in enumerate(syms)}
    n, S = len(syms), cal.S
    O, C, V = (np.full((n, S), np.nan) for _ in range(3))
    r, c = df["sym"].map(si).to_numpy(), df["j"].astype(int).to_numpy()
    O[r, c], C[r, c], V[r, c] = df["o"].to_numpy(), df["c"].to_numpy(), df["v"].to_numpy()
    return syms, si, O, C, V


def load_filings(cal, si):
    f = pd.read_csv(DATA / "filings_8k.csv.gz", keep_default_na=False)
    f = f[f["sym"].isin(si)].copy()
    t = f["ts"].to_numpy(np.int64)
    jr = np.searchsorted(cal.so, t, "right") - 1
    reg = (jr >= 0) & (t < cal.sc[np.clip(jr, 0, cal.S - 1)])
    jn = np.searchsorted(cal.so, t, "right")
    f["i"] = f["sym"].map(si).to_numpy()
    f["reg"] = reg
    f["jinfo"] = np.where(reg, jr, jn)  # session whose prices first reflect the filing
    f["jnews"] = np.where(reg, -1, jn)  # pre-open news day (accepted after previous close, before this open)
    f["is202"] = f["items"].str.contains("2.02", regex=False)
    return f[(f["jinfo"] >= 0) & (f["jinfo"] < cal.S)]


def item_group(items):
    it = set(x for x in items.replace(" ", "").split(",") if x) - {"9.01"}
    if "2.02" in it and it <= {"2.02", "7.01"}:
        return "earnings"
    if (it & FD_ITEMS) and "2.02" not in it:
        return "first-disclosure"
    return "other"


def build(cal):
    syms, si, O, C, V = load_panel(cal)
    n, S = O.shape
    sp = si["SPY"]
    sO, sC = O[sp], C[sp]
    log(f"panel symbols {n}, sessions {S}")
    dv = C * V
    dv20 = pd.DataFrame(dv.T).rolling(20, min_periods=15).median().shift(1).to_numpy().T
    prevC = np.full_like(C, np.nan)
    prevC[:, 1:] = C[:, :-1]
    sprev = np.r_[np.nan, sC[:-1]]
    days = pd.to_datetime(pd.Series(cal.sdates))
    inwin = ((days >= EV_START.tz_localize(None)) & (days < EV_END.tz_localize(None))).to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        G = (O / prevC - 1) - (sO / sprev - 1)[None, :]
        elig = (dv20 >= 1e6) & (prevC >= 2) & np.isfinite(O) & (O > 0) & np.isfinite(G) & inwin[None, :]
    elig[sp] = False
    F = load_filings(cal, si)
    near = np.zeros((n, S), bool)
    near202_5 = np.zeros((n, S), bool)
    for d in range(-3, 4):
        jj = F["jinfo"].to_numpy() + d
        ok = (jj >= 0) & (jj < S)
        near[F["i"].to_numpy()[ok], jj[ok]] = True
    F2 = F[F["is202"]]
    for d in range(-5, 6):
        jj = F2["jinfo"].to_numpy() + d
        ok = (jj >= 0) & (jj < S)
        near202_5[F2["i"].to_numpy()[ok], jj[ok]] = True
    near_past = np.zeros((n, S), bool)  # fixed design: 8-K information day in [j-3, j] (no look-ahead)
    for d in range(0, 4):
        jj = F["jinfo"].to_numpy() + d
        ok = (jj >= 0) & (jj < S)
        near_past[F["i"].to_numpy()[ok], jj[ok]] = True
    Fn = F[F["jnews"] >= 0]
    news_items = Fn.groupby(["i", "jnews"])["items"].agg(lambda s: ",".join(s)).reset_index()
    news = np.zeros((n, S), bool)
    news[news_items["i"].to_numpy(), news_items["jnews"].to_numpy()] = True
    grp = {(a, b): item_group(s) for a, b, s in zip(news_items["i"], news_items["jnews"], news_items["items"])}
    P = dict(syms=syms, si=si, O=O, C=C, V=V, sO=sO, sC=sC, sprev=sprev, dv20=dv20, prevC=prevC, G=G, elig=elig,
             near=near, near_past=near_past, near202_5=near202_5, news=news, grp=grp, F=F)
    # symbol-year mean of each UNSIGNED abnormal outcome over all eligible days (any gap): removes the symbol's own drift
    # versus SPY (size/beta/benchmark mismatch) from signed outcomes. Uses same-year future data: scientific only, not tradable.
    yr = np.array([d.year for d in cal.sdates])
    P["yr"] = yr
    jj = np.arange(S)
    full = outcomes(P, np.repeat(np.arange(n), S), np.tile(jj, n), S, extra=False)
    mu = {}
    for o in OUTS:
        M = full[o].reshape(n, S)
        M = np.where(elig & np.isfinite(M), M, np.nan)
        mu[o] = np.full((n, yr.max() + 1), np.nan)
        for y in np.unique(yr):
            with np.errstate(invalid="ignore"), __import__("warnings").catch_warnings():
                __import__("warnings").simplefilter("ignore")
                mu[o][:, y] = np.nanmean(M[:, yr == y], axis=1)
        mu[o] = np.nan_to_num(mu[o])
    P["mu"] = mu
    P["drift"] = {o: {per: float(np.nanmean(full[o].reshape(n, S)[elig & (((yr < 2024) if per == "DISC" else (yr >= 2024))[None, :])]))
                      for per in ("DISC", "CONF")} for o in ("o0", "c1", "c5", "c10")}
    return P


def outcomes(P, i, j, S, extra=True):
    """signed-later; returns dict of unsigned abnormal outcome arrays for rows (i, j)."""
    O, C, sO, sC = P["O"], P["C"], P["sO"], P["sC"]
    out = {}
    o0, so0, c0, sc0 = O[i, j], sO[j], C[i, j], sC[j]
    with np.errstate(invalid="ignore", divide="ignore"):
        out["o0"] = (c0 / o0 - 1) - (sc0 / so0 - 1)
        for h in (1, 3, 5, 10):
            jh = np.minimum(j + h, S - 1)
            ok = (j + h) < S
            ch, sch = np.where(ok, C[i, jh], np.nan), np.where(ok, sC[jh], np.nan)
            out[f"o{h}"] = (ch / o0 - 1) - (sch / so0 - 1)
            out[f"c{h}"] = (ch / c0 - 1) - (sch / sc0 - 1)
            if not extra:
                continue
            # one-day-delayed close entry (robustness): close D+1 -> close D+1+h
            j1, j1h = np.minimum(j + 1, S - 1), np.minimum(j + 1 + h, S - 1)
            ok1 = (j + 1 + h) < S
            out[f"d{h}"] = np.where(ok1, (C[i, j1h] / C[i, j1] - 1) - (sC[j1h] / sC[j1] - 1), np.nan)
            out[f"raw_c{h}"] = ch / c0 - 1
            out[f"raw_d{h}"] = np.where(ok1, C[i, j1h] / C[i, j1] - 1, np.nan)
    return out


def rows_frame(P, cal, i, j, arm):
    G = P["G"][i, j]
    df = pd.DataFrame({"i": i, "j": j, "sym": P["syms"][i], "G": G, "dv20": P["dv20"][i, j], "prevc": P["prevC"][i, j],
                       "arm": arm})
    df["s"] = np.sign(G)
    df["dir"] = np.where(G > 0, "up", "down")
    df["gb"] = pd.cut(np.abs(G), GB_EDGES, labels=GB_LAB, right=False).astype(str)
    df["liq"] = pd.cut(df["dv20"], LIQ_EDGES, labels=LIQ_LAB, right=False).astype(str)
    df["cost"] = df["liq"].map(COST_BPS).astype(float) / 1e4
    df["period"] = np.where(pd.to_datetime(pd.Series(cal.sdates[j])) < pd.Timestamp("2024-01-01"), "DISC", "CONF")
    df["grp"] = [P["grp"].get((a, b), "") for a, b in zip(i, j)] if arm == "news" else ""
    oc = outcomes(P, i, j, cal.S)
    for k, v in oc.items():
        df[k] = v if k.startswith("raw") else df["s"].to_numpy() * v
    yy = P["yr"][j]
    for o in OUTS:
        df[o + "_dm"] = df["s"].to_numpy() * (oc[o] - P["mu"][o][i, yy])
    return df


# ------------------------------------------------------------------ audit reproductions
def audit(P, cal):
    """Reproduce and decompose the non-zero placebo of study #2."""
    out = {}
    O, C, sO, sC, prevC, sprev = P["O"], P["C"], P["sO"], P["sC"], P["prevC"], P["sprev"]
    n, S = O.shape
    days = pd.to_datetime(pd.Series(cal.sdates))
    inwin = ((days >= EV_START.tz_localize(None)) & (days < EV_END.tz_localize(None))).to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        r0 = (O / prevC - 1) - (sO / sprev - 1)[None, :]
        oc = (C / O - 1) - (sC / sO - 1)[None, :]
        c1 = np.full_like(C, np.nan)
        c1[:, :-1] = (C[:, 1:] / C[:, :-1] - 1) - (sC[1:] / sC[:-1] - 1)[None, :]
        cc = (C / prevC - 1) - (sC / sprev - 1)[None, :]
        ov1 = np.full_like(C, np.nan)  # close D0 -> open D+1 and open D+1 -> close D+1
        id1 = np.full_like(C, np.nan)
        ov1[:, :-1] = (O[:, 1:] / C[:, :-1] - 1) - (sO[1:] / sC[:-1] - 1)[None, :]
        id1[:, :-1] = (C[:, 1:] / O[:, 1:] - 1) - (sC[1:] / sO[1:] - 1)[None, :]
    base = inwin[None, :] & np.isfinite(r0) & np.isfinite(oc)
    base[P["si"]["SPY"]] = False
    liq = np.where(np.isfinite(P["dv20"]), np.digitize(np.nan_to_num(P["dv20"]), [1e6, 5e6, 25e6, 100e6]), 0)  # 0 = <1M or nan
    pb = np.digitize(prevC, [5, 20])
    jday = np.broadcast_to(np.arange(S)[None, :], O.shape)
    rows = []
    # (a) junior's open-entry placebo: |gap|>=1%, sign(gap) x open->close D0 (any day, no news conditioning)
    for lab, msk in [("all symbol-days (no liquidity filter)", base),
                     ("dollar vol >= 1M", base & (liq >= 1))] + \
                    [(f"liq {LIQ_LAB[k - 1]}", base & (liq == k)) for k in range(1, 5)] + \
                    [(f"price {pl}", base & (liq >= 1) & (pb == k)) for k, pl in enumerate(["<5", "5-20", ">20"])]:
        m = msk & (np.abs(r0) >= 0.01)
        x = (np.sign(r0) * oc)[m]
        nn, mu, se = cl_mean(x, jday[m])
        rows.append(("A: sign(gap) x open->close D0, |gap|>=1%", lab, nn, mu * 1e4, tval(mu, se)))
    # (b) junior's close-entry placebo: |close-to-close|>=1%, sign x close->close D+1; split overnight / next-day intraday
    bc = inwin[None, :] & np.isfinite(cc) & np.isfinite(c1) & (np.abs(cc) >= 0.01)
    bc[P["si"]["SPY"]] = False
    for lab, msk in [("all symbol-days", bc), ("dollar vol >= 1M", bc & (liq >= 1))] + \
                    [(f"liq {LIQ_LAB[k - 1]}", bc & (liq == k)) for k in range(1, 5)] + \
                    [(f"price {pl}", bc & (liq >= 1) & (pb == k)) for k, pl in enumerate(["<5", "5-20", ">20"])]:
        for comp, arr in (("close->close D+1", c1), ("  of which close->open D+1", ov1), ("  of which open->close D+1", id1)):
            x = (np.sign(cc) * arr)[msk]
            nn, mu, se = cl_mean(x, jday[msk])
            rows.append((f"B: sign(D0 close-to-close) x {comp}", lab, nn, mu * 1e4, tval(mu, se)))
    out["placebo_repro"] = pd.DataFrame(rows, columns=["test", "subset", "N", "mean bps", "t (day-clustered)"])

    # (c) minute-bar decomposition on study-2 measured events (non-regular sessions): which open print?
    ev = pd.read_csv(RES / "edgar_pilot_events.csv")
    ev = ev[ev["session"] != "regular"]
    si = P["si"]
    recs = []
    for j, g in ev.groupby("ej"):
        mdd = ees.load_minute_day(cal.sdates[j])
        SP = mdd.get("SPY")
        if SP is None:
            continue
        so = int(cal.so[j])

        def px(A, t):
            k = np.searchsorted(A.st, t, "left")
            return A.op[k] if k < A.n and A.st[k] - t <= 10 * ees.MINUTE else np.nan
        sp0, sp5 = px(SP, so), px(SP, so + 5 * ees.MINUTE)
        for r in g.itertuples():
            A = mdd.get(r.sym)
            if A is None or r.sym not in si:
                continue
            i = si[r.sym]
            recs.append((r.sym, j, prevC[i, j], O[i, j], px(A, so), px(A, so + 5 * ees.MINUTE), C[i, j], sprev[j], sO[j], sp0,
                         sp5, sC[j], r.dvol))
    M = pd.DataFrame(recs, columns=["sym", "j", "pc", "od", "o1m", "o5m", "c0", "spc", "sod", "so1m", "so5m", "sc0", "dvol"])
    M = M.dropna()
    M["gap_d"] = (M["od"] / M["pc"] - 1) - (M["sod"] / M["spc"] - 1)
    M["gap_5"] = (M["o5m"] / M["pc"] - 1) - (M["so5m"] / M["spc"] - 1)
    M["dev_open"] = (M["od"] / M["o1m"] - 1)
    rows = []
    m = M["gap_d"].abs() >= 0.01
    s = np.sign(M["gap_d"])
    for lab, x in [("sign(daily-open gap) x [daily open -> close]", s * ((M.c0 / M.od - 1) - (M.sc0 / M.sod - 1))),
                   ("sign(daily-open gap) x [09:30 1-min bar open -> close]", s * ((M.c0 / M.o1m - 1) - (M.sc0 / M.so1m - 1))),
                   ("sign(daily-open gap) x [09:35 bar open -> close]", s * ((M.c0 / M.o5m - 1) - (M.sc0 / M.so5m - 1))),
                   ("sign(daily-open gap) x [daily open -> 09:35 bar open]", s * ((M.o5m / M.od - 1) - (M.so5m / M.sod - 1)))]:
        nn, mu, se = cl_mean(x[m], M["j"][m])
        rows.append((lab, nn, mu * 1e4, tval(mu, se)))
    m5 = M["gap_5"].abs() >= 0.01
    x = np.sign(M["gap_5"]) * ((M.c0 / M.o5m - 1) - (M.sc0 / M.so5m - 1))
    nn, mu, se = cl_mean(x[m5], M["j"][m5])
    rows.append(("study-2 definition: sign(gap to 09:35) x [09:35 -> close]", nn, mu * 1e4, tval(mu, se)))
    out["open_decomp"] = pd.DataFrame(rows, columns=["same events (8-K days, non-regular sessions), |gap|>=1%", "N", "mean bps",
                                                     "t"])
    out["open_dev"] = dict(n=len(M), equal=float((M["dev_open"].abs() < 1e-9).mean()),
                           med_abs_bps=float(M["dev_open"].abs().median() * 1e4),
                           p90_abs_bps=float(M["dev_open"].abs().quantile(0.9) * 1e4))
    return out


# ------------------------------------------------------------------ cells
def cell_table(R, periods=("DISC", "CONF"), suf=""):
    """news vs control for every cell."""
    rows = []
    N_ = R[R["arm"] == "news"]
    C_ = R[R["arm"] == "ctrl"]
    for per in periods:
        Np, Cp = N_[N_["period"] == per], C_[C_["period"] == per]
        for (dr, gb), Ng in Np.groupby(["dir", "gb"]):
            Cg0 = Cp[(Cp["dir"] == dr) & (Cp["gb"] == gb)]
            for liq in ["all"] + LIQ_LAB:
                Nl = Ng if liq == "all" else Ng[Ng["liq"] == liq]
                Cl = Cg0 if liq == "all" else Cg0[Cg0["liq"] == liq]
                for grp in ["all", "earnings", "first-disclosure", "other"]:
                    Nx = Nl if grp == "all" else Nl[Nl["grp"] == grp]
                    if len(Nx) < 2:
                        continue
                    for o in OUTS:
                        a = Nx[o + suf].to_numpy()
                        b = Cl[o + suf].to_numpy()
                        na, ma, sa = cl_mean(a, Nx["j"].to_numpy())
                        nb, mb, sb = cl_mean(b, Cl["j"].to_numpy())
                        netv = a - Nx["cost"].to_numpy()
                        _, mn, sn = cl_mean(netv, Nx["j"].to_numpy())
                        d, sd = cl_diff(a, Nx["j"].to_numpy(), b, Cl["j"].to_numpy())
                        rows.append(dict(period=per, dir=dr, gb=gb, liq=liq, grp=grp, out=o, n_news=na, news=ma, t_news=tval(ma, sa),
                                         news_net=mn, t_news_net=tval(mn, sn), cost=Nx["cost"].mean(), n_ctrl=nb, ctrl=mb,
                                         t_ctrl=tval(mb, sb), diff=d, t_diff=tval(d, sd)))
    return pd.DataFrame(rows)


def placebo(P, cal, K=10):
    rng = np.random.default_rng(SEED)
    elig, news = P["elig"], P["news"]
    ni, nj = np.nonzero(elig & news)
    yr = np.array([d.year for d in cal.sdates])
    pool_i, pool_j = np.nonzero(elig & ~news)
    pool = pd.DataFrame({"i": pool_i, "j": pool_j, "y": yr[pool_j]})
    ev = pd.DataFrame({"i": ni, "y": yr[nj]})
    cnt = ev.groupby(["i", "y"]).size()
    pi, pj = [], []
    for (i, y), g in pool.groupby(["i", "y"]):
        m = cnt.get((i, y), 0)
        if m == 0:
            continue
        pick = rng.choice(g["j"].to_numpy(), size=m * K, replace=True)
        pi.append(np.full(len(pick), i))
        pj.append(pick)
    pi, pj = np.concatenate(pi), np.concatenate(pj)
    keep = np.abs(P["G"][pi, pj]) >= 0.02
    return pi[keep], pj[keep], len(ni)


def placebo_table(PL, R, ctrl, suf):
    Rc = R[R["arm"] == ctrl]
    Rn = R[R["arm"] == "news"]
    prow = []
    for per in ("ALL", "DISC", "CONF"):
        for (dr, gb), g in PL.groupby(["dir", "gb"]):
            pm = (lambda d: d) if per == "ALL" else (lambda d: d[d["period"] == per])
            g = pm(g)
            c = pm(Rc[(Rc["dir"] == dr) & (Rc["gb"] == gb)])
            nr = pm(Rn[(Rn["dir"] == dr) & (Rn["gb"] == gb)])
            for o in ("o0", "c1", "c5", "c10"):
                d, sd = cl_diff(g[o + suf], g["j"], c[o + suf], c["j"])
                dn, sdn = cl_diff(nr[o + suf], nr["j"], c[o + suf], c["j"])
                prow.append(dict(period=per, dir=dr, gb=gb, out=o, n_plac=len(g), plac=np.nanmean(g[o + suf]),
                                 ctrl=np.nanmean(c[o + suf]), plac_minus_ctrl=d, t_plac=tval(d, sd), news_minus_ctrl=dn,
                                 t_news=tval(dn, sdn)))
    PT = pd.DataFrame(prow)
    pooled = {}
    for o in ("o0", "c1", "c5", "c10"):
        sub = PT[(PT.period == "ALL") & (PT.out == o)]
        w = sub["n_plac"] / sub["n_plac"].sum()
        pooled[o] = float((w * sub["plac_minus_ctrl"]).sum())
    nsig = int((PT[PT.period == "ALL"]["t_plac"].abs() > 2).sum())
    return PT, pooled, nsig


# ------------------------------------------------------------------ simulation
def simulate(T, S, years, maxpos=10, seed=SEED):
    """T: DataFrame with j (entry index), k (hold days), dirn (+1/-1), cost, path (list of cumulative returns at d=1..k)."""
    if not len(T):
        return None
    rng = np.random.default_rng(seed)
    T = T.assign(_r=rng.random(len(T))).sort_values(["j", "_r"])
    w = 1.0 / maxpos
    pnl = np.zeros(S + 12)
    open_exit, done = [], []
    for r in T.itertuples():
        open_exit = [x for x in open_exit if x > r.j]
        if len(open_exit) >= maxpos:
            continue
        path = np.asarray(r.path, float)
        if not np.isfinite(path[-1]):
            continue
        prev = 0.0
        for d in range(1, r.k + 1):
            v = path[d - 1] if np.isfinite(path[d - 1]) else prev
            pnl[r.j + d] += w * r.dirn * (v - prev)
            prev = v
        pnl[r.j] -= w * r.cost
        open_exit.append(r.j + r.k)
        done.append(r.dirn * path[-1] - r.cost)
    if not done:
        return None
    lo, hi = int(T["j"].min()), int(T["j"].max()) + int(T["k"].max()) + 1
    s = pnl[lo:hi]
    eq = np.cumprod(1 + s)
    done = np.array(done)
    top = np.sort(done)[::-1][:max(1, int(np.ceil(0.05 * len(done))))]
    return dict(trades=len(done), per_year=len(done) / years, mean_net_bps=done.mean() * 1e4, hit=(done > 0).mean(),
                ann_ret=s.mean() * 252, cagr=eq[-1] ** (252 / len(s)) - 1,
                sharpe=s.mean() / s.std() * np.sqrt(252) if s.std() > 0 else np.nan,
                maxdd=(eq / np.maximum.accumulate(eq) - 1).min(), top5=top.sum() / done.sum() if done.sum() != 0 else np.nan)


def fmt(x, d=0):
    return "nan" if pd.isna(x) else f"{x * 1e4:+.{d}f}"


def ft(x):
    return "nan" if pd.isna(x) else f"{x:+.1f}"


# ------------------------------------------------------------------ main
def main():
    cal = ees.Cal()
    P = build(cal)
    S = cal.S
    elig, news, near = P["elig"], P["news"], P["near"]
    absG = np.abs(np.nan_to_num(P["G"]))
    big = elig & (absG >= 0.02)
    fun = {"eligible symbol-days": int(elig.sum()), "eligible with |G|>=2%": int(big.sum()),
           "NEWS days (eligible, any gap)": int((elig & news).sum()),
           "NEWS days with |G|>=2%": int((big & news).sum()),
           "CONTROL days with |G|>=2% (no 8-K within +/-3)": int((big & ~near).sum()),
           "unused |G|>=2% days (8-K nearby but not pre-open)": int((big & near & ~news).sum())}
    log(json.dumps(fun))
    ni, nj = np.nonzero(big & news)
    ci, cj = np.nonzero(big & ~near)
    R = pd.concat([rows_frame(P, cal, ni, nj, "news"), rows_frame(P, cal, ci, cj, "ctrl")], ignore_index=True)
    R["near202_5"] = P["near202_5"][R["i"].to_numpy(), R["j"].to_numpy()]
    fun["share of NEWS gap days by group"] = R[R.arm == "news"]["grp"].value_counts(normalize=True).round(3).to_dict()
    log("rows", len(R))

    # ---------------- cells
    CT = cell_table(R)
    CT.to_csv(RES / "gap_news_cells.csv", index=False)
    D = CT[CT["period"] == "DISC"].drop(columns="period")
    Cc = CT[CT["period"] == "CONF"].drop(columns="period")
    keys = ["dir", "gb", "liq", "grp", "out"]
    MM = D.merge(Cc, on=keys, how="left", suffixes=("_d", "_c"))
    exam = MM[(MM["n_news_d"] >= 200) & (MM["n_ctrl_d"] >= 200)]
    sel = exam[(exam["news_net_d"] > 0) & (exam["t_news_net_d"] > 3)].copy()
    sel["conf_ok"] = (sel["news_net_c"] > 0) & (sel["t_news_net_c"] > 2)
    sel["conf_same_sign"] = sel["news_net_c"] > 0
    sel.to_csv(RES / "gap_news_selected.csv", index=False)
    # also: selection on the DIFFERENCE (scientific hypothesis), same thresholds
    sel_diff = exam[(exam["diff_d"] > 0) & (exam["t_diff_d"] > 3)].copy()
    log("examined", len(exam), "selected", len(sel), "diff-selected", len(sel_diff))

    # ---------------- placebo (v1 = pre-registered control; v2 = fixed: past-only control + symbol-year demeaning)
    pi, pj, n_news_all = placebo(P, cal)
    PL = rows_frame(P, cal, pi, pj, "plac")
    PT, pooled_pl, nsig1 = placebo_table(PL, R, "ctrl", "")
    PT.to_csv(RES / "gap_news_placebo_v1.csv", index=False)
    ci2, cj2 = np.nonzero(big & ~P["near_past"])
    R2 = pd.concat([R[R["arm"] == "news"], rows_frame(P, cal, ci2, cj2, "ctrl2")], ignore_index=True)
    fun["CONTROL v2 days with |G|>=2% (no 8-K info day in [j-3, j])"] = int(len(ci2))
    PTv = {}
    for lab, ctrl, suf, RR in (("v1 control, demeaned", "ctrl", "_dm", R), ("v2 past-only control, raw", "ctrl2", "", R2),
                               ("v2 past-only control, demeaned", "ctrl2", "_dm", R2)):
        PTv[lab] = placebo_table(PL, RR, ctrl, suf)
    PT2 = PTv["v2 past-only control, demeaned"][0]
    PT2.to_csv(RES / "gap_news_placebo_v2.csv", index=False)
    CT2 = cell_table(R2.rename(columns={}).assign(arm=R2["arm"].replace({"ctrl2": "ctrl"})), suf="_dm")
    CT2.to_csv(RES / "gap_news_cells_v2.csv", index=False)
    M2 = CT2[CT2.period == "DISC"].drop(columns="period").merge(CT2[CT2.period == "CONF"].drop(columns="period"), on=keys,
                                                                how="left", suffixes=("_d", "_c"))
    exam2 = M2[(M2["n_news_d"] >= 200) & (M2["n_ctrl_d"] >= 200)]
    sel2 = exam2[(exam2["diff_d"] > 0) & (exam2["t_diff_d"] > 3)].copy()
    sel2.to_csv(RES / "gap_news_selected_diff_v2.csv", index=False)
    # fade of no-news gaps (observation, not pre-registered): control v2 raw open->close D0, net of cost, by liquidity
    fade = []
    C2 = R2[R2["arm"] == "ctrl2"]
    for per in ("DISC", "CONF"):
        for liq in ["all"] + LIQ_LAB:
            for gb in GB_LAB:
                x = C2[(C2.period == per) & (C2.gb == gb) & ((C2.liq == liq) if liq != "all" else True)]
                nn, mu_, se = cl_mean(-x["o0"] - x["cost"], x["j"])
                nn2, mu2, se2 = cl_mean(-x["o0"], x["j"])
                fade.append(dict(period=per, liq=liq, gb=gb, N=nn, fade_gross=mu2, fade_net=mu_, t_net=tval(mu_, se)))
    FADE = pd.DataFrame(fade)
    FADE.to_csv(RES / "gap_news_fade_nonews.csv", index=False)

    # ---------------- audit
    AU = audit(P, cal)
    AU["placebo_repro"].to_csv(RES / "gap_news_audit_placebo.csv", index=False)
    AU["open_decomp"].to_csv(RES / "gap_news_audit_open.csv", index=False)

    # ---------------- simulation (only if something survives both periods)
    surv = sel[sel["conf_ok"] & sel["out"].isin(OUT_CLOSE + ["o1", "o3", "o5", "o10"])]
    sims = []
    years = (pd.Timestamp("2026-11-20") - pd.Timestamp("2024-01-01")).days / 365.25
    if len(surv):
        Rn = R[(R["arm"] == "news") & (R["period"] == "CONF")]
        for _, c in surv.drop_duplicates(keys).iterrows():
            o = c["out"] if c["out"].startswith("c") else "c" + c["out"][1:]
            h = HOLD[o]
            m = (Rn["dir"] == c["dir"]) & (Rn["gb"] == c["gb"])
            if c["liq"] != "all":
                m &= Rn["liq"] == c["liq"]
            if c["grp"] != "all":
                m &= Rn["grp"] == c["grp"]
            X = Rn[m]
            dirn = 1 if c["dir"] == "up" else -1
            if dirn < 0:
                X = X[X["prevc"] >= 5]
            cost = X["cost"] + (0.05 * h / 252 if dirn < 0 else 0)
            C, sC = P["C"], P["sC"]
            for lab, off in (("close D0 entry", 0), ("close D+1 entry (1-day delay)", 1)):
                paths = []
                for i, j in zip(X["i"], X["j"]):
                    e = j + off
                    if e + h >= S:
                        paths.append([np.nan] * h)
                        continue
                    paths.append([(C[i, e + d] / C[i, e] - 1) - (sC[e + d] / sC[e] - 1) for d in range(1, h + 1)])
                T = pd.DataFrame({"j": X["j"].to_numpy() + off, "k": h, "dirn": dirn, "cost": cost.to_numpy(), "path": paths})
                r = simulate(T, S, years)
                sims.append(dict(cell=f"{c['dir']} {c['gb']} liq={c['liq']} grp={c['grp']} {ONAME[o]}",
                                 side="long-only" if dirn > 0 else "short-only", entry=lab, **(r or {})))
    SIM = pd.DataFrame(sims)
    if len(SIM):
        SIM.to_csv(RES / "gap_news_sim.csv", index=False)

    # does the surviving cell survive symbol-year demeaning (i.e. is it more than the universe's drift vs SPY)?
    dm_check = []
    for _, c in sel.iterrows():
        for per in ("DISC", "CONF"):
            X = R[(R.arm == "news") & (R.period == per) & (R.dir == c["dir"]) & (R.gb == c["gb"])]
            if c["liq"] != "all":
                X = X[X.liq == c["liq"]]
            if c["grp"] != "all":
                X = X[X.grp == c["grp"]]
            for o in sorted({c["out"], "c" + c["out"][1:] if c["out"] != "o0" else "c1"}):
                n1, m1, s1 = cl_mean(X[o], X["j"])
                n2, m2, s2 = cl_mean(X[o + "_dm"], X["j"])
                dm_check.append(dict(cell=f"{c['dir']} {c['gb']} liq={c['liq']} grp={c['grp']}", period=per, out=ONAME[o], N=n1,
                                     raw=m1, t_raw=tval(m1, s1), demeaned=m2, t_dm=tval(m2, s2)))
    DMC = pd.DataFrame(dm_check)
    write_report(R, CT, MM, exam, sel, sel_diff, PT, pooled_pl, AU, SIM, fun, n_news_all, len(PL),
                 extra=dict(PTv=PTv, nsig1=nsig1, CT2=CT2, exam2=exam2, sel2=sel2, FADE=FADE, DMC=DMC, drift=P["drift"]))



def write_report(R, CT, MM, exam, sel, sel_diff, PT, pooled_pl, AU, SIM, fun, n_news_all, n_pl, extra=None):
    W = []
    w = W.append
    w("# Study #3: gap x 8-K news (Chan 2003 test) on the full daily population, plus audit of studies #1/#2\n")
    w("Re-run (cache only): `.venv/bin/python scripts/gap_news_study.py`. Design is pre-registered in the script docstring. "
      "Signed returns: positive = continuation of the gap direction. bps; t clustered by trading day.\n")
    w("## Funnel\n")
    w(md(pd.DataFrame([(k, json.dumps(v) if isinstance(v, dict) else f"{v:,}") for k, v in fun.items()], columns=["step", "count"])))
    # ---- headline table: close-entry, liq=all, grp=all
    w("\n## Main table: NEWS vs NO-NEWS, all liquidity, all item groups\n")
    for fam, outs in (("close-entry (realistic)", OUT_CLOSE), ("open-entry (daily open print, NOT a realistic fill)", OUT_OPEN)):
        w(f"\n### {fam}: cell = news / control / diff (t diff); N = news/control\n")
        sub = CT[(CT.liq == "all") & (CT.grp == "all") & CT.out.isin(outs)]
        rows = []
        for (per, dr, gb), g in sub.groupby(["period", "dir", "gb"], sort=False):
            gi = g.set_index("out")
            row = {"period": per, "dir": dr, "|G|": gb, "N": f"{int(gi['n_news'].max())}/{int(gi['n_ctrl'].max())}"}
            for o in outs:
                if o in gi.index:
                    r = gi.loc[o]
                    row[ONAME[o]] = f"{fmt(r.news)} / {fmt(r.ctrl)} / {fmt(r['diff'])} ({ft(r.t_diff)})"
            rows.append(row)
        T = pd.DataFrame(rows)
        T["_p"] = T["period"].map({"DISC": 0, "CONF": 1})
        T["_g"] = T["|G|"].map({g: k for k, g in enumerate(GB_LAB)})
        w(md(T.sort_values(["_p", "dir", "_g"]).drop(columns=["_p", "_g"])))
    # ---- by liquidity and group (close D+1 and D+5, all periods split)
    for dim, vals in (("liq", LIQ_LAB), ("grp", ["earnings", "first-disclosure", "other"])):
        w(f"\n### By {dim}: close->D+1 and close->D+5, cell = news / diff (t diff) [N news]\n")
        sub = CT[(CT[dim].isin(vals)) & ((CT.grp == "all") if dim == "liq" else (CT.liq == "all")) & CT.out.isin(["c1", "c5"])]
        rows = []
        for (per, dr, v), g in sub.groupby(["period", "dir", dim], sort=False):
            row = {"period": per, "dir": dr, dim: v}
            for gb in GB_LAB:
                for o in ("c1", "c5"):
                    x = g[(g.gb == gb) & (g.out == o)]
                    row[f"{gb} {o}"] = "" if not len(x) else f"{fmt(x.news.iloc[0])} / {fmt(x['diff'].iloc[0])} ({ft(x.t_diff.iloc[0])}) [{int(x.n_news.iloc[0])}]"
            rows.append(row)
        w(md(pd.DataFrame(rows).sort_values(["period", "dir", dim], ascending=[False, True, True])))
    # ---- selection
    w("\n## Discovery -> confirmation\n")
    ne = len(exam)
    w(f"Cells examined in DISCOVERY (N>=200 in both arms): **{ne:,}** (period x dir x 4 gap buckets x 5 liquidity x 4 groups x 9 "
      f"outcomes, minus thin cells). Expected false positives at one-sided t>3: **{ne * P_T3:.1f}** (independence; cells overlap "
      f"heavily, so false positives come in clumps). Selected (NEWS net mean > 0 and day-clustered t(net) > 3): **{len(sel)}**.\n")
    if len(sel):
        tb = sel.assign(cell=sel["dir"] + " " + sel["gb"] + " liq=" + sel["liq"] + " grp=" + sel["grp"] + " " + sel["out"].map(ONAME))
        tb = pd.DataFrame({"cell": tb["cell"], "N d": tb["n_news_d"], "net d": tb["news_net_d"].map(fmt), "t d": tb["t_news_net_d"].map(ft),
                           "diff d (t)": tb["diff_d"].map(fmt) + " (" + tb["t_diff_d"].map(ft) + ")", "N c": tb["n_news_c"].fillna(0).astype(int),
                           "net c": tb["news_net_c"].map(fmt), "t c": tb["t_news_net_c"].map(ft),
                           "diff c (t)": tb["diff_c"].map(fmt) + " (" + tb["t_diff_c"].map(ft) + ")",
                           "confirmed (net>0, t>2)": np.where(sel["conf_ok"], "YES", "no")})
        w(md(tb.sort_values("t d", key=lambda s: s.str.replace("nan", "0").astype(float), ascending=False)))
        w(f"\nConfirmed: **{int(sel['conf_ok'].sum())} / {len(sel)}**; same sign (net>0) in confirmation: {int(sel['conf_same_sign'].sum())}.")
    w(f"\nScientific (difference) screen, same thresholds on NEWS-minus-CONTROL (diff>0, t>3) in discovery: **{len(sel_diff)}** cells; "
      f"of these, diff>0 with t>2 in confirmation: **{int(((sel_diff['diff_c'] > 0) & (sel_diff['t_diff_c'] > 2)).sum())}**.")
    if len(sel_diff):
        tb = sel_diff.assign(cell=sel_diff["dir"] + " " + sel_diff["gb"] + " liq=" + sel_diff["liq"] + " grp=" + sel_diff["grp"] + " " + sel_diff["out"].map(ONAME))
        tb = pd.DataFrame({"cell": tb["cell"], "N d": tb["n_news_d"], "diff d (t)": tb["diff_d"].map(fmt) + " (" + tb["t_diff_d"].map(ft) + ")",
                           "news net d": tb["news_net_d"].map(fmt), "N c": tb["n_news_c"].fillna(0).astype(int),
                           "diff c (t)": tb["diff_c"].map(fmt) + " (" + tb["t_diff_c"].map(ft) + ")", "news net c (t)": tb["news_net_c"].map(fmt) + " (" + tb["t_news_net_c"].map(ft) + ")"})
        w("\n" + md(tb.head(40)))
        if len(tb) > 40:
            w(f"\n(first 40 of {len(tb)})")
    # ---- simulation
    w("\n## Tradable rule (CONFIRMATION only)\n")
    if len(SIM):
        S2 = SIM.copy()
        for c in ("mean_net_bps", "per_year"):
            S2[c] = S2[c].round(0)
        for c in ("ann_ret", "cagr", "maxdd", "top5", "hit"):
            S2[c] = S2[c].map(lambda x: f"{x:.1%}")
        S2["sharpe"] = S2["sharpe"].round(2)
        w(md(S2))
        w("\nEqual weight 1/10 of capital, max 10 concurrent, abnormal (SPY-hedged, hedge cost ignored) returns, costs at entry; "
          "short side: +5%/yr borrow, price >= 5 USD. ann_ret = mean daily P&L x 252 including idle days.")
    else:
        w("No cell survived both periods: no rule simulated.")
    # ---- placebo
    w("\n## Placebo (news flags moved to random same-symbol, same-year days; K=10 draws per news day)\n")
    w(f"News days moved: {n_news_all:,}; placebo rows with |G|>=2%: {n_pl:,}. Bucket-weighted PLACEBO - CONTROL: " +
      ", ".join(f"{ONAME[o]} {v * 1e4:+.1f} bps" for o, v in pooled_pl.items()) + ".\n")
    sub = PT[PT.period == "ALL"]
    rows = []
    for (dr, gb), g in sub.groupby(["dir", "gb"]):
        gi = g.set_index("out")
        row = {"dir": dr, "|G|": gb, "N plac": int(gi["n_plac"].max())}
        for o in ("o0", "c1", "c5", "c10"):
            r = gi.loc[o]
            row[ONAME[o]] = f"plac-ctrl {fmt(r.plac_minus_ctrl)} ({ft(r.t_plac)}) | news-ctrl {fmt(r.news_minus_ctrl)} ({ft(r.t_news)})"
        rows.append(row)
    w(md(pd.DataFrame(rows)))
    # ---- fixed design v2
    X = extra
    w("\n## Placebo diagnosis and FIXED design (v2)\n")
    w("The pre-registered placebo is NOT ~0 (table above). Two candidate causes were tested: (1) look-ahead in the control "
      "definition (\"no 8-K within +/-3 days\" conditions on the NEXT 3 days being free of filings, e.g. no offering, no "
      "officer exit, no delisting notice after a down gap), and (2) composition drift (symbols that file many 8-Ks have a "
      "different average return versus SPY than the control's symbol mix; signed outcomes then pick up +drift on down gaps and "
      "-drift on up gaps). Placebo-minus-control, bucket-weighted bps, and number of the 32 dir x bucket x outcome cells with |t|>2:\n")
    rows = [("v1 pre-registered (control +/-3, raw)", *[f"{v * 1e4:+.1f}" for v in pooled_pl.values()], X["nsig1"])]
    for lab, (pt, pooled, ns) in X["PTv"].items():
        rows.append((lab, *[f"{v * 1e4:+.1f}" for v in pooled.values()], ns))
    w(md(pd.DataFrame(rows, columns=["design", "open->close D0", "close->D+1", "close->D+5", "close->D+10", "cells |t|>2 (of 32)"])))
    w("\nv2 = control requires no 8-K information day in [j-3, j] (knowable at the open, no look-ahead) and every signed "
      "outcome is net of the symbol's own same-year mean abnormal return (removes drift vs SPY; uses same-year data, so it is "
      "a measurement device for the news-vs-no-news contrast, never used for the trading screen or the simulation).\n")
    pt2 = X["PTv"]["v2 past-only control, demeaned"][0]
    pt2 = pt2[pt2.period == "ALL"]
    rows = []
    for (dr, gb), g in pt2.groupby(["dir", "gb"]):
        gi = g.set_index("out")
        row = {"dir": dr, "|G|": gb, "N plac": int(gi["n_plac"].max())}
        for o in ("o0", "c1", "c5", "c10"):
            r = gi.loc[o]
            row[ONAME[o]] = f"plac-ctrl {fmt(r.plac_minus_ctrl)} ({ft(r.t_plac)})"
        rows.append(row)
    w("\n### v2 placebo by bucket (all years)\n")
    w(md(pd.DataFrame(rows)))
    w("\n### v2 NEWS vs NO-NEWS (demeaned), all liquidity, all groups: news / control / diff (t diff)\n")
    CT2 = X["CT2"]
    for fam, outs in (("close-entry", OUT_CLOSE), ("open-entry", OUT_OPEN)):
        sub = CT2[(CT2.liq == "all") & (CT2.grp == "all") & CT2.out.isin(outs)]
        rows = []
        for (per, dr, gb), g in sub.groupby(["period", "dir", "gb"], sort=False):
            gi = g.set_index("out")
            row = {"period": per, "dir": dr, "|G|": gb, "N": f"{int(gi['n_news'].max())}/{int(gi['n_ctrl'].max())}"}
            for o in outs:
                if o in gi.index:
                    r = gi.loc[o]
                    row[ONAME[o]] = f"{fmt(r.news)} / {fmt(r.ctrl)} / {fmt(r['diff'])} ({ft(r.t_diff)})"
            rows.append(row)
        T = pd.DataFrame(rows)
        T["_p"] = T["period"].map({"DISC": 0, "CONF": 1})
        T["_g"] = T["|G|"].map({g: k for k, g in enumerate(GB_LAB)})
        w(f"\n#### {fam}\n")
        w(md(T.sort_values(["_p", "dir", "_g"]).drop(columns=["_p", "_g"])))
    e2, s2 = X["exam2"], X["sel2"]
    w(f"\nv2 difference screen (diff>0, t>3, N>=200 per arm) over {len(e2):,} discovery cells "
      f"(expected false positives {len(e2) * P_T3:.1f}): **{len(s2)}** selected; confirmed (diff>0, t>2): "
      f"**{int(((s2['diff_c'] > 0) & (s2['t_diff_c'] > 2)).sum())}**; same sign: {int((s2['diff_c'] > 0).sum())}. "
      f"By entry family: close-entry selected {int(s2.out.isin(OUT_CLOSE).sum())}, confirmed "
      f"{int((s2.out.isin(OUT_CLOSE) & (s2['diff_c'] > 0) & (s2['t_diff_c'] > 2)).sum())}; open-entry selected "
      f"{int(s2.out.isin(OUT_OPEN).sum())}, confirmed {int((s2.out.isin(OUT_OPEN) & (s2['diff_c'] > 0) & (s2['t_diff_c'] > 2)).sum())}.\n")
    if len(s2):
        tb = s2.assign(cell=s2["dir"] + " " + s2["gb"] + " liq=" + s2["liq"] + " grp=" + s2["grp"] + " " + s2["out"].map(ONAME))
        tb = pd.DataFrame({"cell": tb["cell"], "N d": tb["n_news_d"], "diff d (t)": tb["diff_d"].map(fmt) + " (" + tb["t_diff_d"].map(ft) + ")",
                           "N c": tb["n_news_c"].fillna(0).astype(int), "diff c (t)": tb["diff_c"].map(fmt) + " (" + tb["t_diff_c"].map(ft) + ")",
                           "news raw net c": tb["news_net_c"].map(fmt)})
        w(md(tb.head(60)))
        if len(tb) > 60:
            w(f"\n(first 60 of {len(tb)}; all in results/gap_news_selected_diff_v2.csv)")
    w("\n### Universe drift versus SPY (mean UNSIGNED abnormal return over all eligible symbol-days)\n")
    w(md(pd.DataFrame([(ONAME[o], f"{v['DISC'] * 1e4:+.1f}", f"{v['CONF'] * 1e4:+.1f}") for o, v in X["drift"].items()],
                      columns=["outcome", "DISC bps", "CONF bps"])))
    w("\n### Is the surviving trading cell more than drift? (news arm, raw signed vs symbol-year demeaned)\n")
    d = X["DMC"].copy()
    if len(d):
        for c in ("raw", "demeaned"):
            d[c] = d[c].map(fmt)
        for c in ("t_raw", "t_dm"):
            d[c] = d[c].map(ft)
        w(md(d))
    w("\n### Observation (NOT pre-registered): fading NO-NEWS gaps from the open print to the close, v2 control, net bps (t)\n")
    F_ = X["FADE"]
    rows = []
    for (per, liq), g in F_.groupby(["period", "liq"], sort=False):
        row = {"period": per, "liq": liq}
        for gb in GB_LAB:
            r = g[g.gb == gb].iloc[0]
            row[gb] = f"{fmt(r.fade_net)} ({ft(r.t_net)}) [{int(r.N)}]"
        rows.append(row)
    w(md(pd.DataFrame(rows)))
    w("\n(fade = minus the signed open->close D0 return; entry at the daily open print, which is not a realistic conditional fill.)\n")
    # ---- audit
    w("\n## Audit reproductions (study #2 placebo)\n")
    pr = AU["placebo_repro"].copy()
    pr["mean bps"] = pr["mean bps"].round(1)
    pr["t (day-clustered)"] = pr["t (day-clustered)"].round(1)
    w(md(pr))
    w("\n### Same 8-K event days, different open prints (minute bars of study #2)\n")
    od = AU["open_decomp"].copy()
    od["mean bps"], od["t"] = od["mean bps"].round(1), od["t"].round(1)
    w(md(od))
    dv = AU["open_dev"]
    w(f"\nDaily-bar open vs first 1-min bar open (09:30): N={dv['n']:,}, identical {dv['equal']:.1%}, median |diff| "
      f"{dv['med_abs_bps']:.1f} bps, 90th pct {dv['p90_abs_bps']:.1f} bps.\n")
    # results/gap_news.md: hand-written analysis above MARK is preserved, generated tables below it are replaced
    p = RES / "gap_news.md"
    head = p.read_text().split(MARK)[0] if p.exists() and MARK in p.read_text() else ""
    p.write_text(head + MARK + "\n\n" + "\n".join(W) + "\n")
    log("wrote results/gap_news.md")


if __name__ == "__main__":
    main()
