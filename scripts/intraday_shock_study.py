#!/usr/bin/env python
"""Intraday-shock collateral study: when a mega-cap LEADER makes a sharp move DURING the session, do its economically
linked names (LLM-written links, data/collateral/links_llm.csv) keep moving in the predicted direction over the next
5-60 minutes, enough to cover costs?

    .venv/bin/python scripts/intraday_shock_study.py --stage select|download|analyze|all
Only Alpaca market-data GET requests (SIP, 1-minute bars, adjustment=raw), hard-throttled to RATE_PER_MIN (shared account),
HTTP 429 back-off, every response cached on disk (data/intraday_shock/): a re-run downloads nothing. Credentials are read
from .env.alpaca and never printed.  Outputs: results/intraday_shock.md, results/intraday_shock_*.csv.

PRE-SPECIFIED DESIGN (fixed before any return was computed)
 Leaders: the N_LEAD (25) leaders of the link file with the highest dollar volume (data/gapwatch/universe_2026-12-05.csv)
   having >= 6 links with expected_sign != 0 and strength >= 2.  Linked: those links with strength >= 2, sign != 0,
   since_year <= 2025.  Events 2025-01-02..2026-11-30, regular hours; Dec 2024 is downloaded only as baseline warm-up.
 Bar convention: bar stamped s covers [s, s+1min).  Minute index i = minutes since 09:30 (bar 0 = 09:30).  Trigger bar m is
   observable at T = m+1 (its close); trailing-15 return = close[m]/close[m-15]-1 minus SPY's same (SPY-abnormal).  Entry =
   OPEN of bar m+2 (one full minute after the trigger bar closed); exit at h minutes later = open of bar m+2+h (h=5,15,30,60)
   and the 15:55 print (open of bar 385).  10:00 <= T <= 15:00.
 Shock: |r15| >= 1.5% (tier 'T15') or >= 2.5% (tier 'T25', detected separately) AND >= 4 x the leader's median |r15|
   (all minutes with index >= 15, pooled) over the previous 20 sessions; first trigger only: the raw condition must not
   have held in the 60 minutes before.  expected direction ed = sign(leader shock) * expected_sign.
 Linked-name returns are SPY-abnormal and signed by ed (positive = linked moves as predicted).  contemporaneous = same
   trailing 15 minutes.  Leader's own forward returns are signed by the shock direction (positive = continuation).
 Costs (bps, round trip) = 1.5 x median 15:55 quoted spread of results/gap_fade_spreads.csv (gap bucket 4-7%, liquidity
   bucket of the stock by prior-20-session median dollar volume, DISC row for 2025 / CONF row for 2026) + 2 fees, + 5 if
   the trade is short (ed < 0).  PROXY: no mid-day spread measurements exist in the project.
 Split: DISC = 2025, CONF = 2026.  SE clustered by day.
 PRIMARY rule: tier T15, all linked names, trade in direction ed, entry t+1 open -> t+30.
 SECONDARY rule: only UNDER-reactors: linked whose beta-implied move agrees with the link sign and whose
   contemporaneous move (signed by ed) < 25% of the beta-implied (beta = OLS slope of linked on leader daily SPY-abnormal
   returns over the prior 250 sessions, >= 150 obs; implied = beta * leader's r15).
 Cells (EXPLORATORY family): relation x horizon x leader direction x tier x {ALL,UNDER}; DISC n >= 50 and >= 15 day
   clusters; one-sided p of net t; Benjamini-Hochberg 10% in DISC; survivors checked in CONF.
   ESTABLISHED = DISC net t > 2.5 AND CONF net > 0 with t > 1.5.
 Placebo: same linked names, same clock minute, previous session of the leader without any T15 shock that day, same ed.
"""
import argparse
import json
import math
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "intraday_shock"
BARS = DATA / "bars"
DAILYX = DATA / "daily_extra"
RES = ROOT / "results"
NY = "America/New_York"
RATE_PER_MIN = 58  # hard cap for this script (limit ~200/min shared with another agent; own cap 60)
N_LEAD = int(__import__("os").environ.get("ISS_NLEAD", 25))
P_START, P_END = pd.Timestamp("2025-01-02"), pd.Timestamp("2026-11-30")
WARM_START = pd.Timestamp("2024-12-01")
SPLIT = pd.Timestamp("2026-01-01")
CUTOFF = pd.Timestamp("2026-07-01")
HORS = [5, 15, 30, 60]
HN = ["h5", "h15", "h30", "h60", "eod"]
EOD_IDX = 385
FEE, BORROW, SPREAD_MULT = 2.0, 5.0, 1.5
TIERS = {"T15": 0.015, "T25": 0.025}
MULT = 4.0


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ------------------------------------------------------------------ http (copied conventions from collateral_study / news_event_study)
def load_creds():
    env = {}
    for line in (ROOT / ".env.alpaca").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.replace("export ", "").strip()] = v.strip().strip("'\"")
    return {"APCA-API-KEY-ID": env["ALPACA_API_KEY_ID"], "APCA-API-SECRET-KEY": env["ALPACA_API_SECRET_KEY"]}


