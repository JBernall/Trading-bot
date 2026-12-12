#!/usr/bin/env python
"""Gap-fade study (study #4): can a small retail account fade NO-NEWS overnight gaps with realistic fills and REAL quoted spreads?

Re-run from cache (no downloads if data/gap_fade is complete; never contacts sec.gov):
    .venv/bin/python scripts/gap_fade_study.py --stage all
Stages: prep (panel + candidates + stratified sample, from data/edgar_pilot cache) -> minute (Alpaca SIP 1-min bars, raw)
        -> features (entry/exit prices, stops) -> quotes (Alpaca SIP historical quotes, spread measurement) -> analyze (report).
Outputs: data/gap_fade/*, results/gap_fade.md, results/gap_fade_*.csv. Credentials come from nes.load_creds(), never printed.

HYPOTHESES (written before any outcome was computed)
 H1 (study #3 finding): overnight gaps |G|>=4% WITHOUT an 8-K revert between the open and the close of the same day, gaps WITH an
    8-K do not; difference about +100 bps for 4-7% down gaps, from the DAILY open print with assumed costs.
 H2 (the question): after realistic entries (1-min bars at 09:31 or 09:35) and measured quoted spreads, fading NO-NEWS gaps has
    positive NET expectancy for a small retail account, in particular on the LONG side (buying down gaps; no borrow needed).
 H3: the NEWS arm shows about zero or negative fade return; NEWS minus NO-NEWS is positive for the continuation direction.
 H4: placebo (random no-news non-gap days of the same symbols, same direction as the matched gap day) gives about 0 fade return.
 Expectation recorded in advance: H2 is doubtful because (a) the daily open print is not executable, (b) gap stocks have wide spreads
 in the first minutes, (c) "no 8-K" is not "no news".

PARAMETERS (fixed)
 Panel: gap_news_study.build() (adjustment=all daily bars, 2019-01-01..2026-11-20, eligibility dv20>=1M, prev close>=2, then
   tightened here): prior-20-day median dollar volume dv20 >= 5M USD (buckets 5-25M, 25-100M, >100M), prev close >= 5 USD.
   Price filter robust to splits: the daily panel is split/dividend adjusted (adjustment=all), so the prev close is converted to
   an UNADJUSTED estimate  rawprev = prevC_adj * (raw 1-min open / adjusted daily open)  from the raw minute bars of the day
   (that ratio is the cumulative later split/dividend adjustment); keep rawprev >= 5. Dollar volume (close x volume) is invariant
   to splits. Not exact when a split falls exactly on the gap day itself (flagged only by the ratio sanity count in the report).
 Gap: G = (open/prev_close - 1) - (SPY open/SPY prev_close - 1); candidate if |G| >= 4%; buckets 4-7%, 7-12%, >12%; up / down.
 Arms: NEWS = 8-K accepted in [previous 16:00 NY, 09:30 NY) (gap_news_study 'news' flag);
       NO-NEWS = no 8-K by the company with acceptance in [close of session j-4, open of j) (i.e. prior 3 trading days plus
       before the open that day; regular-hours filings of day j itself are NOT used, they are not knowable at the open), and
       hence no item 2.02 in that window; EXCLUDED = everything else. This is the past-filings-only (fixed, 'v2') control.
       QUIET (days >= 2026-04-29 only) = NO-NEWS and no headline for the symbol in data/news_pilot/news between the previous
       16:00 and 09:30.  "No 8-K" is NOT "no news": earnings via press release, analyst actions, sector/macro moves remain.
       SECTOR-MOVE control: market-wide gap day = |cross-sectional median raw gap of eligible panel stocks| > 1%.
 Sample: <= 12,000 gap-days, stratified by period (DISC < 2024-01-01 <= CONF) x arm x direction x gap bucket (NO-NEWS target 8,000
   incl. up to 300 per stratum in the QUIET era (days >= 2026-04-29), NEWS target 4,000), water-filling caps, seed 42.
   Minute bars: 1-min SIP, adjustment=raw, 09:30-16:00 NY, symbol + SPY; plus placebo days (<= 3,000).
 Quotes: random 3,000 of the sampled NO-NEWS gap-days that pass the filters, balanced across liquidity bucket x period x gap bucket,
   Alpaca /v2/stocks/{sym}/quotes feed=sip. Time-weighted quoted spread (ask-bid)/mid in bps in 09:31:00-09:32:00, 09:35:00-09:36:00
   and 15:55:00-15:56:00 (only these windows are downloaded, not the full 09:30-09:36).  Crossed/locked quotes and spreads > 20% of
   mid are dropped (carry-forward of last valid quote).
 Trades (FADE = against the gap): entry = OPEN of the 09:31 bar or of the 09:35 bar; exit = CLOSE of the bar stamped 10:30, 12:00,
   15:55. Abnormal = stock - SPY over the same interval (beta 1), signed so reversion is positive; raw (unhedged) also reported.
 Costs (bps, round trip): entry half-spread + exit half-spread + 2 bps commission/fees. Spread = MEDIAN measured quoted spread of
   the cell liquidity x gap bucket x period (fallback liquidity x period if < 20 measurements): entry spread at the entry time
   (09:31 or 09:35 window), exit spread = 15:55 window for 15:55 exits and the 09:35 window for 10:30/12:00 exits (not measured,
   spreads narrow during the day so this is conservative).  Pessimistic: 1.5 x the spread part. Breakeven = gross mean.
 Cells (NO-NEWS): direction x gap bucket x liquidity bucket x entry x exit (x period). Stats: N, mean, median, hit, t (SE clustered by
   day, NaN if < 30 clusters), 1% winsorised mean; N<100 marked with '*'.
 Selection: in DISCOVERY cells with N>=100, net mean > 0 and clustered t > 2.5 (net, abnormal returns, 1.0x spread); report number
   of cells examined, expected false positives (one-sided p of t=2.5 = 0.0062), Benjamini-Hochberg 10% survivors; then CONFIRMATION
   read-off for exactly those cells.
 Rule (CONFIRMATION only, intraday only, max 5 concurrent = 1/5 of capital each): every qualifying NO-NEWS gap-day. Because only a
   SAMPLE of gap-days has minute data, each sampled trade carries the weight (pool / sampled in its stratum); daily P&L =
   sum(w r)/5 x min(1, 5/sum w).  This is unbiased for the capped P&L but noisier day to day than reality (Sharpe understated,
   drawdown overstated).  Stop: -8% intraday on minute lows/highs (long: low <= 0.92 x entry, short: high >= 1.08 x entry), exit at the
   stop price (or the bar open if it gapped through).
 Placebo: one random non-gap (|G|<1%), no-8-K day of the same symbol and period per matched sampled NO-NEWS day, direction copied.
"""
import argparse
import hashlib
import json
import math
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edgar_event_study as ees  # noqa: E402
import gap_news_study as gns  # noqa: E402

nes = ees.nes
ROOT = ees.ROOT
RES = ees.RES
NY = ees.NY
GF = ROOT / "data" / "gap_fade"
MINUTE = nes.MIN
SEED = 42
LIQ_EDGES = [5e6, 25e6, 100e6, np.inf]
LIQ_LAB = ["5-25M", "25-100M", ">100M"]
GB_EDGES = [0.04, 0.07, 0.12, np.inf]
GB_LAB = ["4-7%", "7-12%", ">12%"]
SPLIT = "2024-01-01"
QUIET_START = pd.Timestamp("2026-04-29")
ENTRIES = {"31": 1, "35": 5}  # minutes after 09:30
EXITS = {"1030": 60, "1200": 150, "1555": 385}  # minutes after 09:30 (bar start)
TOTAL_N, NONEWS_N, QUIET_CAP, QUOTE_N, PLACEBO_N = 12000, 8000, 300, 3000, 3000
COMM_BPS = 2.0
MARK = "<!-- GENERATED TABLES BELOW (scripts/gap_fade_study.py) -->"
STOP = 0.08
QWIN = {"0931": 61, "0935": 65, "1555": 385}  # minutes after 09:30 for window start (windows are 1 minute)
log = nes.log
ee = ees.Cal  # calendar class


def cdir(name):
    d = GF / name
    d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------ stage prep
def waterfill(pool, total, cap_max=10 ** 9):
    pool = np.asarray(pool)
    lo, hi = 0, int(min(pool.max(), cap_max)) if len(pool) else 0
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if np.minimum(pool, mid).sum() <= total:
            lo = mid
        else:
            hi = mid - 1
    return lo