class Limiter:
    def __init__(self, per_min):
        self.iv, self.lock, self.next = 60.0 / per_min, threading.Lock(), 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next)
            self.next = t + self.iv
        time.sleep(max(0.0, t - now))

    def penalty(self, secs):  # push every thread back after a 429
        with self.lock:
            self.next = max(self.next, time.monotonic() + secs)


LIM = Limiter(RATE_PER_MIN)
_HEADERS = None
NREQ = [0, 0]  # requests, 429s


class ApiError(Exception):
    def __init__(self, code, body=""):
        super().__init__(f"HTTP {code}: {body[:160]}")
        self.code = code


def get_json(url, retries=12):
    global _HEADERS
    if _HEADERS is None:
        _HEADERS = load_creds()
    for attempt in range(retries):
        LIM.wait()
        NREQ[0] += 1
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=_HEADERS), timeout=60) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                NREQ[1] += 1
                LIM.penalty(15 + 10 * attempt)
                time.sleep(15 + 10 * attempt)
                continue
            if e.code >= 500:
                time.sleep(min(60, 2 ** attempt))
                continue
            raise ApiError(e.code, e.read().decode(errors="replace")) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            time.sleep(min(60, 2 ** attempt))
    raise ApiError(-1, "too many retries")


rfc = lambda ts: ts.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ selection
def select():
    links = pd.read_csv(ROOT / "data" / "collateral" / "links_llm.csv")
    uni = pd.read_csv(ROOT / "data" / "gapwatch" / "universe_2026-12-05.csv").set_index("symbol")
    f = links[(links.strength >= 2) & (links.expected_sign != 0)]
    cnt = f.groupby("leader").size()
    cand = cnt[cnt >= 6].index
    dv = uni["median_dollar_vol"].reindex(cand).dropna().sort_values(ascending=False)
    leaders = list(dv.index[:N_LEAD])
    L = f[f.leader.isin(leaders) & (f.since_year <= 2025)].copy()
    L = L[L.linked != L.leader]
    syms = ["SPY"] + leaders + sorted(set(L.linked) - set(leaders) - {"SPY"})
    return leaders, L.reset_index(drop=True), syms


# ------------------------------------------------------------------ download (resumable)
def months():
    return list(pd.date_range(WARM_START, P_END, freq="MS"))


def fetch_month(job):
    sym, m0 = job
    path = BARS / f"{sym}_{m0:%Y-%m}.csv.gz"
    if path.exists():
        return 0
    start = pd.Timestamp(m0, tz="UTC")
    end = min(start + pd.offsets.MonthBegin(1), pd.Timestamp("2026-12-01", tz="UTC"))
    rows, token = [], None
    try:
        while True:
            q = {"timeframe": "1Min", "start": rfc(start), "end": rfc(end), "limit": 10000, "adjustment": "raw", "feed": "sip"}
            if token:
                q["page_token"] = token
            d = get_json(f"https://data.alpaca.markets/v2/stocks/{sym}/bars?" + urllib.parse.urlencode(q))
            rows += d.get("bars") or []
            token = d.get("next_page_token")
            if not token:
                break
    except ApiError as e:
        if e.code in (400, 404, 422):
            rows = []
        else:
            log(f"FAIL {sym} {m0:%Y-%m}: {e}")
            return 1
    if rows:
        df = pd.DataFrame(rows)
        t = pd.to_datetime(df["t"], utc=True)
        loc = t.dt.tz_convert(NY)
        mi = loc.dt.hour * 60 + loc.dt.minute - 570
        keep = (mi >= 0) & (mi < 390)
        out = pd.DataFrame({"t": t[keep].dt.tz_convert("UTC").dt.tz_localize(None).astype("datetime64[ns]").astype("int64"),
                            "o": df["o"][keep], "c": df["c"][keep], "v": df["v"][keep]})
    else:
        out = pd.DataFrame({"t": [], "o": [], "c": [], "v": []})
    tmp = path.with_suffix(".tmp")
    out.to_csv(tmp, index=False, compression="gzip")
    tmp.rename(path)
    return 0


def stage_download(syms):
    BARS.mkdir(parents=True, exist_ok=True)
    DAILYX.mkdir(parents=True, exist_ok=True)
    jobs = [(s, m) for m in months() for s in syms if not (BARS / f"{s}_{m:%Y-%m}.csv.gz").exists()]
    log(f"download: {len(jobs)} symbol-months to fetch ({len(syms)} symbols x {len(months())} months), cap {RATE_PER_MIN} req/min")
    t0, fails = time.time(), 0
    with ThreadPoolExecutor(2) as ex:
        for i, r in enumerate(ex.map(fetch_month, jobs), 1):
            fails += r
            if i % 25 == 0:
                el = (time.time() - t0) / 60
                log(f"  {i}/{len(jobs)} done, {NREQ[0]} requests, {NREQ[1]} 429s, {el:.1f} min, ETA {(len(jobs)-i)*el/i:.1f} min")
    log(f"download finished: {NREQ[0]} requests, {NREQ[1]} 429s, {fails} failures, {(time.time()-t0)/60:.1f} min")
    return fails


def stage_daily_extra(syms, have):
    DAILYX.mkdir(parents=True, exist_ok=True)
    for s in syms:
        if s in have:
            continue
        p = DAILYX / f"{s}.csv.gz"
        if p.exists():
            continue
        rows, token = [], None
        while True:
            q = {"timeframe": "1Day", "start": "2023-10-01T00:00:00Z", "end": "2026-12-04T00:00:00Z", "limit": 10000, "adjustment": "all", "feed": "sip"}
            if token:
                q["page_token"] = token
            try:
                d = get_json(f"https://data.alpaca.markets/v2/stocks/{s}/bars?" + urllib.parse.urlencode(q))
            except ApiError as e:
                log(f"daily {s} failed {e}")
                break
            rows += d.get("bars") or []
            token = d.get("next_page_token")
            if not token:
                break
        df = pd.DataFrame(rows)
        if len(df):
            df = pd.DataFrame({"sym": s, "t": df["t"], "o": df["o"], "c": df["c"], "v": df["v"]})
        else:
            df = pd.DataFrame({"sym": [], "t": [], "o": [], "c": [], "v": []})
        df.to_csv(p, index=False, compression="gzip")


# ------------------------------------------------------------------ data loading
def load_daily(syms):
    import glob
    parts = [pd.read_csv(p, usecols=["sym", "t", "c", "v"]) for p in glob.glob(str(ROOT / "data" / "edgar_pilot" / "daily" / "*.gz"))]
    d = pd.concat(parts)
    d = d[d.sym.isin(syms)]
    have = set(d.sym)
    stage_daily_extra(syms, have)
    ex = [pd.read_csv(p, usecols=["sym", "t", "c", "v"]) for p in glob.glob(str(DAILYX / "*.csv.gz"))]
    ex = [e for e in ex if len(e)]
    if ex:
        d = pd.concat([d] + ex)
    d["date"] = pd.to_datetime(d["t"], utc=True).dt.tz_convert(NY).dt.tz_localize(None).dt.normalize()
    d = d.drop_duplicates(["sym", "date"])
    C = d.pivot(index="date", columns="sym", values="c").sort_index()
    V = d.pivot(index="date", columns="sym", values="v").sort_index()
    return C, V


def load_minute(syms):
    """-> sessions (DatetimeIndex), dict sym -> (O, C) arrays [session, 390] (NaN = no bar)"""
    frames = {}
    for s in syms:
        fs = [pd.read_csv(BARS / f"{s}_{m:%Y-%m}.csv.gz") for m in months() if (BARS / f"{s}_{m:%Y-%m}.csv.gz").exists()]
        fs = [f for f in fs if len(f)]
        frames[s] = pd.concat(fs) if fs else pd.DataFrame({"t": [], "o": [], "c": [], "v": []})

    def prep(df):
        t = pd.to_datetime(df["t"], unit="ns", utc=True).dt.tz_convert(NY)
        return t.dt.tz_localize(None).dt.normalize(), (t.dt.hour * 60 + t.dt.minute - 570).to_numpy()

    sd, _ = prep(frames["SPY"])
    sessions = pd.DatetimeIndex(sorted(sd.unique()))
    pos = {d: i for i, d in enumerate(sessions)}
    out = {}
    for s, df in frames.items():
        O = np.full((len(sessions), 390), np.nan)
        C = np.full((len(sessions), 390), np.nan)
        if len(df):
            dd, mi = prep(df)
            di = dd.map(pos).to_numpy(dtype=float)
            ok = np.isfinite(di)
            di = di[ok].astype(int)
            O[di, mi[ok]] = df["o"].to_numpy()[ok]
            C[di, mi[ok]] = df["c"].to_numpy()[ok]
        out[s] = (O, C)
    return sessions, out


def clean(O, C, valid):
    """forward-fill closes within session (only inside valid SPY minutes); open NaN -> previous close"""
    Cf = pd.DataFrame(C.T).ffill().to_numpy().T.copy()
    Cf[~valid] = np.nan
    prev = np.full_like(Cf, np.nan)
    prev[:, 1:] = Cf[:, :-1]
    Of = np.where(np.isfinite(O), O, prev)
    Of[:, 0] = np.where(np.isfinite(O[:, 0]), O[:, 0], np.nan)
    Of[~valid] = np.nan
    return Of, Cf