def stage_prep():
    cal = ee()
    P = gns.build(cal)
    S = cal.S
    n = len(P["syms"])
    F = P["F"]
    # NO-NEWS flag: 8-K with information day in [j-3, j] but NOT a regular-hours filing of day j itself
    near_pre = np.zeros((n, S), bool)
    fi, fj, freg = F["i"].to_numpy(), F["jinfo"].to_numpy(), F["reg"].to_numpy()
    for d in range(0, 4):
        jj = fj + d
        ok = (jj >= 0) & (jj < S) & ~((d == 0) & freg)
        near_pre[fi[ok], jj[ok]] = True
    absG = np.abs(np.nan_to_num(P["G"]))
    base = P["elig"] & (P["dv20"] >= 5e6) & (P["prevC"] >= 5)
    cand = base & (absG >= 0.04)
    news = P["news"]
    arm = np.where(news, "NEWS", np.where(~near_pre, "NONEWS", "EXCL"))
    # market-wide gap days: |median raw gap| > 1% over all eligible (dv20>=1M) stocks
    with np.errstate(invalid="ignore", divide="ignore"):
        rg = P["O"] / P["prevC"] - 1
    rg = np.where(P["elig"], rg, np.nan)
    medgap = np.nanmedian(rg, axis=0)
    mw = np.abs(medgap) > 0.01
    ci, cj = np.nonzero(cand)
    C = pd.DataFrame({"i": ci, "j": cj, "sym": P["syms"][ci], "G": P["G"][ci, cj], "dv20": P["dv20"][ci, cj],
                      "prevC": P["prevC"][ci, cj], "O": P["O"][ci, cj], "arm": arm[ci, cj],
                      "grp": [P["grp"].get((a, b), "") for a, b in zip(ci, cj)]})
    C["date"] = pd.to_datetime(pd.Series(cal.sdates[cj])).to_numpy()
    C["dir"] = np.where(C["G"] > 0, "up", "down")
    C["gb"] = pd.cut(C["G"].abs(), GB_EDGES, labels=GB_LAB, right=False).astype(str)
    C["liq"] = pd.cut(C["dv20"], LIQ_EDGES, labels=LIQ_LAB, right=False).astype(str)
    C["period"] = np.where(C["date"] < pd.Timestamp(SPLIT), "DISC", "CONF")
    C["mw"] = mw[cj]
    C["medgap"] = medgap[cj]
    # QUIET: NO-NEWS and no cached headline between previous close and open (only from 2026-04-29)
    nw = nes.load_news()
    nw["ts"] = nes.to_ns(pd.to_datetime(nw["created_at"], utc=True))
    nw = nw.explode("symbols").dropna(subset=["symbols"])
    nwk = {}
    for s, g in nw.groupby("symbols"):
        nwk[s] = np.sort(g["ts"].to_numpy(np.int64))
    quiet = np.zeros(len(C), bool)
    for r, (s, j, a, d) in enumerate(zip(C["sym"], C["j"], C["arm"], C["date"])):
        if a != "NONEWS" or d < QUIET_START:
            continue
        t = nwk.get(s, np.empty(0, np.int64))
        lo, hi = cal.sc[j - 1], cal.so[j]
        k = np.searchsorted(t, lo, "left"), np.searchsorted(t, hi, "left")
        quiet[r] = (k[1] - k[0]) == 0
    C["quiet"] = quiet
    C["quiet_era"] = (C["date"] >= QUIET_START).to_numpy()
    C["key"] = C["sym"] + "_" + C["date"].dt.strftime("%Y-%m-%d")
    C.to_csv(cdir("") / "candidates.csv.gz", index=False)
    fun = {"panel symbols": n,
           "eligible symbol-days (study #3 panel: dv20>=1M, prev close>=2)": int(P["elig"].sum()),
           "after dv20>=5M and adjusted prev close>=5": int(base.sum()),
           "gap-days |G|>=4% (all arms)": int(cand.sum())}
    for a in ("NEWS", "NONEWS", "EXCL"):
        fun[f"  arm {a}"] = int((C["arm"] == a).sum())
    fun["  NO-NEWS in QUIET era (>=2026-04-29)"] = int(((C["arm"] == "NONEWS") & C["quiet_era"]).sum())
    fun["  QUIET (no 8-K and no headline)"] = int(C["quiet"].sum())
    fun["market-wide gap days among |G|>=4% NO-NEWS/NEWS rows"] = int((C["mw"] & C["arm"].isin(["NEWS", "NONEWS"])).sum())
    # stratified sample
    rng = np.random.default_rng(SEED)
    U = C[C["arm"].isin(["NEWS", "NONEWS"])].copy()
    U["stratum"] = U["period"] + "|" + U["arm"] + "|" + U["dir"] + "|" + U["gb"]
    U.loc[(U["arm"] == "NONEWS") & U["quiet_era"], "stratum"] += "|Q"
    pools = U.groupby("stratum").size()
    take = {}
    qs = [s for s in pools.index if s.endswith("|Q")]
    for s in qs:
        take[s] = min(pools[s], QUIET_CAP)
    nq = sum(take.values())
    for arm_, tot in (("NONEWS", NONEWS_N - nq), ("NEWS", TOTAL_N - NONEWS_N)):
        ss = [s for s in pools.index if f"|{arm_}|" in s and not s.endswith("|Q")]
        cap = waterfill(pools[ss].to_numpy(), tot)
        for s in ss:
            take[s] = min(pools[s], cap)
    parts = []
    for s, g in U.groupby("stratum"):
        k = take[s]
        idx = np.sort(rng.choice(len(g), k, replace=False)) if k < len(g) else np.arange(len(g))
        gg = g.iloc[idx].copy()
        gg["w"] = len(g) / len(gg)
        parts.append(gg)
    SM = pd.concat(parts).sort_values(["date", "sym"]).reset_index(drop=True)
    SM.to_csv(cdir("") / "sample.csv.gz", index=False)
    fun["sampled gap-days (minute data requested)"] = len(SM)
    fun["  sampled NO-NEWS"] = int((SM["arm"] == "NONEWS").sum())
    fun["  sampled NEWS"] = int((SM["arm"] == "NEWS").sum())
    pools.rename("pool").reset_index().merge(SM.groupby("stratum").size().rename("sampled").reset_index()).to_csv(
        RES / "gap_fade_strata.csv", index=False)
    # placebo days: random no-news non-gap day of the same symbol and period, direction copied
    nonq = base & (absG < 0.01) & ~near_pre & ~news
    days = pd.to_datetime(pd.Series(cal.sdates))
    perr = np.where((days < pd.Timestamp(SPLIT)).to_numpy(), 0, 1)
    pl = SM[SM["arm"] == "NONEWS"].sample(frac=1.0, random_state=SEED).head(PLACEBO_N)
    rows = []
    for r in pl.itertuples():
        pj = np.nonzero(nonq[r.i] & (perr == (0 if r.period == "DISC" else 1)))[0]
        if not len(pj):
            continue
        j = int(rng.choice(pj))
        rows.append((r.sym, j, str(cal.sdates[j]), r.dir, r.gb, r.period, P["dv20"][r.i, j], P["prevC"][r.i, j], P["O"][r.i, j],
                     P["G"][r.i, j], r.key))
    PLB = pd.DataFrame(rows, columns=["sym", "j", "date", "dir", "gb", "period", "dv20", "prevC", "O", "G", "match"])
    PLB["liq"] = pd.cut(PLB["dv20"], LIQ_EDGES, labels=LIQ_LAB, right=False).astype(str)
    PLB["key"] = PLB["sym"] + "_" + PLB["date"]
    PLB.to_csv(cdir("") / "placebo.csv.gz", index=False)
    fun["placebo days (matched to sampled NO-NEWS days)"] = len(PLB)
    # full-population daily counts (for reference): market-wide flag per session
    pd.DataFrame({"date": pd.to_datetime(pd.Series(cal.sdates)), "j": np.arange(S), "medgap": medgap, "mw": mw}).to_csv(
        cdir("") / "sessions.csv.gz", index=False)
    (cdir("") / "funnel_prep.json").write_text(json.dumps(fun, indent=1))
    for k, v in fun.items():
        log(f"{k}: {v:,}")


# ------------------------------------------------------------------ stage minute
def fetch_multi(ch, s, e, adjustment="raw"):
    q = {"symbols": ",".join(ch), "timeframe": "1Min", "start": nes.rfc(s), "end": nes.rfc(e), "limit": 10000,
         "adjustment": adjustment, "feed": "sip"}
    rows, token = [], None
    try:
        while True:
            qq = dict(q, **({"page_token": token} if token else {}))
            d = nes.get_json("https://data.alpaca.markets/v2/stocks/bars?" + urllib.parse.urlencode(qq))
            for sy, bs in (d.get("bars") or {}).items():
                for y in bs:
                    rows.append((sy, y["t"], y["o"], y["h"], y["l"], y["c"], y["v"]))
            token = d.get("next_page_token")
            if not token:
                break
    except nes.ApiError as err:
        if err.code not in (400, 422) or len(ch) == 1:
            if len(ch) == 1:
                return []
            raise
        rows = []
        for sy in ch:
            rows += fetch_multi([sy], s, e, adjustment)
    return rows


def stage_minute():
    cal = ee()
    SM = pd.read_csv(cdir("") / "sample.csv.gz")
    PL = pd.read_csv(cdir("") / "placebo.csv.gz")
    both = pd.concat([SM[["sym", "j"]], PL[["sym", "j"]]]).drop_duplicates()
    md_ = cdir("minute")
    nes.LIM = nes.Limiter(185)
    jobs = []
    for j, g in both.groupby("j"):
        syms = sorted(set(g["sym"]) - {"SPY"})
        chunks = [syms[i:i + 20] for i in range(0, len(syms), 20)]
        for ci_, ch in enumerate(chunks):
            ch = ["SPY"] + ch
            p = md_ / f"{cal.sdates[j]}_{hashlib.md5(','.join(ch).encode()).hexdigest()[:10]}.csv.gz"
            if not p.exists():
                jobs.append((j, ch, p))
    log(f"minute chunks to download: {len(jobs)}")

    def go(x):
        j, ch, p = x
        s, e = pd.Timestamp(int(cal.so[j]), tz="UTC"), pd.Timestamp(int(cal.sc[j]), tz="UTC")
        try:
            rows = fetch_multi(ch, s, e)
        except nes.ApiError as err:
            log("minute fail", p.name, err)
            return
        pd.DataFrame(rows, columns=["sym", "t", "o", "h", "l", "c", "v"]).to_csv(p, index=False, compression="gzip")

    with ThreadPoolExecutor(6) as ex:
        for i, _ in enumerate(ex.map(go, jobs)):
            if (i + 1) % 200 == 0:
                log(f"minute chunks {i + 1}/{len(jobs)}")
    log("minute stage finished")


# ------------------------------------------------------------------ stage features
class MB:
    def __init__(self, g):
        g = g.sort_values("t").drop_duplicates("t")
        self.t = g["t"].to_numpy(np.int64)
        self.o, self.h, self.l, self.c, self.v = (g[k].to_numpy(float) for k in "ohlcv")


def bar_at(B, T, maxlag=3 * MINUTE):
    k = int(np.searchsorted(B.t, T, "left"))
    return k if k < len(B.t) and B.t[k] - T <= maxlag else -1


def last_bar(B, T, minidx, maxback=30 * MINUTE):
    k = int(np.searchsorted(B.t, T, "right")) - 1
    return k if k >= minidx and k >= 0 and B.t[k] >= T - maxback else -1


def day_features(so, A, SPY):
    """unsigned raw outcomes for one (symbol, day). Returns dict."""
    out = {}
    k0 = bar_at(A, so, 3 * MINUTE)
    out["o930"] = A.o[k0] if k0 >= 0 else np.nan
    out["bars"] = len(A.t)
    out["v_first5"] = float(A.v[(A.t >= so) & (A.t < so + 5 * MINUTE)].sum())
    for en, em in ENTRIES.items():
        ke = bar_at(A, so + em * MINUTE, 3 * MINUTE)
        ks = bar_at(SPY, so + em * MINUTE, 3 * MINUTE)
        out[f"E{en}"] = A.o[ke] if ke >= 0 else np.nan
        out[f"SE{en}"] = SPY.o[ks] if ks >= 0 else np.nan
        for xn, xm in EXITS.items():
            kk = f"{en}_{xn}"
            for nm in ("X", "SX", "LSp", "LSs", "SSp", "SSs", "Xt"):
                out[f"{nm}{kk}"] = np.nan
            if ke < 0 or ks < 0:
                continue
            Tx = so + xm * MINUTE
            kx = last_bar(A, Tx, ke)
            ksx = last_bar(SPY, Tx, ks)
            if kx < 0 or ksx < 0:
                continue
            e = A.o[ke]
            out[f"X{kk}"] = A.c[kx]
            out[f"SX{kk}"] = SPY.c[ksx]
            out[f"Xt{kk}"] = A.t[kx]
            lo, hi = A.l[ke:kx + 1], A.h[ke:kx + 1]
            for side, arr, thr, nm in (("L", lo, e * (1 - STOP), "L"), ("S", hi, e * (1 + STOP), "S")):
                hit = np.nonzero(arr <= thr)[0] if side == "L" else np.nonzero(arr >= thr)[0]
                if len(hit):
                    kb = ke + int(hit[0])
                    op = A.o[kb]
                    px = thr if kb == ke else (min(thr, op) if side == "L" else max(thr, op))
                    ksb = last_bar(SPY, A.t[kb] + MINUTE - 1, ks)
                    out[f"{nm}Sp{kk}"] = px
                    out[f"{nm}Ss{kk}"] = SPY.c[ksb] if ksb >= 0 else np.nan
    return out


def stage_features():
    cal = ee()
    SM = pd.read_csv(cdir("") / "sample.csv.gz")
    PL = pd.read_csv(cdir("") / "placebo.csv.gz")
    need = {}
    for df in (SM, PL):
        for r in df.itertuples():
            need.setdefault(int(r.j), set()).add(r.sym)
    recs = []
    for j, syms in sorted(need.items()):
        files = sorted(cdir("minute").glob(f"{cal.sdates[j]}_*.csv.gz"))
        if not files:
            continue
        df = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
        if not len(df):
            continue
        df["t"] = nes.to_ns(pd.to_datetime(df["t"], utc=True))
        d = {s: MB(g) for s, g in df.groupby("sym")}
        SPY = d.get("SPY")
        if SPY is None:
            continue
        so = int(cal.so[j])
        for s in syms:
            if s in d and len(d[s].t) >= 5:
                r = day_features(so, d[s], SPY)
                r.update(sym=s, j=j)
                recs.append(r)
        if len(recs) % 2000 < len(syms):
            log(f"features {len(recs)}")
    T = pd.DataFrame(recs)
    T.to_csv(cdir("") / "features.csv.gz", index=False)
    log("features", len(T))



# ------------------------------------------------------------------ stage quotes
def load_feat():
    """sample rows joined with minute features and the unadjusted price estimate; filters applied (funnel returned)."""
    SM = pd.read_csv(cdir("") / "sample.csv.gz", parse_dates=["date"])
    FT = pd.read_csv(cdir("") / "features.csv.gz")
    A = SM.merge(FT, on=["sym", "j"], how="left", validate="1:1")
    A["has_min"] = A["o930"].notna()
    with np.errstate(invalid="ignore", divide="ignore"):
        A["adjf"] = A["o930"] / A["O"]
        A["rawprev"] = A["prevC"] * A["adjf"]
    return A


def window_spread(qs, ws, we):
    if not qs:
        return dict(sp=np.nan, cov=0.0, n=0)
    ts = nes.to_ns(pd.to_datetime([q["t"] for q in qs], utc=True, format="ISO8601"))
    ap = np.array([q.get("ap", 0.0) for q in qs], float)
    bp = np.array([q.get("bp", 0.0) for q in qs], float)
    with np.errstate(invalid="ignore", divide="ignore"):
        sp = (ap - bp) / ((ap + bp) / 2) * 1e4
    ok = (bp > 0) & (ap > bp) & (sp < 2000)
    ts, sp = ts[ok], sp[ok]
    o = np.argsort(ts, kind="stable")
    ts, sp = ts[o], sp[o]
    m = ts <= we
    ts, sp = ts[m], sp[m]
    if not len(ts):
        return dict(sp=np.nan, cov=0.0, n=0)
    pts = np.clip(ts, ws, we)
    w = np.diff(np.append(pts, we)).astype(float)
    if w.sum() <= 0:
        return dict(sp=np.nan, cov=0.0, n=int(len(ts)))
    return dict(sp=float((w * sp).sum() / w.sum()), cov=float(w.sum() / (we - ws)), n=int(len(ts)))


def fetch_quotes(sym, ws, we, maxpages=8):
    q = {"start": nes.rfc(pd.Timestamp(ws - 10 * 1_000_000_000, tz="UTC")), "end": nes.rfc(pd.Timestamp(we, tz="UTC")),
         "limit": 10000, "feed": "sip"}
    rows, token, pages = [], None, 0
    while True:
        qq = dict(q, **({"page_token": token} if token else {}))
        d = nes.get_json(f"https://data.alpaca.markets/v2/stocks/{sym}/quotes?" + urllib.parse.urlencode(qq))
        rows += d.get("quotes") or []
        token = d.get("next_page_token")
        pages += 1
        if not token:
            return rows, False
        if pages >= maxpages:
            return rows, True