# ------------------------------------------------------------------ costs
def load_spreads():
    s = pd.read_csv(RES / "gap_fade_spreads.csv")
    s = s[s.gap == "4-7%"]
    return {(r.period, r.liq): r.s1555 for r in s.itertuples()}


def liq_bucket(dv):
    return "5-25M" if dv < 25e6 else ("25-100M" if dv < 100e6 else ">100M")


# ------------------------------------------------------------------ stats
def tstats(x, g):
    x = np.asarray(x, float)
    ok = np.isfinite(x)
    x, g = x[ok], np.asarray(g)[ok]
    n = len(x)
    if n < 2:
        return dict(n=n, k=0, mean=np.nan, t=np.nan)
    m = x.mean()
    s = pd.Series(x - m).groupby(g).sum()
    se = math.sqrt((s ** 2).sum()) / n
    return dict(n=n, k=len(s), mean=m, t=m / se if se > 0 else np.nan)


def pnorm(t):
    return 0.5 * math.erfc(t / math.sqrt(2))


def bh(p, q=0.10):
    p = np.asarray(p, float)
    o = np.argsort(p)
    m = len(p)
    thr = q * (np.arange(1, m + 1)) / m
    ok = p[o] <= thr
    keep = np.zeros(m, bool)
    if ok.any():
        keep[o[: np.max(np.where(ok)[0]) + 1]] = True
    return keep


# ------------------------------------------------------------------ analysis
def r15(C, SC, lag=15):
    A = np.full_like(C, np.nan)
    A[:, lag:] = (C[:, lag:] / C[:, :-lag] - 1) - (SC[:, lag:] / SC[:, :-lag] - 1)
    return A


def detect(A, thr, sessions):
    """-> list of (day_index, m, r) first-trigger shocks; baseline = median |A| (m>=15) pooled over previous 20 sessions"""
    n = A.shape[0]
    absA = np.abs(A[:, 15:])
    out = []
    ev_days = np.where((sessions >= P_START) & (sessions <= P_END))[0]
    for d in ev_days:
        if d < 15:
            continue
        prev = absA[max(0, d - 20):d]
        prev = prev[np.isfinite(prev)]
        if len(prev) < 15 * 300:
            continue
        base = np.median(prev)
        cond = np.zeros(390, bool)
        a = A[d]
        with np.errstate(invalid="ignore"):
            cond = (np.abs(a) >= thr) & (np.abs(a) >= MULT * base)
        for m in range(29, 330):  # T = m+1 in [30, 330] -> 10:00..15:00
            if cond[m] and not cond[max(0, m - 60):m].any():
                out.append((d, m, a[m], base))
    return out


def beta_pair(DR, sess_d, a, b, date, win=250, minobs=150):
    """OLS slope of linked a on leader b (daily SPY-abnormal) over the prior `win` sessions before `date`"""
    if a not in DR or b not in DR:
        return np.nan
    i = DR.index.searchsorted(date)
    lo = max(0, i - win)
    x, y = DR[b].to_numpy()[lo:i], DR[a].to_numpy()[lo:i]
    ok = np.isfinite(x) & np.isfinite(y)
    if ok.sum() < minobs:
        return np.nan
    x, y = x[ok], y[ok]
    v = x.var()
    return np.cov(x, y, bias=True)[0, 1] / v if v > 0 else np.nan