def stage_quotes():
    cal = ee()
    A = load_feat()
    A = A[(A["arm"] == "NONEWS") & A["has_min"] & (A["rawprev"] >= 5) & A["E35"].notna() & A["X35_1555"].notna()]
    rng = np.random.default_rng(SEED)
    A = A.assign(cellq=A["liq"] + "|" + A["period"] + "|" + A["gb"])
    pools = A.groupby("cellq").size()
    cap = waterfill(pools.to_numpy(), QUOTE_N)
    pick = []
    for c, g in A.groupby("cellq"):
        k = min(len(g), cap)
        pick.append(g.iloc[np.sort(rng.choice(len(g), k, replace=False))])
    Q = pd.concat(pick)
    Q[["sym", "j", "date", "key", "liq", "period", "gb"]].to_csv(cdir("") / "quote_sample.csv", index=False)
    log(f"quote sample {len(Q)} (cap per liq x period x gb cell {cap}; pools min {pools.min()})")
    qd = cdir("quotes")
    nes.LIM = nes.Limiter(185)
    jobs = [(r.sym, int(r.j), r.key) for r in Q.itertuples() if not (qd / f"{r.key}.json").exists()]
    log(f"quote jobs (symbol-days) {len(jobs)}")

    def go(x):
        sym, j, key = x
        so = int(cal.so[j])
        res = {}
        for w, m in QWIN.items():
            ws, we = so + m * MINUTE, so + (m + 1) * MINUTE
            try:
                qs, tr = fetch_quotes(sym, ws, we)
            except nes.ApiError as e:
                res[w] = dict(sp=np.nan, cov=0.0, n=0, err=e.code)
                continue
            r = window_spread(qs, ws, we)
            r["trunc"] = tr
            res[w] = r
        (qd / f"{key}.json").write_text(json.dumps(res))

    with ThreadPoolExecutor(8) as ex:
        for i, _ in enumerate(ex.map(go, jobs)):
            if (i + 1) % 100 == 0:
                log(f"quotes {i + 1}/{len(jobs)}")
    log("quotes stage finished")


# ------------------------------------------------------------------ analysis helpers
ENX = [(e, x) for e in ENTRIES for x in EXITS]
ENX_LAB = {(e, x): f"{'09:' + e if e == '31' else '09:35'}->{x[:2]}:{x[2:]}" for e, x in ENX}
cl_mean, cl_diff, tval = gns.cl_mean, gns.cl_diff, gns.tval
md = nes.md


def stat(x, g, minc=30):
    """N, mean, median, hit, t (clustered by day, NaN if < minc clusters), 1% winsorised mean."""
    x = np.asarray(x, float)
    g = np.asarray(g)
    m = np.isfinite(x)
    x, g = x[m], g[m]
    n = len(x)
    if n < 2:
        return dict(n=n, mean=np.nan, median=np.nan, hit=np.nan, t=np.nan, wmean=np.nan)
    _, mu, se = cl_mean(x, g)
    ncl = len(np.unique(g))
    lo, hi = np.percentile(x, [1, 99])
    return dict(n=n, mean=mu, median=float(np.median(x)), hit=float((x > 0).mean()),
                t=tval(mu, se) if ncl >= minc else np.nan, wmean=float(np.clip(x, lo, hi).mean()))


def pnorm_sf(t):
    return 0.5 * math.erfc(t / math.sqrt(2))


def bh_survivors(p, q=0.10):
    p = np.asarray(p, float)
    o = np.argsort(p)
    m = len(p)
    thr = q * (np.arange(1, m + 1)) / m
    ok = np.nonzero(p[o] <= thr)[0]
    keep = np.zeros(m, bool)
    if len(ok):
        keep[o[: ok.max() + 1]] = True
    return keep


def f0(x, d=0):
    return "nan" if pd.isna(x) else f"{x:+.{d}f}"


def build_trades():
    A = load_feat()
    fun = {"sampled gap-days": len(A), "with minute bars (09:30 bar present)": int(A["has_min"].sum())}
    A = A[A["has_min"]].copy()
    fun["  of which adjustment factor outside [0.8, 1.25] (later split suspected; price filter uses the corrected value)"] = int(
        ((A["adjf"] < 0.8) | (A["adjf"] > 1.25)).sum())
    fun["  dropped: estimated unadjusted prev close < 5 USD"] = int((A["rawprev"] < 5).sum())
    A = A[A["rawprev"] >= 5].copy()
    fun["usable gap-days (minute data, raw prev close >= 5)"] = len(A)
    sg = np.where(A["G"] > 0, -1.0, 1.0)  # fade direction: +1 long (gap down), -1 short (gap up)
    A["side"] = sg
    A["day"] = A["j"]
    for e, x in ENX:
        k = f"{e}_{x}"
        E, SE, X, SX = A[f"E{e}"], A[f"SE{e}"], A[f"X{k}"], A[f"SX{k}"]
        with np.errstate(invalid="ignore", divide="ignore"):
            rs, rb = X / E - 1, SX / SE - 1
        A[f"raw_{k}"] = sg * rs * 1e4
        A[f"abn_{k}"] = sg * (rs - rb) * 1e4
        lp = np.where(sg > 0, A[f"LSp{k}"], A[f"SSp{k}"])
        ls = np.where(sg > 0, A[f"LSs{k}"], A[f"SSs{k}"])
        stopped = np.isfinite(lp)
        with np.errstate(invalid="ignore", divide="ignore"):
            rs2 = np.where(stopped, lp / E - 1, rs)
            rb2 = np.where(stopped, ls / SE - 1, rb)
        A[f"rawS_{k}"] = sg * rs2 * 1e4
        A[f"abnS_{k}"] = sg * (rs2 - rb2) * 1e4
        A[f"stopped_{k}"] = stopped & np.isfinite(rs)
    with np.errstate(invalid="ignore", divide="ignore"):
        A["slip_open_entry31"] = sg * (A["E31"] / A["o930"] - 1) * 1e4  # fade P&L already lost between the 09:30 print and 09:31 open
        A["slip_open_entry35"] = sg * (A["E35"] / A["o930"] - 1) * 1e4
    A["liq"] = pd.Categorical(A["liq"], LIQ_LAB)
    return A, fun


def load_spreads():
    qs = pd.read_csv(cdir("") / "quote_sample.csv")
    recs = []
    for r in qs.itertuples():
        p = cdir("quotes") / f"{r.key}.json"
        if not p.exists():
            continue
        d = json.loads(p.read_text())
        row = dict(key=r.key, liq=r.liq, period=r.period, gb=r.gb)
        for w, v in d.items():
            row["sp" + w] = v["sp"] if v.get("cov", 0) >= 0.5 else np.nan
            row["cov" + w] = v.get("cov", 0)
            row["n" + w] = v.get("n", 0)
            row["tr" + w] = bool(v.get("trunc", False))
        recs.append(row)
    return pd.DataFrame(recs), len(qs)


class Costs:
    def __init__(self, SP):
        self.SP = SP
        self.med = {}
        for key, g in SP.groupby(["liq", "gb", "period"], observed=True):
            self.med[key] = {w: (g["sp" + w].median(), g["sp" + w].notna().sum()) for w in QWIN}
        self.med2 = {}
        for key, g in SP.groupby(["liq", "period"], observed=True):
            self.med2[key] = {w: (g["sp" + w].median(), g["sp" + w].notna().sum()) for w in QWIN}
        self.fb = 0

    def spread(self, liq, gb, per, w):
        v = self.med.get((liq, gb, per), {}).get(w, (np.nan, 0))
        if v[1] >= 20 and np.isfinite(v[0]):
            return v[0]
        self.fb += 1
        return self.med2.get((liq, per), {}).get(w, (np.nan, 0))[0]

    def table(self, A, e, x, mult=1.0):
        """per-row round-trip cost in bps."""
        out = np.zeros(len(A))
        cache = {}
        for i, (liq, gb, per) in enumerate(zip(A["liq"].astype(str), A["gb"], A["period"])):
            k = (liq, gb, per)
            if k not in cache:
                se = self.spread(liq, gb, per, "0931" if e == "31" else "0935")
                sx = self.spread(liq, gb, per, "1555" if x == "1555" else "0935")
                cache[k] = 0.5 * mult * se + 0.5 * mult * sx + COMM_BPS
            out[i] = cache[k]
        return out


def add_costs(A, C):
    for e, x in ENX:
        A[f"c1_{e}_{x}"] = C.table(A, e, x, 1.0)
        A[f"c15_{e}_{x}"] = C.table(A, e, x, 1.5)
    return A