def stage_analyze(leaders, L, syms):
    sessions, raw = load_minute(syms)
    SO, SCr = raw["SPY"]
    valid = np.isfinite(SCr)
    arr = {s: clean(*raw[s], valid) for s in syms}
    SOf, SCf = arr["SPY"]
    log(f"sessions loaded: {len(sessions)}, symbols with minute data: {sum(np.isfinite(raw[s][1]).any() for s in syms)}")
    Cd, Vd = load_daily(syms)
    Rd = Cd.pct_change(fill_method=None)
    DR = Rd.sub(Rd["SPY"], axis=0)
    DR[DR.abs() > 1.0] = np.nan
    dv20 = (Cd * Vd).rolling(20, min_periods=15).median().shift(1)
    spreads = load_spreads()
    sess_idx = {d: i for i, d in enumerate(sessions)}
    rows, shocks = [], []
    for ld in leaders:
        if ld not in arr or not np.isfinite(raw[ld][1]).any():
            continue
        LO, LC = arr[ld]
        A = r15(LC, SCf)
        links = L[L.leader == ld]
        for tier, thr in TIERS.items():
            evs = detect(A, thr, sessions)
            shock_days = {e[0] for e in evs} if tier == "T15" else None
            for d, m, r, base in evs:
                dt = sessions[d]
                shocks.append(dict(leader=ld, tier=tier, date=dt, m=m, time=f"{(570 + m + 1) // 60:02d}:{(570 + m + 1) % 60:02d}", r15=r, base=base, mult=abs(r) / base))
        # for placebo: shock days of the leader (T15)
        t15_days = {e[0] for e in detect(A, TIERS["T15"], sessions)}
        # leader forward path
        for tier, thr in TIERS.items():
            for d, m, r, base in detect(A, thr, sessions):
                dt = sessions[d]
                e = m + 2
                ls = np.sign(r)
                pd_ = d - 1
                while pd_ >= 0 and pd_ in t15_days:
                    pd_ -= 1
                has_pl = pd_ >= 0 and (dt - sessions[pd_]).days <= 7

                def fwd(Ox, Cx, dd, h):
                    idx = EOD_IDX if h == "eod" else e + h
                    if idx > EOD_IDX or e >= 390 or idx >= 390:
                        return np.nan
                    p0, p1 = Ox[dd, e], Ox[dd, idx]
                    s0, s1 = SOf[dd, e], SOf[dd, idx]
                    return (p1 / p0 - 1) - (s1 / s0 - 1)
                lead_fwd = {f"L_{h}": ls * fwd(LO, LC, d, h if h == "eod" else h) for h in HORS + ["eod"]} if False else {}
                lead_fwd = {}
                for h, name in zip(HORS + ["eod"], HN):
                    lead_fwd["L_" + name] = ls * fwd(LO, LC, d, h)
                for lk in links.itertuples():
                    if lk.linked not in arr or not np.isfinite(raw[lk.linked][1][d]).any():
                        continue
                    XO, XC = arr[lk.linked]
                    ed = ls * lk.expected_sign
                    contemp = ed * ((XC[d, m] / XC[d, m - 15] - 1) - (SCf[d, m] / SCf[d, m - 15] - 1))
                    if not np.isfinite(contemp):
                        continue
                    beta = beta_pair(DR, None, lk.linked, ld, dt)
                    implied = ed * beta * r * 1.0 if np.isfinite(beta) else np.nan
                    # implied move in expected direction = ed * beta * r (r is the leader's signed shock); sign agreement:
                    # beta*r must have the sign of ed*... compute implied in linked's own direction then sign by ed
                    imp_lk = beta * r if np.isfinite(beta) else np.nan
                    imp_ed = ed * imp_lk if np.isfinite(imp_lk) else np.nan
                    under = bool(np.isfinite(imp_ed) and imp_ed > 0 and contemp < 0.25 * imp_ed)
                    dv = dv20[lk.linked].asof(dt) if lk.linked in dv20 else np.nan
                    liq = liq_bucket(dv if np.isfinite(dv) else 0)
                    per = "DISC" if dt < SPLIT else "CONF"
                    cost = SPREAD_MULT * spreads[(per, liq)] + FEE + (BORROW if ed < 0 else 0)
                    row = dict(leader=ld, linked=lk.linked, relation=lk.relation, strength=lk.strength, exp_sign=lk.expected_sign,
                               tier=tier, date=dt, m=m, ldir=int(ls), lr15=r, ed=int(ed), contemp=contemp, beta=beta, implied=imp_ed,
                               under=under, liq=liq, cost_bps=cost, **lead_fwd)
                    for h, name in zip(HORS + ["eod"], HN):
                        row[name] = ed * fwd(XO, XC, d, h)
                    for (a, b, nm) in [(0, 5, "b1_5"), (5, 15, "b5_15"), (15, 30, "b15_30"), (30, 60, "b30_60")]:
                        i0, i1 = e + a, e + b
                        row[nm] = ed * ((XO[d, i1] / XO[d, i0] - 1) - (SOf[d, i1] / SOf[d, i0] - 1)) if i1 <= EOD_IDX else np.nan
                    # placebo
                    if has_pl:
                        pc = ed * ((XC[pd_, m] / XC[pd_, m - 15] - 1) - (SCf[pd_, m] / SCf[pd_, m - 15] - 1))
                        row["p_contemp"] = pc
                        for h, name in zip(HORS + ["eod"], HN):
                            row["p_" + name] = ed * fwd(XO, XC, pd_, h)
                    rows.append(row)
    ev = pd.DataFrame(rows)
    sh = pd.DataFrame(shocks)
    ev.to_csv(RES / "intraday_shock_events.csv.gz", index=False, compression="gzip")
    sh.to_csv(RES / "intraday_shock_shocks.csv", index=False)
    log(f"shocks: {len(sh)}, event-pairs: {len(ev)}")
    report(ev, sh, leaders, L)


# ------------------------------------------------------------------ report
def md(df, fmt=None):
    if df is None or not len(df):
        return "_(none)_"
    cols = list(df.columns)
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join(["---"] * len(cols)) + "|"]
    for r in df.itertuples(index=False):
        out.append("| " + " | ".join((f"{v:.2f}" if isinstance(v, (float, np.floating)) and np.isfinite(v) else ("" if isinstance(v, float) else str(v))) for v in r) + " |")
    return "\n".join(out)


def cellstat(sub, h):
    g = sub["date"].astype(str)
    gr = tstats(sub[h] * 1e4, g)
    nt = tstats(sub[h] * 1e4 - sub["cost_bps"], g)
    return gr, nt


def report(ev, sh, leaders, L):
    ev = ev.copy()
    ev["per"] = np.where(ev["date"] < SPLIT, "DISC", "CONF")
    ev["post"] = ev["date"] >= CUTOFF
    base = ev[ev.tier == "T15"]
    lines = ["# Intraday shock collateral study", "",
             f"Generated {time.strftime('%Y-%m-%d %H:%M')}. Design pre-specified in scripts/intraday_shock_study.py docstring.", ""]
    nmonths = 23  # 2025-01 .. 2026-11
    lines += ["## Scope", f"- Leaders ({len(leaders)}): {', '.join(leaders)}", f"- Linked pairs: {len(L)}, distinct linked names {L.linked.nunique()}",
              f"- Shocks T15: {int((sh.tier=='T15').sum())}, T25: {int((sh.tier=='T25').sum())}; event-pair rows T15: {len(base)}, T25: {int((ev.tier=='T25').sum())}", ""]
    # shocks per month per leader
    sp = sh.groupby(["leader", "tier"]).size().unstack(fill_value=0).reindex(leaders).fillna(0)
    sp["T15_per_month"] = sp.get("T15", 0) / nmonths
    sp["T25_per_month"] = sp.get("T25", 0) / nmonths
    sp = sp.reset_index()
    sp.to_csv(RES / "intraday_shock_per_leader.csv", index=False)
    lines += ["## How often would it fire", f"Shocks per leader over {nmonths} months (2025-01..2026-11); all leaders combined ~ "
              f"{(sh.tier=='T15').sum()/nmonths:.1f} T15 shocks/month ({(sh.tier=='T25').sum()/nmonths:.1f} T25).", "", md(sp.round(2)), ""]
    # primary & secondary
    def rule_table(mask_fn, label):
        out = []
        for name, sub in [("PRIMARY all linked (T15,h30)", base), ("SECONDARY UNDER-reactors (T15,h30)", base[base.under]),
                          ("T25 all linked (h30)", ev[ev.tier == "T25"]), ("T25 UNDER (h30)", ev[(ev.tier == "T25") & ev.under])]:
            for sel_name, sel in [("DISC", sub[sub.per == "DISC"]), ("CONF", sub[sub.per == "CONF"]),
                                  ("CONF pre-cutoff (<2026-07-01)", sub[(sub.per == "CONF") & ~sub.post]), ("post-cutoff (>=2026-07-01)", sub[sub.post])]:
                gr, nt = cellstat(sel.dropna(subset=["h30"]), "h30")
                out.append(dict(rule=name, sample=sel_name, n=gr["n"], days=gr["k"], gross_bps=gr["mean"], t_gross=gr["t"], net_bps=nt["mean"], t_net=nt["t"]))
        return pd.DataFrame(out)
    ht = rule_table(None, "")
    ht.to_csv(RES / "intraday_shock_headline.csv", index=False)
    lines += ["## Headline (entry t+1 open -> t+30, SPY-abnormal, bps; SE clustered by day)", md(ht), ""]
    # horizon profile
    hp = []
    for name, sub in [("PRIMARY all", base), ("UNDER", base[base.under])]:
        for per in ["DISC", "CONF"]:
            s = sub[sub.per == per]
            for h in HN:
                gr, nt = cellstat(s.dropna(subset=[h]), h)
                hp.append(dict(rule=name, period=per, horizon=h, n=gr["n"], gross_bps=gr["mean"], t_gross=gr["t"], net_bps=nt["mean"], t_net=nt["t"]))
    hp = pd.DataFrame(hp)
    hp.to_csv(RES / "intraday_shock_horizons.csv", index=False)
    lines += ["## Horizon profile", md(hp), ""]
    # by leader direction
    dp = []
    for ldir, nm in [(1, "leader UP"), (-1, "leader DOWN")]:
        for per in ["DISC", "CONF"]:
            s = base[(base.ldir == ldir) & (base.per == per)].dropna(subset=["h30"])
            gr, nt = cellstat(s, "h30")
            dp.append(dict(dir=nm, period=per, n=gr["n"], gross_bps=gr["mean"], t_gross=gr["t"], net_bps=nt["mean"], t_net=nt["t"]))
    lines += ["## By leader direction (primary rule)", md(pd.DataFrame(dp)), ""]
    # priced in
    pi = []
    for name, sub in [("all", base), ("UNDER", base[base.under])]:
        c = sub["contemp"].mean() * 1e4
        for h in ["h30", "h60", "eod"]:
            f = sub[h].mean() * 1e4
            pi.append(dict(sample=name, forward=h, contemp_bps=c, forward_bps=f, priced_in_fraction=c / (c + f) if (c + f) != 0 else np.nan))
        imp = sub["implied"].mean() * 1e4
        pi.append(dict(sample=name, forward="beta-implied", contemp_bps=c, forward_bps=imp, priced_in_fraction=c / imp if imp else np.nan))
    pi = pd.DataFrame(pi)
    pi.to_csv(RES / "intraday_shock_pricedin.csv", index=False)
    lines += ["## Priced-in fraction (mean signed contemporaneous 15-min move / (contemporaneous + forward))",
              "Contemporaneous = the trailing 15 minutes only (shock may have begun earlier). Beta-implied row: contemp / beta-implied move.", md(pi), ""]
    # cross-correlation profile
    bp = []
    for name, sub in [("all", base), ("UNDER", base[base.under])]:
        for per in ["DISC", "CONF"]:
            s = sub[sub.per == per]
            row = dict(sample=name, period=per, n=len(s))
            for b in ["b1_5", "b5_15", "b15_30", "b30_60"]:
                row[b + "_bps"] = s[b].mean() * 1e4
                row[b + "_t"] = tstats(s[b].dropna() * 1e4, s.loc[s[b].notna(), "date"].astype(str))["t"]
            row["leader_h30_bps"] = s["L_h30"].mean() * 1e4
            row["leader_eod_bps"] = s["L_eod"].mean() * 1e4
            bp.append(row)
    bp = pd.DataFrame(bp)
    bp.to_csv(RES / "intraday_shock_profile.csv", index=False)
    lines += ["## Linked forward-return profile by minute bucket after entry (0-5, 5-15, 15-30, 30-60; bps, signed by expected direction)",
              "Leader columns: leader's own forward return signed by shock direction (positive = continuation).", md(bp), ""]
    # placebo
    pl = []
    for name, sub in [("all", base), ("UNDER", base[base.under])]:
        for per in ["DISC", "CONF"]:
            s = sub[(sub.per == per)].dropna(subset=["h30", "p_h30"])
            g = s["date"].astype(str)
            r1, r0 = tstats(s["h30"] * 1e4, g), tstats(s["p_h30"] * 1e4, g)
            df_ = tstats((s["h30"] - s["p_h30"]) * 1e4, g)
            pl.append(dict(sample=name, period=per, n=r1["n"], real_gross=r1["mean"], placebo_gross=r0["mean"], t_placebo=r0["t"], diff=df_["mean"], t_diff=df_["t"],
                           real_contemp=s["contemp"].mean() * 1e4, placebo_contemp=s["p_contemp"].mean() * 1e4))
    pl = pd.DataFrame(pl)
    pl.to_csv(RES / "intraday_shock_placebo.csv", index=False)
    lines += ["## Placebo (same names, same clock minute, previous no-shock session, same expected direction; h30 gross bps)", md(pl), ""]
    # cells
    cells = []
    for tier in ["T15", "T25"]:
        et = ev[ev.tier == tier]
        for resp in ["ALL", "UNDER"]:
            es = et if resp == "ALL" else et[et.under]
            for rel in ["ALL"] + sorted(es.relation.unique()):
                er = es if rel == "ALL" else es[es.relation == rel]
                for dn, dsel in [("both", None), ("up", 1), ("down", -1)]:
                    ed_ = er if dsel is None else er[er.ldir == dsel]
                    for h in HN:
                        row = dict(tier=tier, resp=resp, relation=rel, ldir=dn, horizon=h)
                        for per in ["DISC", "CONF"]:
                            s = ed_[ed_.per == per].dropna(subset=[h])
                            gr, nt = cellstat(s, h)
                            row.update({f"{per}_n": gr["n"], f"{per}_k": gr["k"], f"{per}_gross": gr["mean"], f"{per}_net": nt["mean"], f"{per}_t": nt["t"]})
                        cells.append(row)
    cells = pd.DataFrame(cells)
    ok = (cells.DISC_n >= 50) & (cells.DISC_k >= 15) & cells.DISC_t.notna()
    cells["p"] = np.where(ok, [pnorm(t) if np.isfinite(t) else 1 for t in cells.DISC_t], np.nan)
    cells["bh10"] = False
    cells.loc[ok, "bh10"] = bh(cells.loc[ok, "p"].to_numpy())
    cells["established"] = cells.bh10 & (cells.DISC_t > 2.5) & (cells.CONF_net > 0) & (cells.CONF_t > 1.5)
    cells.to_csv(RES / "intraday_shock_cells.csv", index=False)
    surv = cells[cells.bh10]
    lines += [f"## Cells (EXPLORATORY family): {len(cells)} cells, {int(ok.sum())} eligible in DISC, {len(surv)} BH-10% survivors, {int(cells.established.sum())} ESTABLISHED",
              md(surv[["tier", "resp", "relation", "ldir", "horizon", "DISC_n", "DISC_net", "DISC_t", "CONF_n", "CONF_net", "CONF_t", "established"]].round(2)) if len(surv) else "_No cell survives BH 10% in discovery._",
              "", "Top 10 eligible cells by DISC net t (for orientation only):",
              md(cells[ok].sort_values("DISC_t", ascending=False).head(10)[["tier", "resp", "relation", "ldir", "horizon", "DISC_n", "DISC_net", "DISC_t", "CONF_n", "CONF_net", "CONF_t"]].round(2)), ""]
    # relation breakdown primary
    rb = []
    for rel in sorted(base.relation.unique()):
        for per in ["DISC", "CONF"]:
            s = base[(base.relation == rel) & (base.per == per)].dropna(subset=["h30"])
            gr, nt = cellstat(s, "h30")
            rb.append(dict(relation=rel, period=per, n=gr["n"], gross_bps=gr["mean"], net_bps=nt["mean"], t_net=nt["t"]))
    lines += ["## Primary rule by relation", md(pd.DataFrame(rb)), ""]
    # illustrative
    top = "NVDA" if (sh[(sh.leader == "NVDA") & (sh.tier == "T15")].shape[0] > 0) else sh.groupby("leader").size().idxmax()
    s = sh[(sh.leader == top) & (sh.tier == "T15")].copy()
    s["abs"] = s.r15.abs()
    s = s.sort_values("abs", ascending=False).head(10)
    ill = []
    for r in s.itertuples():
        e = base[(base.leader == top) & (base.date == r.date) & (base.m == r.m)]
        parts = [f"{x.linked} {x.contemp*1e4:+.0f}/{x.h30*1e4:+.0f}" for x in e.sort_values("contemp").itertuples()]
        ill.append(dict(date=f"{r.date:%Y-%m-%d}", T=r.time, lead_r15_pct=r.r15 * 100, mult=r.mult, n_linked=len(e),
                        mean_contemp_bps=e.contemp.mean() * 1e4, mean_h30_bps=e.h30.mean() * 1e4, linked_contemp_slash_h30=" ; ".join(parts)))
    ill = pd.DataFrame(ill)
    ill.to_csv(RES / "intraday_shock_top_leader.csv", index=False)
    lines += [f"## Ten largest {top} shocks: each linked name's contemporaneous / t+30 return (bps, signed by expected direction)",
              md(ill.drop(columns=["linked_contemp_slash_h30"])), ""]
    for r in ill.itertuples():
        lines.append(f"- {r.date} {r.T}: {r.linked_contemp_slash_h30}")
    lines += ["", "## Caveats",
              "- Links are LLM-written with hindsight; the model's knowledge ends mid-2026, so 2025-01..2026-06 is in-sample knowledge and only 2026-07-01+ is clean (reported separately above).",
              "- Fills at 1-minute bar opens, no market impact, no halts handling, shorts assumed borrowable at +5 bps.",
              "- Mid-day spreads are PROXIED by the 15:55 medians from results/gap_fade_spreads.csv (gap bucket 4-7%) by liquidity bucket; intraday shock spreads are likely wider.",
              "- Two years only, one regime (AI trade); events cluster (several leaders and linked names move together on the same day; SE clustered by day, not by leader).",
              "- Contemporaneous window is the trailing 15 min only; the 'priced-in' fraction ignores earlier moves.",
              "- Beta from daily abnormal returns (edgar_pilot daily panel + Alpaca daily for names missing there); names with < 150 obs are excluded from the UNDER rule.", ""]
    (RES / "intraday_shock.md").write_text("\n".join(lines))
    log("report written")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["select", "download", "analyze", "all"])
    a = ap.parse_args()
    DATA.mkdir(parents=True, exist_ok=True)
    leaders, L, syms = select()
    log(f"leaders {len(leaders)}: {leaders}; linked pairs {len(L)}; symbols {len(syms)}")
    if a.stage in ("select",):
        return
    if a.stage in ("download", "all"):
        if stage_download(syms):
            log("some downloads failed; re-run to resume")
            if a.stage == "all":
                return
    if a.stage in ("analyze", "all"):
        stage_analyze(leaders, L, syms)


if __name__ == "__main__":
    main()