def cellrows(A, keys, e, x, mult="c1"):
    rows = []
    k = f"{e}_{x}"
    for key, g in A.groupby(keys, observed=True):
        key = key if isinstance(key, tuple) else (key,)
        a = stat(g[f"abn_{k}"], g["day"])
        net = g[f"abn_{k}"] - g[f"{mult}_{k}"]
        nn = stat(net, g["day"])
        r = stat(g[f"raw_{k}"], g["day"])
        rn = stat(g[f"raw_{k}"] - g[f"{mult}_{k}"], g["day"])
        rows.append(dict(zip(keys, key), entry=e, exit=x, n=a["n"], gross=a["mean"], median=a["median"], hit=a["hit"], t_gross=a["t"],
                         wmean=a["wmean"], cost=float(g[f"{mult}_{k}"][np.isfinite(g[f"abn_{k}"])].mean()), net=nn["mean"],
                         t_net=nn["t"], breakeven=a["mean"], raw_gross=r["mean"], raw_t=r["t"], raw_net=rn["mean"],
                         raw_t_net=rn["t"], raw_hit=r["hit"]))
    return pd.DataFrame(rows)


def cs(r, g="gross", n="net", t="t_net"):
    if r is None:
        return ""
    return f"{f0(r[g])}/{f0(r[n])} ({f0(r[t], 1)}){'*' if r['n'] < 100 else ''}"


def simulate_rule(T, sess, years, label=""):
    """T: DataFrame with columns day(j), date, w, r (net return, fraction). Intraday, max 5 concurrent (1/5 capital each)."""
    if not len(T):
        return None
    S = len(sess)
    pnl = np.zeros(S)
    pos = np.zeros(S)
    jmap = {int(j): k for k, j in enumerate(sess["j"])}
    for j, g in T.groupby("day"):
        k = jmap.get(int(j))
        if k is None:
            continue
        sw = g["w"].sum()
        sc = min(1.0, 5.0 / sw)
        pnl[k] = (g["w"] * g["r"]).sum() / 5.0 * sc
        pos[k] = sw * sc
    eq = np.cumprod(1 + pnl)
    r = T["r"].to_numpy()
    top = np.sort(r)[::-1][:max(1, int(math.ceil(0.05 * len(r))))]
    tot = r.sum()
    return dict(sampled=len(T), trades_yr=pos.sum() / years, mean_net_bps=float(pnl.sum() * 5.0 / pos.sum() * 1e4),
                uncapped_bps=float((T["w"] * T["r"]).sum() / T["w"].sum() * 1e4),
                hit=float((r > 0).mean()), ann_ret=pnl.mean() * 252, cagr=eq[-1] ** (252 / S) - 1,
                sharpe=pnl.mean() / pnl.std() * math.sqrt(252) if pnl.std() > 0 else np.nan,
                maxdd=float((eq / np.maximum.accumulate(eq) - 1).min()), worst_day=float(pnl.min()),
                top5_share=float(top.sum() / tot) if tot > 0 else np.nan)


# ------------------------------------------------------------------ analyze
def pivot_cells(CR, rowkeys, valfn, cols=ENX):
    rows = []
    for key, g in CR.groupby(rowkeys, sort=False, observed=True):
        key = key if isinstance(key, tuple) else (key,)
        row = dict(zip(rowkeys, key))
        row["N"] = int(g["n"].max())
        for e, x in cols:
            r = g[(g["entry"] == e) & (g["exit"] == x)]
            row[ENX_LAB[(e, x)]] = valfn(r.iloc[0]) if len(r) else ""
        rows.append(row)
    return pd.DataFrame(rows)


def analyze():
    W = []
    w = W.append
    cal = ee()
    A, fun = build_trades()
    SP, nq_sample = load_spreads()
    C = Costs(SP)
    A = add_costs(A, C)
    sess = pd.read_csv(cdir("") / "sessions.csv.gz", parse_dates=["date"])
    sess_c = sess[(sess["date"] >= pd.Timestamp(SPLIT)) & (sess["date"] <= pd.Timestamp("2026-11-20"))].reset_index(drop=True)
    years = (pd.Timestamp("2026-11-20") - pd.Timestamp(SPLIT)).days / 365.25
    prep = json.loads((cdir("") / "funnel_prep.json").read_text())
    NN = A[A["arm"] == "NONEWS"].copy()
    NW = A[A["arm"] == "NEWS"].copy()
    mwflag = NN["mw"].to_numpy()

    w("# Study #4: can a small retail account fade NO-NEWS overnight gaps? Real 1-minute fills and real quoted spreads\n")
    w("Script: `scripts/gap_fade_study.py` (hypotheses and every parameter are in its docstring, written before any outcome was "
      "computed). Re-run from cache: `.venv/bin/python scripts/gap_fade_study.py --stage analyze` (full pipeline incl. downloads: "
      "`--stage all`; `--stage prep` rebuilds the sample from the study-3 daily cache). sec.gov was never contacted. "
      "Units: bps unless stated. t-stats are clustered by trading day (NaN if < 30 day-clusters). `*` marks N<100. "
      "FADE = trade against the gap direction; positive = reversion.\n")
    w("**Quotes endpoint:** Alpaca historical SIP quotes (`/v2/stocks/{sym}/quotes`, feed=sip) WERE available on this plan; the "
      "spreads below are measured, not proxied. Only the 09:31-09:32, 09:35-09:36 and 15:55-15:56 windows were downloaded "
      "(not the whole 09:30-09:36). Exit spreads for 10:30 and 12:00 exits were not measured: the 09:35 spread is used "
      "(conservative, spreads narrow during the day).\n")

    # ---------------- funnel
    w("## Data funnel\n")
    rows = [(k, f"{v:,}") for k, v in prep.items()]
    rows += [(k, f"{v:,}") for k, v in fun.items() if k not in ("sampled gap-days",)]
    nn_ok = NN[NN["E35"].notna() & NN["X35_1555"].notna()]
    rows += [("NO-NEWS usable with 09:35 entry and 15:55 exit", f"{len(nn_ok):,}"),
             ("  of which DISC / CONF", f"{(nn_ok.period == 'DISC').sum():,} / {(nn_ok.period == 'CONF').sum():,}"),
             ("NEWS usable with 09:35 entry and 15:55 exit", f"{int((NW['E35'].notna() & NW['X35_1555'].notna()).sum()):,}"),
             ("quote sample requested", f"{nq_sample:,}"),
             ("quote sample with a valid 09:31 / 09:35 / 15:55 spread (coverage >= 50% of the minute)",
              f"{SP['sp0931'].notna().sum():,} / {SP['sp0935'].notna().sum():,} / {SP['sp1555'].notna().sum():,}"),
             ("quote windows truncated at 8 pages (80k quotes) 09:31 / 09:35 / 15:55",
              f"{int(SP['tr0931'].sum())} / {int(SP['tr0935'].sum())} / {int(SP['tr1555'].sum())}")]
    w(md(pd.DataFrame(rows, columns=["step", "count"])))
    w("\nSampling weights: cells below use the unweighted sample (uniform inside each period x arm x direction x gap-bucket "
      "stratum). Pooling across gap buckets would need weights; the report therefore never pools gap buckets except in the rule "
      "simulation, which uses the stratum weights.\n")

    # ---------------- spreads
    w("## Measured quoted spreads (time-weighted, bps of mid; median over sampled NO-NEWS gap-days)\n")
    rows = []
    for (per, liq, gb), g in SP.groupby(["period", "liq", "gb"], sort=False):
        rows.append(dict(period=per, liq=liq, gap=gb, n=len(g), s0931=g["sp0931"].median(), s0935=g["sp0935"].median(),
                         s1555=g["sp1555"].median(), p90_0935=g["sp0935"].quantile(0.9), n_0931=g["sp0931"].notna().sum(),
                         n_0935=g["sp0935"].notna().sum(), n_1555=g["sp1555"].notna().sum()))
    ST = pd.DataFrame(rows)
    ST["_l"] = ST["liq"].map({l: i for i, l in enumerate(LIQ_LAB)})
    ST["_g"] = ST["gap"].map({g: i for i, g in enumerate(GB_LAB)})
    ST = ST.sort_values(["period", "_l", "_g"], ascending=[False, True, True]).drop(columns=["_l", "_g"])
    ST.to_csv(RES / "gap_fade_spreads.csv", index=False)
    S2 = ST.copy()
    for c in ("s0931", "s0935", "s1555", "p90_0935"):
        S2[c] = S2[c].map(lambda v: f"{v:.1f}")
    w(md(S2))
    allsp = SP.groupby("liq", observed=True)[["sp0931", "sp0935", "sp1555"]].median().round(1)
    w("\nAll periods and gap buckets, median by liquidity: " + "; ".join(
        f"{i}: {r.sp0931:.1f} / {r.sp0935:.1f} / {r.sp1555:.1f}" for i, r in allsp.iterrows()) + " (09:31 / 09:35 / 15:55).")
    w(f"Cost lookups that fell back to liquidity x period medians (< 20 measurements in the liq x gap x period cell): {C.fb} "
      f"(counted per distinct cell, entry/exit window and cost multiple).\n")

    # ---------------- open print vs entry
    w("## Where the 'daily-open' edge goes: fade P&L already gone between the 09:30 print and the entry bar (NO-NEWS, raw, bps)\n")
    rows = []
    for (per, dr, gb), g in NN.groupby(["period", "dir", "gb"], sort=False):
        s31, s35 = stat(g["slip_open_entry31"], g["day"]), stat(g["slip_open_entry35"], g["day"])
        rows.append((per, dr, gb, s31["n"], f0(s31["mean"], 1), f0(s31["t"], 1), f0(s35["mean"], 1), f0(s35["t"], 1)))
    w(md(pd.DataFrame(rows, columns=["period", "dir", "|G|", "N", "09:30 open -> 09:31 open (t)", "t", "09:30 open -> 09:35 open", "t "])))
    w("\nPositive = the stock had already reverted (moved in the fade direction) by that much before the entry bar, i.e. fade P&L that "
      "a daily-open-print study credits but nobody can capture; negative = the gap had continued against the fade trade.\n")

    # ---------------- core cells: NO-NEWS
    keys = ["period", "dir", "gb", "liq"]
    NNa = NN.assign(liq=NN["liq"].astype(str))
    NNall = NNa.assign(liq="all")
    allrows = []
    for e, x in ENX:
        for mult in ("c1", "c15"):
            cr = pd.concat([cellrows(NNa, keys, e, x, mult), cellrows(NNall, keys, e, x, mult)])
            cr["cost_mult"] = 1.0 if mult == "c1" else 1.5
            allrows.append(cr)
    CR = pd.concat(allrows, ignore_index=True)
    CR.to_csv(RES / "gap_fade_cells.csv", index=False)
    CR1 = CR[CR["cost_mult"] == 1.0]
    liq_order = {l: i for i, l in enumerate(LIQ_LAB + ["all"])}
    gb_order = {g: i for i, g in enumerate(GB_LAB)}

    def sorted_(df):
        df = df.copy()
        df["_a"] = df["liq"].map(liq_order)
        df["_b"] = df["gb"].map(gb_order)
        return df.sort_values(["period", "_b", "_a"], ascending=[False, True, True]).drop(columns=["_a", "_b"])

    for side, dr in (("LONG side (fade DOWN gaps = BUY, no borrow needed)", "down"), ("SHORT side (fade UP gaps = intraday SHORT, needs a locate)", "up")):
        w(f"## NO-NEWS fade, {side}: abnormal (vs SPY) gross / net of measured spread + 2 bps (t of net) [1.0x spread]\n")
        sub = sorted_(CR1[CR1["dir"] == dr])
        T = pivot_cells(sub, ["period", "gb", "liq"], lambda r: cs(r))
        w(md(T))
        w("")
        w(f"### {dr} gaps, pessimistic 1.5x measured spread: abnormal gross / net (t)\n")
        sub = sorted_(CR[(CR["cost_mult"] == 1.5) & (CR["dir"] == dr)])
        w(md(pivot_cells(sub, ["period", "gb", "liq"], lambda r: cs(r))))
        w("")
        w(f"### {dr} gaps, RAW (unhedged, what a retail trader earns): gross / net (t)\n")
        sub = sorted_(CR1[CR1["dir"] == dr])
        w(md(pivot_cells(sub, ["period", "gb", "liq"], lambda r: cs(r, "raw_gross", "raw_net", "raw_t_net"))))
        w("")
        w(f"### {dr} gaps: median, hit rate, 1%-winsorised mean, cost and breakeven (gross abnormal mean) for 09:35 -> 15:55 and 09:31 -> 15:55\n")
        rows = []
        for r in sorted_(CR1[(CR1["dir"] == dr) & (CR1["exit"] == "1555")]).itertuples():
            rows.append((r.period, r.gb, r.liq, r.entry, r.n, f0(r.gross, 1), f0(r.median, 1), f"{r.hit:.1%}", f0(r.wmean, 1),
                         f"{r.cost:.1f}", f0(r.net, 1), f0(r.breakeven, 1), f0(r.raw_gross, 1)))
        w(md(pd.DataFrame(rows, columns=["period", "|G|", "liq", "entry", "N", "gross", "median", "hit", "winsor mean", "cost bps",
                                         "net", "breakeven cost", "raw gross"])))
        w("")

    # ---------------- NEWS arm and difference
    w("## NEWS arm and NEWS minus NO-NEWS (abnormal gross fade, all liquidity, no costs; t of the difference clustered by day)\n")
    rows = []
    for per in ("DISC", "CONF"):
        for dr in ("down", "up"):
            for gb in GB_LAB:
                for e, x in [("31", "1555"), ("35", "1555"), ("35", "1030")]:
                    k = f"abn_{e}_{x}"
                    a = NW[(NW.period == per) & (NW.dir == dr) & (NW.gb == gb)]
                    b_ = NN[(NN.period == per) & (NN.dir == dr) & (NN.gb == gb)]
                    sa, sb = stat(a[k], a["day"]), stat(b_[k], b_["day"])
                    d, sd = cl_diff(a[k].to_numpy(), a["day"].to_numpy(), b_[k].to_numpy(), b_["day"].to_numpy())
                    rows.append((per, dr, gb, ENX_LAB[(e, x)], f"{sa['n']}/{sb['n']}", f0(sa["mean"], 1), f0(sa["t"], 1),
                                 f0(sb["mean"], 1), f0(sb["t"], 1), f0(-d, 1), f0(-tval(d, sd), 1)))
    NWT = pd.DataFrame(rows, columns=["period", "dir", "|G|", "trade", "N news/no-news", "NEWS fade", "t", "NO-NEWS fade", "t ",
                                      "NEWS minus NO-NEWS (fade)", "t  "])
    NWT.to_csv(RES / "gap_fade_news_vs_nonews.csv", index=False)
    w(md(NWT))
    w("\nExpectation: NEWS about zero or negative fade return, so NEWS minus NO-NEWS is negative in fade terms (equivalently news gaps "
      "continue relative to no-news gaps).\n")

    # ---------------- sector control
    w("## Sector / market-wide gap control (NO-NEWS, 09:35 -> 15:55): with and without market-wide gap days\n")
    w("Market-wide gap day = |cross-sectional median raw gap of eligible panel stocks| > 1%. Cell = abnormal gross / net (t) [N].\n")
    rows = []
    for per in ("DISC", "CONF"):
        for dr in ("down", "up"):
            for gb in GB_LAB:
                g = NNa[(NNa.period == per) & (NNa.dir == dr) & (NNa.gb == gb)]
                row = [per, dr, gb]
                for lab, gg in (("all", g), ("ex market-wide days", g[~g.mw]), ("market-wide days only", g[g.mw])):
                    k = "35_1555"
                    a = stat(gg[f"abn_{k}"], gg["day"])
                    nt = stat(gg[f"abn_{k}"] - gg[f"c1_{k}"], gg["day"])
                    row.append(f"{f0(a['mean'])}/{f0(nt['mean'])} ({f0(nt['t'], 1)}) [{a['n']}]")
                rows.append(row)
    w(md(pd.DataFrame(rows, columns=["period", "dir", "|G|", "all", "ex market-wide days", "market-wide days only"])))
    w("")

    # ---------------- QUIET
    w("## QUIET subset (days from 2026-04-29): NO-NEWS vs QUIET (also no cached headline) vs NEWS, 09:35 -> 15:55, abnormal gross / net (t) [N]\n")
    qe = A[A["quiet_era"]]
    rows = []
    for dr in ("down", "up"):
        for gb in GB_LAB + ["all"]:
            row = [dr, gb]
            for lab, gg in (("NO-NEWS (quiet era)", qe[qe.arm == "NONEWS"]), ("QUIET", qe[qe.quiet]), ("NEWS", qe[qe.arm == "NEWS"])):
                gg = gg[(gg.dir == dr) & ((gg.gb == gb) if gb != "all" else True)]
                k = "35_1555"
                a = stat(gg[f"abn_{k}"], gg["day"])
                nt = stat(gg[f"abn_{k}"] - gg[f"c1_{k}"], gg["day"])
                row.append(f"{f0(a['mean'])}/{f0(nt['mean'])} ({f0(nt['t'], 1)}) [{a['n']}]")
            rows.append(row)
    w(md(pd.DataFrame(rows, columns=["dir", "|G|", "NO-NEWS (quiet era)", "QUIET", "NEWS"])))
    w("\nThe cached headline feed (fiscal.ai) starts 2026-04-29 and is not a complete wire: QUIET is a stricter but still imperfect "
      "'no news' flag. Costs use the NO-NEWS cell medians.\n")

    # ---------------- discovery -> confirmation
    w("## Discovery -> confirmation (NO-NEWS, net of measured spread, abnormal returns)\n")
    D = CR1[(CR1["period"] == "DISC") & (CR1["liq"] != "all")]
    Dx = D[D["n"] >= 100].copy()
    Dx["p"] = [pnorm_sf(t) if np.isfinite(t) else 1.0 for t in Dx["t_net"]]
    Dx["bh"] = bh_survivors(Dx["p"].to_numpy(), 0.10) if len(Dx) else False
    sel = Dx[(Dx["net"] > 0) & (Dx["t_net"] > 2.5)].copy()
    ncell = len(Dx)
    w(f"Cells in DISCOVERY (dir x gap bucket x liquidity x entry x exit; N>=100): **{ncell}** (of {len(D)} possible). Positive net mean in "
      f"discovery: {int((Dx['net'] > 0).sum())}; net t>2.5: **{len(sel)}**. Expected false positives at one-sided t>2.5 "
      f"(p=0.0062): {ncell * 0.0062:.1f}. Benjamini-Hochberg 10% survivors (one-sided p of net>0 over all examined cells): "
      f"**{int(Dx['bh'].sum())}**. (Cells overlap heavily: entries, exits and neighbouring buckets are strongly correlated, so "
      f"false positives come in clumps.)\n")
    Cc = CR1[(CR1["period"] == "CONF") & (CR1["liq"] != "all")]
    keycols = ["dir", "gb", "liq", "entry", "exit"]
    if len(sel):
        M = sel.merge(Cc, on=keycols, how="left", suffixes=("_d", "_c"))
        M["bh"] = M["bh"]
        tb = pd.DataFrame({"cell": M["dir"] + " " + M["gb"] + " " + M["liq"] + " " + M["entry"].map(lambda e: "09:31" if e == "31" else "09:35")
                           + "->" + M["exit"].map(lambda x: x[:2] + ":" + x[2:]),
                           "N d": M["n_d"], "gross d": M["gross_d"].map(f0), "net d": M["net_d"].map(f0), "t d": M["t_net_d"].map(lambda v: f0(v, 1)),
                           "BH10": np.where(M["bh"], "yes", "no"),
                           "N c": M["n_c"].fillna(0).astype(int), "gross c": M["gross_c"].map(f0), "net c": M["net_c"].map(f0),
                           "t c": M["t_net_c"].map(lambda v: f0(v, 1)), "raw net c": M["raw_net_c"].map(f0),
                           "confirmed (net>0, t>2)": np.where((M["net_c"] > 0) & (M["t_net_c"] > 2), "YES", "no")})
        w(md(tb))
        w(f"\nConfirmed (net>0 and t>2): **{int(((M['net_c'] > 0) & (M['t_net_c'] > 2)).sum())} / {len(M)}**; same sign (net>0): "
          f"{int((M['net_c'] > 0).sum())} / {len(M)}.\n")
        sel.to_csv(RES / "gap_fade_selected.csv", index=False)
    else:
        w("**No discovery cell has net mean > 0 with clustered t > 2.5 after measured spreads.** There is nothing to confirm.\n")
    # honest context: best discovery cells and what happened in confirmation
    top = Dx.sort_values("t_net", ascending=False).head(10)
    if len(top):
        M2 = top.merge(Cc, on=keycols, how="left", suffixes=("_d", "_c"))
        w("### Ten best DISCOVERY cells by net t (for context, not selected unless listed above)\n")
        w(md(pd.DataFrame({"cell": M2["dir"] + " " + M2["gb"] + " " + M2["liq"] + " " + M2["entry"] + "->" + M2["exit"],
                           "N d": M2["n_d"], "net d (t)": M2["net_d"].map(f0) + " (" + M2["t_net_d"].map(lambda v: f0(v, 1)) + ")",
                           "N c": M2["n_c"].fillna(0).astype(int),
                           "net c (t)": M2["net_c"].map(f0) + " (" + M2["t_net_c"].map(lambda v: f0(v, 1)) + ")"})))
        w("")

    # ---------------- rules
    w("## Tradable rule, CONFIRMATION only (2024-01-01..2026-11-20), intraday, max 5 concurrent positions (1/5 of capital each)\n")
    w("Daily P&L = sum(w r)/5 x min(1, 5/sum w) with stratum sampling weights w (see docstring); the sample has minute data for "
      "only a fraction of qualifying gap-days, so day-to-day P&L is noisier than reality: Sharpe is understated and drawdown "
      "overstated. Returns are net of measured spread (1.0x) + 2 bps. The hedge in 'abnormal' is free in this table (no SPY "
      "transaction cost), so RAW is the retail-realistic line.\n")
    conf = NN[NN["period"] == "CONF"]
    rules = []
    if len(sel):
        best = sel.sort_values("t_net", ascending=False).drop_duplicates(["dir", "gb", "liq"])
        rules.append(("SELECTED survivors (best variant per dir x gap x liq)", [(r.dir, r.gb, r.liq, r.entry, r.exit) for r in best.itertuples()]))
    def refcells(dr, liqs, gbs, e, x):
        return [(dr, g, l, e, x) for g in gbs for l in liqs]
    rules += [("REFERENCE (not selected): long, all NO-NEWS down gaps, liq>=5M, 09:35->15:55", refcells("down", LIQ_LAB, GB_LAB, "35", "1555")),
              ("REFERENCE: long, down gaps, liq>=25M, 09:35->15:55", refcells("down", LIQ_LAB[1:], GB_LAB, "35", "1555")),
              ("REFERENCE: long, down gaps 4-7%, liq>=25M, 09:35->15:55", refcells("down", LIQ_LAB[1:], GB_LAB[:1], "35", "1555")),
              ("REFERENCE: long, down gaps, liq>=5M, 09:35->12:00", refcells("down", LIQ_LAB, GB_LAB, "35", "1200")),
              ("REFERENCE: short, all NO-NEWS up gaps, liq>=25M, 09:35->15:55 (needs locate)", refcells("up", LIQ_LAB[1:], GB_LAB, "35", "1555"))]
    def trades_for(cells, df, basis, stop=False, extra=None):
        out = []
        for (dr, gb, liq, e, x) in cells:
            g = df[(df["dir"] == dr) & (df["gb"] == gb) & (df["liq"].astype(str) == liq)]
            if extra is not None:
                g = g[extra(g)]
            k = f"{e}_{x}"
            col = f"{basis}{'S' if stop else ''}_{k}"
            r = (g[col] - g[f"c1_{k}"]) / 1e4
            out.append(pd.DataFrame({"day": g["day"], "w": g["w"], "r": r, "date": g["date"], "side": g["side"], "stopped": g[f"stopped_{k}"]}))
        T = pd.concat(out) if out else pd.DataFrame(columns=["day", "w", "r", "date"])
        return T[np.isfinite(T["r"])]
    SR = []
    for name, cells in rules:
        for basis in ("raw", "abn"):
            for var, kw in (("base", {}), ("excl. market-wide days", {"extra": lambda g: ~g["mw"]}),
                            ("-8% stop", {"stop": True}),
                            ("QUIET only", {"extra": lambda g: g["quiet"]})):
                T = trades_for(cells, conf, basis, **kw)
                for side_lab, sidev in (("both", None), ("long-only", 1.0), ("short-only", -1.0)):
                    TT = T if sidev is None else T[T["side"] == sidev]
                    if sidev is not None and not len(TT):
                        continue
                    if var != "base" and sidev is not None:
                        continue
                    r = simulate_rule(TT, sess_c, years)
                    if r is None:
                        continue
                    SR.append(dict(rule=name, basis=basis, variant=var, side=side_lab, **r))
    SRd = pd.DataFrame(SR)
    SRd.to_csv(RES / "gap_fade_rules.csv", index=False)

    def fmtsr(d):
        d = d.copy()
        d["trades_yr"] = d["trades_yr"].round(0).astype(int)
        d["mean_net_bps"] = d["mean_net_bps"].round(1)
        d["uncapped_bps"] = d["uncapped_bps"].round(1)
        for c in ("ann_ret", "cagr", "maxdd", "worst_day", "top5_share", "hit"):
            d[c] = d[c].map(lambda v: "n/a (net<=0)" if pd.isna(v) else f"{v:.1%}")
        d["sharpe"] = d["sharpe"].round(2)
        return d.rename(columns={"trades_yr": "trades/yr", "mean_net_bps": "net bps/trade (capped portfolio)", "uncapped_bps": "net bps/trade (all qualifying, weighted)", "ann_ret": "ann. return", "maxdd": "max DD",
                                 "worst_day": "worst day", "top5_share": "top-5% trades' share of P&L", "sampled": "N sampled"})
    if len(SRd):
        w("### Base case (all qualifying NO-NEWS gap-days, market-wide days included)\n")
        w(md(fmtsr(SRd[(SRd["variant"] == "base")].drop(columns=["variant"]))))
        w("\n### Variants (long and short combined as the rule defines): excluding market-wide gap days, with the -8% stop, QUIET-era subset only\n")
        w(md(fmtsr(SRd[(SRd["variant"] != "base") & (SRd["side"] == "both")].drop(columns=["side"]))))
    w("\n'net bps/trade (capped portfolio)' is the mean per position actually held under the 5-position cap (each day weighted by "
      "its positions, so quiet days with 1-2 gaps count as much as busy market-wide days); the 'all qualifying, weighted' column is the "
      "plain stratum-weighted mean over every qualifying gap-day. They differ because busy days (many gaps, often market-wide) have "
      "different returns than quiet days. 'top-5%' is n/a when total net P&L <= 0.\n")
    w("\nThe QUIET-only variant has very few sampled trades (see N sampled); it cannot support a conclusion.\n")

    # ---------------- adverse selection
    w("## Adverse selection: how bad is a gap that turned out to be real news you did not see? (NO-NEWS, raw fade return, 09:35 -> 15:55, before costs)\n")
    rows = []
    for lab, g in (("LONG all periods", NN[NN.side > 0]), ("LONG CONF", NN[(NN.side > 0) & (NN.period == "CONF")]),
                   ("LONG CONF liq>=25M", NN[(NN.side > 0) & (NN.period == "CONF") & (NN.liq.astype(str) != "5-25M")]),
                   ("SHORT all periods", NN[NN.side < 0]), ("SHORT CONF", NN[(NN.side < 0) & (NN.period == "CONF")])):
        x = g["raw_35_1555"].dropna().to_numpy()
        xs = g["rawS_35_1555"].dropna().to_numpy()
        q = np.percentile(x, [1, 5, 25, 50, 75, 95, 99])
        k = max(1, int(round(0.01 * len(x))))
        rows.append((lab, len(x), *[f0(v) for v in q], f0(np.sort(x)[:k].mean()), f0(x.min()), f"{(x <= -800).mean():.1%}",
                     f0(x.mean(), 1), f0(xs.mean(), 1), f"{g['stopped_35_1555'].mean():.1%}"))
    w(md(pd.DataFrame(rows, columns=["set", "N", "p1", "p5", "p25", "p50", "p75", "p95", "p99", "mean of worst 1%", "min",
                                     "share <= -8%", "mean (no stop)", "mean with -8% stop", "share stopped"])))
    w("\nStop = -8% on minute lows (long) / highs (short) from the entry bar, filled at the stop price (or the bar open if it gapped "
      "through). Real stops can slip more, and halts (LULD) can freeze a position; no market impact or partial fills are modelled.\n")

    # ---------------- placebo
    w("## Placebo: random no-news NON-gap days (|G|<1%) of the same symbols, direction copied from the matched gap-day (abnormal and raw fade return, gross)\n")
    PLB = pd.read_csv(cdir("") / "placebo.csv.gz")
    FT = pd.read_csv(cdir("") / "features.csv.gz")
    PLm = PLB.merge(FT, on=["sym", "j"], how="inner")
    PLm["side"] = np.where(PLm["dir"] == "down", 1.0, -1.0)
    PLm["day"] = PLm["j"]
    rows = []
    for dr in ("down", "up", "both"):
        g = PLm if dr == "both" else PLm[PLm["dir"] == dr]
        row = [dr, len(g)]
        for e, x in ENX:
            k = f"{e}_{x}"
            with np.errstate(invalid="ignore", divide="ignore"):
                rs = g["X" + k] / g["E" + e] - 1
                rb = g["SX" + k] / g["SE" + e] - 1
            a = stat(g["side"] * (rs - rb) * 1e4, g["day"])
            r = stat(g["side"] * rs * 1e4, g["day"])
            row.append(f"{f0(a['mean'], 1)} ({f0(a['t'], 1)}) / raw {f0(r['mean'], 1)} ({f0(r['t'], 1)})")
        rows.append(row)
    w(md(pd.DataFrame(rows, columns=["direction", "N placebo"] + [ENX_LAB[k] for k in ENX])))
    w("\nSeveral placebo cells deviating from zero would flag a benchmark/drift problem rather than a gap effect. Real gap-day "
      "effects in the tables above should be read against these numbers.\n")

    # ---------------- limitations
    w("## Limitations\n")
    for s in [
        "Survivorship: tickers come from companies with a current ticker in the EDGAR universe study (CIKs without a current ticker were "
        "dropped in study #2), so delisted/acquired/bankrupt names are absent and ticker reuse in Alpaca history cannot be excluded. "
        "Names that collapsed after a gap and later delisted are exactly the bad outcomes for dip-buyers, so long-side results are "
        "biased upward.",
        "The sample is restricted to companies with an 8-K history (all US-listed operating companies with a submissions file), which "
        "excludes ETFs, ADRs and most foreign filers (10-K/20-F/6-K). Their gaps are not in the study.",
        "'No 8-K' is not 'no news'. Earnings via press release (the 8-K 2.02 can be filed up to 4 business days later), analyst "
        "actions, sector/macro news, offerings priced on the wire and so on remain in NO-NEWS. QUIET (headline feed, only since 2026-04-29, "
        "incomplete) is a partial correction with a tiny sample.",
        "Fills: the minute-bar OPEN is assumed to be the entry price and the bar CLOSE the exit price, plus half the median quoted "
        "spread each way. A marketable order in a fast gap stock can fill beyond the quote; limit orders may not fill at all (the fade "
        "trades that revert fastest are the ones you miss). No market impact, no queue position, no partial fills.",
        "Spreads are measured from SIP quote updates on a random 3,000 NO-NEWS gap-days, taken as the medians of liquidity x gap "
        "bucket x period cells and applied to all trades of the cell (NEWS arm included, whose spreads may be wider). They are "
        "SIP quote-stream spreads, not necessarily the protected NBBO of retail execution; the stream is cleaned of crossed/locked "
        "quotes and spreads above 20% of mid. 10:30 and 12:00 exit spreads were not measured (09:35 spread used).",
        "Halts and LULD: big gaps often open late or trade halted; a stock whose 09:30 bar is missing or whose first trade came after "
        "09:35 is dropped from the entry (so very late openers are excluded, which flatters results), and a halted position cannot exit.",
        "Borrow: intraday shorts (fading up gaps) need a locate and often are hard-to-borrow exactly on big up gaps; no borrow fee or "
        "availability is modelled. The long side needs none.",
        "The price filter uses an estimated unadjusted previous close (adjusted close x raw/adjusted open ratio), which fails only for splits "
        "falling on the gap day itself. Dollar-volume and gap filters come from adjustment=all daily bars.",
        "The rule simulation scales a sample to the population with stratum weights; the daily P&L path is therefore noisy and overstated in "
        "drawdown, understated in Sharpe. Results rest on a few hundred to a few thousand sampled trades; t-statistics are clustered by day "
        "only (same-symbol repeat gaps are not clustered).",
        "Selection used the abnormal (SPY-hedged) return; the retail line is RAW, which adds market beta (long dip-buying is "
        "positively exposed to the market going up during the day).",
        "Many decisions were made before seeing outcomes, but the 2024-26 confirmation period was also the period in which study #3 "
        "reported its NO-NEWS fade result, so it is not an untouched hold-out for the idea itself, only for the cell selection.",
    ]:
        w(f"- {s}")
    # hand-written narrative above MARK is preserved, generated tables below it are replaced
    pth = RES / "gap_fade.md"
    old = pth.read_text() if pth.exists() else ""
    head = old.split(MARK)[0] if MARK in old else ""
    pth.write_text(head + MARK + "\n\n" + "\n".join(W) + "\n")
    log("wrote results/gap_fade.md")


STAGES = dict(prep=stage_prep, minute=stage_minute, features=stage_features, quotes=stage_quotes, analyze=analyze)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["all", "prep", "minute", "features", "quotes", "analyze"])
    a = ap.parse_args()
    order = ["prep", "minute", "features", "quotes", "analyze"]
    for s in order if a.stage == "all" else [a.stage]:
        if s == "prep" and a.stage == "all" and (GF / "sample.csv.gz").exists():
            continue  # prep is deterministic; rebuild explicitly with --stage prep
        STAGES[s]()


if __name__ == "__main__":
    main()
