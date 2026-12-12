#!/usr/bin/env python
"""After-hours ETF study: does a big LEADER stock's extended-hours move (trigger table of afterhours_collateral_study) carry over to
sector/industry ETFs between T+2 min and the next 09:30 open, and can it be traded at the ETFs' (tight) quoted spreads?

    .venv/bin/python scripts/afterhours_etf_study.py --stage all   # prep -> bars -> quotes -> trades -> report
Only Alpaca market-data GET requests (daily bars, 1-min bars, quotes) via nes.get_json (credentials via nes.load_creds, never
printed).  No sec.gov.  Throttled to 60 requests/min in total (shared account), 429 back-off from nes.get_json, every response cached in
data/afterhours_etf/, resumable.  Outputs: data/afterhours_etf/*, results/afterhours_etf.md, results/afterhours_etf_*.csv.

PRE-SPECIFIED DESIGN (fixed before any ETF return was computed)
 Leader triggers: EXACTLY the table data/afterhours/events_trig.csv.gz (+ events.csv.gz for session index / dollar volume / placebo day)
   written by afterhours_collateral_study.py (leader, event date, T, direction d, leader move at T, AH vs PM).  Not recomputed.
 ETF universe: fixed list ETFS (+ leveraged SOXL, TQQQ, reported separately, never pooled).  ETFs without Alpaca data are dropped & stated.
 Mapping (point-in-time): daily SPY-abnormal close-to-close returns; corr(leader, ETF) over the 250 sessions ending 2 sessions before the
   event session (min 200 obs); top-2 NON-broad ETFs (not SPY/QQQ/IWM/DIA/leveraged) with corr >= 0.40; beta of ETF on leader recorded.
   Mega-cap leaders (20d median dollar volume >= $3B): QQQ-vs-SPY analysis as its own labelled analysis.
 Data: 1-min SIP bars (extended hours, adjustment=split) from 15:55 of the prior session to 09:35 of the event day; QUOTES for every ETF
   entry.  Reference close = last bar before the regular close (15:59).
 Trade: enter the ETF in the leader's direction at the FIRST two-sided quote (ask > bid > 0) at or after T+2min (and <= T+30min, before
   09:30): buy at ASK / sell at BID; skip if quoted spread > 30 bps; exit at the open of the 09:30 bar (first bar in [09:30,09:33); also
   compared with the daily open).  Costs: 3 bps exit slippage + 1 bp fee per side (2 fees) + 2 bps borrow if short.  HEDGED = ETF minus
   SPY (SPY bar open at the entry minute and at the 09:30 bar; SPY leg charged 2 bps round trip; for leveraged ETFs the hedge is
   L x SPY and charged 2 x L bps); UNHEDGED = raw ETF return.  Gross-from-mid is reported to separate signal from spread.
 One ETF position per (night, ETF): earliest trigger kept; other same-night leaders on the same ETF are counted as confirming
   (same direction) or conflicting signals.  "Night" = the event session whose 09:30 open is the exit.
 Split DISC < 2024-01-01 <= CONF; SE clustered by night.
 PRIMARY RULE: after-hours triggers only, top-1 mapped ETF, both directions, hedged, entry at quote, exit at the open.
   BAR: net t > 3.0 in DISC AND net > 0 with t > 2.0 in CONF AND net positive in >= 4 of the 6 years 2021-2026.
 SECONDARY (same bar): top-2 ETFs; pre-market triggers; unhedged; long-only; leveraged SOXL (when mapped ETF is SMH/SOXX) and TQQQ
   (mega-cap QQQ events).  Everything else is labelled EXPLORATORY.
 Placebo: same ETFs and clock times on the leader's previous quiet day (bar-based entry at the first bar >= T'+2min, no quotes).
 Portfolio (CONF, primary rule): <= 5 ETF positions per night, 1/5 of capital each (ranked by leader |move| at T), no leverage.
"""
import argparse
import json
import math
import os
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collateral_study as cs  # noqa: E402

ees, gns, nes = cs.ees, cs.gns, cs.nes
ROOT, RES, log = cs.ROOT, cs.RES, cs.log
AFD = ROOT / "data" / "afterhours"  # trigger table of the existing study (read only)
AD = ROOT / "data" / "afterhours_etf"
MIN = nes.MIN
NY = "America/New_York"
SPLIT = cs.SPLIT
RATE = 60
THREADS = 3
FEES, BORROW, SLIP, HEDGE_C = 2.0, 2.0, 3.0, 2.0
MAXSP = 30.0
CORR_MIN, WIN, MINOBS = 0.40, 250, 200
MEGA_DV = 3e9
ETFS = ["SPY", "QQQ", "IWM", "DIA", "SMH", "SOXX", "XLK", "IGV", "SKYY", "CIBR", "FDN", "XLC", "XLY", "XRT", "XHB", "ITB", "XLF", "KRE",
        "KBE", "XLV", "XBI", "IBB", "IHI", "XPH", "XLE", "XOP", "OIH", "XLI", "IYT", "JETS", "ITA", "XLB", "XME", "GDX", "XLU", "XLRE",
        "IYR", "XLP", "TAN", "ICLN", "ARKK", "KWEB"]
LEV = ["SOXL", "TQQQ"]
BROAD = {"SPY", "QQQ", "IWM", "DIA"}
CHK = ["T-15m", "T", "T+2m", "T+15m", "T+60m", "20:00", "08:00", "09:30"]
LEVL = {"SOXL": 3.0, "TQQQ": 3.0}


def ad(n):
    d = AD / n
    d.mkdir(parents=True, exist_ok=True)
    return d


class Arr:
    def __init__(self, t, o, c, v):
        self.t, self.o, self.c, self.v = t, o, c, v


def load_bars(path):
    df = pd.read_csv(path)
    out = {}
    if not len(df):
        return out
    for s, g in df.groupby("sym"):
        g = g.sort_values("t").drop_duplicates("t")
        out[s] = Arr(g["t"].to_numpy(np.int64), g["o"].to_numpy(float), g["c"].to_numpy(float), g["v"].to_numpy(float))
    return out


# ------------------------------------------------------------------ downloads
def fetch_multi(ch, s, e, tf="1Min"):
    q = {"symbols": ",".join(ch), "timeframe": tf, "start": nes.rfc(s), "end": nes.rfc(e), "limit": 10000, "adjustment": "split", "feed": "sip"}
    rows, token = [], None
    try:
        while True:
            qq = dict(q, **({"page_token": token} if token else {}))
            d = nes.get_json("https://data.alpaca.markets/v2/stocks/bars?" + urllib.parse.urlencode(qq))
            for sy, bs in (d.get("bars") or {}).items():
                for y in bs:
                    rows.append((sy, y["t"], y["o"], y["c"], y["v"]))
            token = d.get("next_page_token")
            if not token:
                break
    except nes.ApiError as err:
        if err.code not in (400, 422):
            raise
        if len(ch) == 1:
            return []
        rows = []
        for sy in ch:
            rows += fetch_multi([sy], s, e, tf)
    return rows


def run_jobs(jobs, label):
    """jobs: (path, symbols, start_ts, end_ts, timeframe); skips cached paths; atomic writes."""
    jobs = [x for x in jobs if not x[0].exists()]
    log(f"{label}: {len(jobs)} requests-groups to download")
    nes.LIM = nes.Limiter(RATE)

    def go(x):
        p, ch, s, e, tf = x
        try:
            rows = fetch_multi(ch, s, e, tf)
        except nes.ApiError as err:
            log("fail", p.name, err)
            return
        df = pd.DataFrame(rows, columns=["sym", "t", "o", "c", "v"])
        if len(df):
            df["t"] = nes.to_ns(pd.to_datetime(df["t"], utc=True))
        tmp = p.with_suffix(".tmp")
        df.to_csv(tmp, index=False, compression="gzip")
        os.replace(tmp, p)

    with ThreadPoolExecutor(THREADS) as ex:
        for i, _ in enumerate(ex.map(go, jobs)):
            if (i + 1) % 100 == 0:
                log(f"{label} {i + 1}/{len(jobs)}")


def fetch_quote(sym, t2):
    """first <= 50 quotes in [t2, t2+30min]; cached json [[t_ns, bp, ap, bs, as], ...]."""
    p = ad("quotes") / f"{sym}_{t2}.json"
    if p.exists():
        return json.loads(p.read_text())
    ts = lambda ns: nes.rfc(pd.Timestamp(ns, tz="UTC"))  # noqa: E731
    url = "https://data.alpaca.markets/v2/stocks/%s/quotes?" % sym + urllib.parse.urlencode(
        {"start": ts(t2), "end": ts(t2 + 28 * MIN), "limit": 50, "feed": "sip"})
    try:
        d = nes.get_json(url)
    except nes.ApiError as err:
        if err.code in (400, 422):
            out = dict(q=[], err=err.code)
            p.write_text(json.dumps(out))
            return out
        raise
    qs = d.get("quotes") or []
    tt = nes.to_ns(pd.to_datetime([q["t"] for q in qs], utc=True, format="ISO8601")) if qs else []
    out = dict(q=[[int(t), q.get("bp", 0), q.get("ap", 0), q.get("bs", 0), q.get("as", 0)] for t, q in zip(tt, qs)])
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(out))
    os.replace(tmp, p)
    return out


# ------------------------------------------------------------------ prep: daily bars, mapping, entries
def stage_daily():
    jobs = [(ad("daily") / f"{s}.csv.gz", [s], pd.Timestamp("2020-01-01", tz="UTC"), pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=2), "1Day") for s in ETFS]
    run_jobs(jobs, "daily bars")


def load_daily_etf(cal):
    syms, C, O = [], [], []
    for s in ETFS:
        p = ad("daily") / f"{s}.csv.gz"
        if not p.exists():
            continue
        df = pd.read_csv(p)
        if len(df) < 300:
            continue
        d = pd.to_datetime(df["t"], unit="ns", utc=True).dt.tz_convert(NY).dt.date.map(cal.dmap)
        df = df.assign(j=d).dropna(subset=["j"]).drop_duplicates("j")
        c, o = np.full(cal.S, np.nan), np.full(cal.S, np.nan)
        c[df["j"].astype(int)] = df["c"].to_numpy()
        o[df["j"].astype(int)] = df["o"].to_numpy()
        syms.append(s)
        C.append(c)
        O.append(o)
    return syms, np.array(C), np.array(O)


def stage_prep():
    stage_daily()
    P = cs.load_panel_arrays()
    cal, si, Rl, dv20, Cp, sp, sprev = P["cal"], P["si"], P["R"], P["dv20"], P["C"], P["sp"], P["sprev"]
    esyms, Ce, Oe = load_daily_etf(cal)
    dropped = [s for s in ETFS if s not in esyms]
    log(f"ETFs with daily data: {len(esyms)}; dropped: {dropped}")
    prevC = np.full_like(Ce, np.nan)
    prevC[:, 1:] = Ce[:, :-1]
    with np.errstate(invalid="ignore", divide="ignore"):
        Re = (Ce / prevC - 1) - (Cp[sp] / sprev - 1)[None, :]
    Re[~np.isfinite(Re)] = np.nan
    Re[np.abs(Re) > 1.0] = np.nan
    EV = pd.read_csv(AFD / "events_trig.csv.gz", parse_dates=["date"])
    E0 = pd.read_csv(AFD / "events.csv.gz", parse_dates=["date"])[["eid", "i", "j", "dv20", "jp", "year"]]
    EV = EV.merge(E0, on="eid", how="left")
    fun = {"triggered events (table of afterhours_collateral_study)": len(EV), "  AH": int((EV["sess"] == "AH").sum()),
           "  PM": int((EV["sess"] == "PM").sum()), "ETFs with data": len(esyms), "ETFs dropped (no data)": ",".join(dropped) or "none"}
    cand, mapinfo = [], []
    nonb = [k for k, s in enumerate(esyms) if s not in BROAD]
    qi = esyms.index("QQQ") if "QQQ" in esyms else None
    for e in EV.itertuples():
        j, i = int(e.j), int(e.i)
        mega = bool(np.isfinite(e.dv20) and e.dv20 >= MEGA_DV)
        x = Rl[i, j - WIN - 1:j - 1]
        res = {}
        for k, s in enumerate(esyms):
            y = Re[k, j - WIN - 1:j - 1]
            m = np.isfinite(x) & np.isfinite(y)
            if m.sum() < MINOBS:
                continue
            xx, yy = x[m], y[m]
            vx = xx.var()
            if vx <= 0 or yy.var() <= 0:
                continue
            cv = ((xx - xx.mean()) * (yy - yy.mean())).mean()
            res[k] = (cv / math.sqrt(vx * yy.var()), cv / vx)
        base = dict(eid=e.eid, leader=e.leader, date=e.date, j=j, period=e.period, year=e.year, sess=e.sess, T=int(e.T), d=e.d,
                    lmove=abs(e.lmove), mega=mega, dv20=e.dv20)
        top = sorted([(res[k][0], k) for k in nonb if k in res and res[k][0] >= CORR_MIN], reverse=True)[:2]
        for r, (c, k) in enumerate(top, 1):
            cand.append(dict(base, kind="map", etf=esyms[k], rank=r, corr=c, beta=res[k][1]))
        if mega and qi is not None:
            c, b = res.get(qi, (np.nan, np.nan))
            cand.append(dict(base, kind="QQQ", etf="QQQ", rank=0, corr=c, beta=b))
    CA = pd.DataFrame(cand)
    fun["events with >=1 mapped ETF (corr>=0.40)"] = int(CA[CA["kind"] == "map"]["eid"].nunique())
    fun["events with 2 mapped ETFs"] = int((CA[CA["kind"] == "map"].groupby("eid").size() == 2).sum())
    fun["mega-cap (>= $3B/day) triggered events"] = int(CA[CA["kind"] == "QQQ"]["eid"].nunique())
    ent = []

    def mkset(name, D, key="etf", newetf=None):
        D = D.sort_values(["T", "eid"]).copy()
        if newetf:
            D["etf_map"] = D["etf"]
            D["etf"] = newetf
        D["pk"] = list(zip(D["j"], D["etf"]))
        grp = D.groupby("pk")
        D["n_same"] = grp["d"].transform(lambda s: 0)  # filled below
        out = []
        for _, g in grp:
            f = g.iloc[0].copy()
            f["n_same"] = int((g["d"].iloc[1:] == g["d"].iloc[0]).sum())
            f["n_opp"] = int((g["d"].iloc[1:] != g["d"].iloc[0]).sum())
            f["n_all"] = len(g)
            out.append(f)
        O = pd.DataFrame(out).drop(columns=["pk"])
        O["set"] = name
        ent.append(O)
        fun[f"entries set {name} (night x ETF, earliest trigger)"] = len(O)

    M = CA[CA["kind"] == "map"]
    Q = CA[CA["kind"] == "QQQ"]
    mkset("AH1", M[(M["sess"] == "AH") & (M["rank"] == 1)])
    mkset("AH2", M[(M["sess"] == "AH") & (M["rank"] <= 2)])
    mkset("PM1", M[(M["sess"] == "PM") & (M["rank"] == 1)])
    for s in ("AH", "PM"):
        mkset(f"QQQ_{s}", Q[Q["sess"] == s])
        mkset(f"TQQQ_{s}", Q[Q["sess"] == s], newetf="TQQQ")
        mkset(f"SOXL_{s}", M[(M["sess"] == s) & (M["rank"] == 1) & M["etf"].isin(["SMH", "SOXX"])], newetf="SOXL")
    EN = pd.concat(ent, ignore_index=True)
    EN["T2"] = EN["T"] + 2 * MIN
    CA.to_csv(ad("") / "cand.csv.gz", index=False)
    EN.to_csv(ad("") / "entries_sets.csv.gz", index=False)
    pd.DataFrame({"j": np.arange(cal.S), "date": pd.to_datetime(pd.Series(cal.sdates)), "so": cal.so, "sc": cal.sc}).to_csv(
        ad("") / "sessions.csv.gz", index=False)
    pd.DataFrame({"sym": esyms}).to_csv(ad("") / "etf_list.csv", index=False)
    fun["unique (ETF, entry time) quote requests needed"] = int(EN.drop_duplicates(["etf", "T2"]).shape[0])
    (ad("") / "funnel_prep.json").write_text(json.dumps(fun, indent=1, default=str))
    for k, v in fun.items():
        log(f"{k}: {v}")


def load_prep():
    EN = pd.read_csv(ad("") / "entries_sets.csv.gz", parse_dates=["date"])
    CA = pd.read_csv(ad("") / "cand.csv.gz", parse_dates=["date"])
    S = pd.read_csv(ad("") / "sessions.csv.gz")
    E0 = pd.read_csv(AFD / "events.csv.gz")[["eid", "jp"]]
    EV = pd.read_csv(AFD / "events_trig.csv.gz", parse_dates=["date"])
    return EN, CA, S["so"].to_numpy(np.int64), S["sc"].to_numpy(np.int64), S["date"].to_numpy(), E0, EV


def bar_symbols(EN, CA):
    """eid -> sorted ETF symbols to download (entries + rank-1 mapped for the time profile + QQQ for mega)."""
    d = {}
    for r in EN.itertuples():
        d.setdefault(r.eid, set()).add(r.etf)
    for r in CA[(CA["kind"] == "map") & (CA["rank"] == 1)].itertuples():
        d.setdefault(r.eid, set()).add(r.etf)
    return {k: sorted(v) for k, v in d.items()}


def win(so, sc, j):
    return pd.Timestamp(int(sc[j - 1]) - 5 * MIN, tz="UTC"), pd.Timestamp(int(so[j]) + 5 * MIN, tz="UTC")


def stage_bars():
    EN, CA, so, sc, dates, E0, EV = load_prep()
    bs = bar_symbols(EN, CA)
    bd = ad("bars")
    jobs = []
    jmap = EN.drop_duplicates("eid").set_index("eid")["j"].to_dict()
    jmap.update(CA.drop_duplicates("eid").set_index("eid")["j"].to_dict())
    for eid, syms in sorted(bs.items()):
        s, t = win(so, sc, int(jmap[eid]))
        jobs.append((bd / f"R_{eid}.csv.gz", ["SPY"] + syms, s, t, "1Min"))
    run_jobs(jobs, "real windows")
    log("bars stage finished")


def stage_placebo_bars():
    EN, CA, so, sc, dates, E0, EV = load_prep()
    jp = E0.set_index("eid")["jp"].to_dict()
    tny = EV.set_index("eid")["tny"].to_dict()
    sess = EV.set_index("eid")["sess"].to_dict()
    P = EN[~EN["set"].str.startswith(("TQQQ", "SOXL"))]
    d = {}
    for r in P.itertuples():
        d.setdefault(r.eid, set()).add(r.etf)
    jobs = []
    for eid, syms in sorted(d.items()):
        j = jp.get(eid, -1)
        if j < 2:
            continue
        s, t = win(so, sc, int(j))
        jobs.append((ad("bars") / f"P_{eid}.csv.gz", ["SPY"] + sorted(syms), s, t, "1Min"))
    run_jobs(jobs, "placebo windows")


def stage_quotes():
    EN, CA, so, sc, dates, E0, EV = load_prep()
    order = {"AH1": 0, "QQQ_AH": 1, "PM1": 2, "SOXL_AH": 3, "TQQQ_AH": 3, "AH2": 4, "QQQ_PM": 5, "SOXL_PM": 7, "TQQQ_PM": 7}
    EN = EN.assign(o=EN["set"].map(order)).sort_values(["o", "T"])
    U = EN.drop_duplicates(["etf", "T2"])
    jobs = [(r.etf, int(r.T2)) for r in U.itertuples() if not (ad("quotes") / f"{r.etf}_{int(r.T2)}.json").exists()]
    log(f"quote requests to download: {len(jobs)} of {len(U)}")
    nes.LIM = nes.Limiter(RATE)

    def go(x):
        try:
            fetch_quote(*x)
        except Exception as err:  # transient: stays uncached, resumed on rerun
            log("quote fail", x, err)

    with ThreadPoolExecutor(THREADS) as ex:
        for i, _ in enumerate(ex.map(go, jobs)):
            if (i + 1) % 100 == 0:
                log(f"quotes {i + 1}/{len(jobs)}")
    log("quotes stage finished")


# ------------------------------------------------------------------ measurement helpers
def ref_close(a, close_ns):
    if a is None or not len(a.t):
        return np.nan
    k = int(np.searchsorted(a.t, close_ns, "left")) - 1
    return a.c[k] if k >= 0 and a.t[k] >= close_ns - 15 * MIN else np.nan


def px_at(a, t, ref, tmin):
    k = int(np.searchsorted(a.t, t, "left")) - 1
    return a.c[k] if k >= 0 and a.t[k] >= tmin else ref


def spy_open_at(S, t):
    k = int(np.searchsorted(S.t, t, "left"))
    if k < len(S.t) and S.t[k] == t:
        return S.o[k]
    return S.c[k - 1] if k >= 1 else np.nan


def exit_bar(a, o0):
    k = int(np.searchsorted(a.t, o0, "left"))
    return k if k < len(a.t) and a.t[k] - o0 < 3 * MIN else -1


def bar_measure(B, sym, T, d, c0, o0, e_date, prev_date, L=1.0, profile=False):
    """bars-only measurements: reference, exit, profile, bar-based entry (first bar >= T+2min)."""
    out = {}
    a, S = B.get(sym), B.get("SPY")
    if a is None or S is None or not len(a.t):
        return out
    refP, refS = ref_close(a, c0), ref_close(S, c0)
    xb = exit_bar(a, o0)
    if xb < 0 or not (np.isfinite(refP) and np.isfinite(refS)):
        return out
    ex, tx = a.o[xb], a.t[xb]
    sx = spy_open_at(S, tx)
    out.update(refP=refP, refS=refS, exit_px=ex, exit_t=int(tx), spy_exit=sx)
    out["tot_h"] = d * ((ex / refP - 1) - L * (sx / refS - 1)) * 1e4
    out["tot_u"] = d * (ex / refP - 1) * 1e4
    if profile:
        t2000 = pd.Timestamp(f"{prev_date.date()} 20:00", tz=NY).value
        t0800 = pd.Timestamp(f"{e_date.date()} 08:00", tz=NY).value
        tmin = c0 + MIN
        pts = {"T-15m": T - 15 * MIN, "T": T, "T+2m": T + 2 * MIN, "T+15m": T + 15 * MIN, "T+60m": T + 60 * MIN, "20:00": t2000, "08:00": t0800}
        for nm, t in pts.items():
            if t > o0 or (nm in ("20:00", "08:00") and t < T):
                out["p_" + nm] = np.nan
                continue
            out["p_" + nm] = d * ((px_at(a, t, refP, tmin) / refP - 1) - L * (px_at(S, t, refS, tmin) / refS - 1)) * 1e4
        out["p_09:30"] = out["tot_h"]
    ke = int(np.searchsorted(a.t, T + 2 * MIN, "left"))
    if ke < len(a.t) and a.t[ke] <= T + 30 * MIN and a.t[ke] < o0:
        se = spy_open_at(S, a.t[ke])
        out["bar_entry_px"] = a.o[ke]
        out["g_bar_h"] = d * ((ex / a.o[ke] - 1) - L * (sx / se - 1)) * 1e4
        out["g_bar_u"] = d * (ex / a.o[ke] - 1) * 1e4
    return out


def first_valid_quote(q, t2, o0):
    """first two-sided quote at or after t2 (<= t2+30m, before open)."""
    for t, bp, ap, bs, asz in q:
        if t < t2:
            continue
        if t > t2 + 30 * MIN or t >= o0:
            return None
        if bp and ap and bp > 0 and ap > bp:
            return t, bp, ap, bs, asz
    return None


# ------------------------------------------------------------------ trades
def stage_trades():
    EN, CA, so, sc, dates, E0, EV = load_prep()
    daily = {}
    cal = ees.Cal()
    esyms, Ce, Oe = load_daily_etf(cal)
    eo = {s: Oe[k] for k, s in enumerate(esyms)}
    tny = EV.set_index("eid")["tny"].to_dict()
    jp = E0.set_index("eid")["jp"].to_dict()
    rows, prows, prof = [], [], []
    bd = ad("bars")
    cache = {}

    def bars(path):
        if path not in cache:
            cache.clear()
            cache[path] = load_bars(path) if path.exists() else None
        return cache[path]

    # profile: rank-1 mapped ETFs of every triggered event
    R1 = CA[(CA["kind"] == "map") & (CA["rank"] == 1)]
    for r in R1.sort_values("eid").itertuples():
        B = bars(bd / f"R_{r.eid}.csv.gz")
        if B is None:
            continue
        m = bar_measure(B, r.etf, int(r.T), r.d, int(sc[r.j - 1]), int(so[r.j]), pd.Timestamp(r.date), pd.Timestamp(dates[r.j - 1]), profile=True)
        if m:
            prof.append(dict(eid=r.eid, sess=r.sess, period=r.period, etf=r.etf, **{k: v for k, v in m.items() if k.startswith("p_") or k == "tot_h"}))
    PR = pd.DataFrame(prof)
    PR.to_csv(ad("") / "profile_rows.csv.gz", index=False)
    # entries
    for r in EN.sort_values(["eid", "etf"]).itertuples():
        L = LEVL.get(r.etf, 1.0)
        row = dict(set=r.set, eid=r.eid, leader=r.leader, etf=r.etf, etf_map=getattr(r, "etf_map", r.etf) if isinstance(getattr(r, "etf_map", None), str) else r.etf,
                   rank=r.rank, date=r.date, cluster=str(pd.Timestamp(r.date).date()), period=r.period, year=r.year, sess=r.sess, d=r.d,
                   lmove=r.lmove, mega=r.mega, beta=r.beta, corr=r.corr, n_same=r.n_same, n_opp=r.n_opp, n_all=r.n_all, T=int(r.T), status="")
        B = bars(bd / f"R_{r.eid}.csv.gz")
        c0, o0 = int(sc[r.j - 1]), int(so[r.j])
        if B is None:
            row["status"] = "no bars file"
            rows.append(row)
            continue
        m = bar_measure(B, r.etf, int(r.T), r.d, c0, o0, pd.Timestamp(r.date), pd.Timestamp(dates[r.j - 1]), L=L)
        if not m:
            row["status"] = "no bars/exit bar"
            rows.append(row)
            continue
        row.update({k: m[k] for k in ("tot_h", "tot_u", "exit_px", "g_bar_h", "g_bar_u") if k in m})
        dop = eo.get(r.etf, None)
        if dop is not None and np.isfinite(dop[r.j]):
            row["exit_vs_daily_open_bps"] = (m["exit_px"] / dop[r.j] - 1) * 1e4
        qp = ad("quotes") / f"{r.etf}_{int(r.T2)}.json"
        if not qp.exists():
            row["status"] = "quote not downloaded"
            rows.append(row)
            continue
        qd = json.loads(qp.read_text())["q"]
        fq = first_valid_quote(qd, int(r.T2), o0)
        if fq is None:
            row["status"] = "no two-sided quote 2-30m"
            rows.append(row)
            continue
        tq, bp, ap, bs, asz = fq
        mid_raw = (ap + bp) / 2
        # quotes are NOT split-adjusted while the bars are: rescale quote prices to the bars' (split-adjusted) scale
        a_ = B[r.etf]
        kk = int(np.searchsorted(a_.t, tq, "left")) - 1
        refq = a_.c[kk] if kk >= 0 and a_.t[kk] >= tq - 60 * MIN else m["refP"]
        f = mid_raw / refq
        if f > 1.4:
            f = round(f * 2) / 2
        elif f < 0.71:
            f = 1.0 / (round(2.0 / f) / 2)
        else:
            f = 1.0
        row["split_factor"] = f
        bp, ap = bp / f, ap / f
        mid = (ap + bp) / 2
        sp = (ap - bp) / mid * 1e4
        S = B["SPY"]
        side_sz = asz if r.d > 0 else bs
        row.update(tq=tq, tmin=(tq - r.T) / MIN, bid=bp, ask=ap, mid=mid, spread=sp, bsz=bs, asz=asz, side_lots=side_sz,
                   size_usd=side_sz * 100 * mid_raw, size_usd_raw=side_sz * mid_raw)
        if sp > MAXSP:
            row["status"] = "spread > 30 bps"
            rows.append(row)
            continue
        epx = ap if r.d > 0 else bp
        sq = spy_open_at(S, (tq // MIN) * MIN)
        ex, sx = m["exit_px"], m["spy_exit"]
        hs = (sx / sq - 1) * L
        cst = SLIP + FEES + (BORROW if r.d < 0 else 0.0)
        row.update(status="ok", entry_px=epx, g_mid_u=r.d * (ex / mid - 1) * 1e4, g_mid_h=r.d * ((ex / mid - 1) - hs) * 1e4,
                   g_q_u=r.d * (ex / epx - 1) * 1e4, g_q_h=r.d * ((ex / epx - 1) - hs) * 1e4, cost_u=cst, cost_h=cst + HEDGE_C * L)
        row["net_u"] = row["g_q_u"] - row["cost_u"]
        row["net_h"] = row["g_q_h"] - row["cost_h"]
        rows.append(row)
    TR = pd.DataFrame(rows)
    TR.to_csv(ad("") / "trades_real.csv.gz", index=False)
    # placebo
    sess_ev = EV.set_index("eid")["sess"].to_dict()
    key = EN.drop_duplicates(["eid", "etf"])
    key = key[~key["set"].str.startswith(("TQQQ", "SOXL"))]
    npl = 0
    for r in key.sort_values("eid").itertuples():
        j = jp.get(r.eid, -1)
        p = bd / f"P_{r.eid}.csv.gz"
        if j < 2 or not p.exists():
            continue
        t = pd.Timestamp(tny[r.eid])
        pdate = pd.Timestamp(dates[j]) if r.sess == "PM" else pd.Timestamp(dates[j - 1])
        Tp = pd.Timestamp(f"{pdate.date()} {t.strftime('%H:%M:%S')}", tz=NY).value
        if Tp < sc[j - 1] + MIN or Tp >= so[j]:
            npl += 1
            continue
        B = bars(p)
        m = bar_measure(B, r.etf, Tp, r.d, int(sc[j - 1]), int(so[j]), pd.Timestamp(dates[j]), pd.Timestamp(dates[j - 1]))
        if m and "g_bar_h" in m:
            prows.append(dict(eid=r.eid, etf=r.etf, sess=r.sess, period=r.period, cluster=str(pd.Timestamp(r.date).date()), d=r.d,
                              g_bar_h=m["g_bar_h"], g_bar_u=m["g_bar_u"]))
    PL = pd.DataFrame(prows)
    PL.to_csv(ad("") / "trades_placebo.csv.gz", index=False)
    log(f"entries {len(TR)}, ok {int((TR['status'] == 'ok').sum())}, placebo rows {len(PL)} (clock outside window: {npl})")


# ------------------------------------------------------------------ analysis
def stat(x, g, minc=15):
    x, g = np.asarray(x, float), np.asarray(g)
    m = np.isfinite(x)
    x, g = x[m], g[m]
    if len(x) < 2:
        return dict(n=len(x), days=0, mean=np.nan, t=np.nan, med=np.nan)
    n, mu, se = gns.cl_mean(x, g)
    nc = len(np.unique(g))
    return dict(n=n, days=nc, mean=mu, t=gns.tval(mu, se) if nc >= minc else np.nan, med=float(np.median(x)))


def md_table(df):
    cols = list(df.columns)
    L = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in df.itertuples(index=False):
        L.append("| " + " | ".join(("nan" if (isinstance(v, float) and np.isnan(v)) else str(v)) for v in r) + " |")
    return "\n".join(L)


def evaluate(D, gm, gq, nt, label):
    """D: ok rows. gm gross-from-mid col, gq gross-at-quote col, nt net col."""
    out = dict(rule=label)
    for per in ("DISC", "CONF"):
        g = D[D["period"] == per]
        sm, sq, sn = stat(g[gm], g["cluster"]), stat(g[gq], g["cluster"]), stat(g[nt], g["cluster"])
        out.update({f"n_{per}": sn["n"], f"nights_{per}": sn["days"], f"gross_mid_{per}": sm["mean"], f"gross_q_{per}": sq["mean"],
                    f"net_{per}": sn["mean"], f"t_{per}": sn["t"]})
    yr = {y: D[D["year"] == y][nt].mean() for y in range(2021, 2027)}
    out["years_pos"] = int(sum(1 for v in yr.values() if np.isfinite(v) and v > 0))
    out["pass"] = bool(out["t_DISC"] > 3.0 and out["net_CONF"] > 0 and out["t_CONF"] > 2.0 and out["years_pos"] >= 4) if np.isfinite(out["t_DISC"]) and np.isfinite(out["t_CONF"]) else False
    return out


def hhmm(x):
    return f"{int(x):02d}:{int(round((x % 1) * 60)) % 60:02d}"


def stage_report():
    TR = pd.read_csv(ad("") / "trades_real.csv.gz", parse_dates=["date"])
    try:
        PL = pd.read_csv(ad("") / "trades_placebo.csv.gz")
    except (FileNotFoundError, pd.errors.EmptyDataError):
        PL = pd.DataFrame()
    PR = pd.read_csv(ad("") / "profile_rows.csv.gz")
    fun = json.loads((ad("") / "funnel_prep.json").read_text())
    EN, CA, so, sc, dates, E0, EV = load_prep()
    OK = TR[TR["status"] == "ok"].copy()
    L = []
    W = L.append
    # ---- funnel by set
    fs = []
    for s, g in TR.groupby("set"):
        fs.append(dict(set=s, entries=len(g), no_bars=int(g["status"].str.startswith("no bars").sum()), no_quote=int(g["status"].str.contains("quote").sum()),
                       spread_skip=int((g["status"] == "spread > 30 bps").sum()), traded=int((g["status"] == "ok").sum())))
    FS = pd.DataFrame(fs)
    FS.to_csv(RES / "afterhours_etf_funnel.csv", index=False)
    # ---- profile
    pr = []
    for sess in ("AH", "PM"):
        D = PR[PR["sess"] == sess]
        for cp in CHK:
            col = "p_" + cp
            b = D[D[col].notna() & D["tot_h"].notna()]
            if not len(b):
                continue
            mc, mt = b[col].mean(), b["tot_h"].mean()
            pr.append(dict(trigger=sess, checkpoint=cp, n=len(b), mean_bps=round(mc, 1), total_bps=round(mt, 1), fraction=round(mc / mt, 3) if mt else np.nan))
    PF = pd.DataFrame(pr)
    PF.to_csv(RES / "afterhours_etf_profile.csv", index=False)
    # ---- headline
    def sub(s, **kw):
        D = OK[OK["set"] == s]
        for k, v in kw.items():
            D = D[D[k] == v] if not callable(v) else D[v(D[k])]
        return D

    rules = []
    p1 = sub("AH1")
    rules.append(evaluate(p1, "g_mid_h", "g_q_h", "net_h", "PRIMARY AH top-1 hedged"))
    rules.append(evaluate(p1, "g_mid_u", "g_q_u", "net_u", "AH top-1 UNHEDGED"))
    p2 = sub("AH2")
    rules.append(evaluate(p2, "g_mid_h", "g_q_h", "net_h", "AH top-2 hedged"))
    rules.append(evaluate(p2, "g_mid_u", "g_q_u", "net_u", "AH top-2 unhedged"))
    pm = sub("PM1")
    rules.append(evaluate(pm, "g_mid_h", "g_q_h", "net_h", "PM top-1 hedged"))
    rules.append(evaluate(pm, "g_mid_u", "g_q_u", "net_u", "PM top-1 unhedged"))
    lo = p1[p1["d"] > 0]
    rules.append(evaluate(lo, "g_mid_h", "g_q_h", "net_h", "AH long-only (leader up) hedged"))
    rules.append(evaluate(lo, "g_mid_u", "g_q_u", "net_u", "AH long-only (leader up) unhedged"))
    sx_ = p1[p1["etf"].isin(["SMH", "SOXX"])]
    rules.append(evaluate(sx_, "g_mid_h", "g_q_h", "net_h", "EXPLORATORY comparator: AH top-1 where mapped ETF is SMH/SOXX, hedged"))
    sh = p1[p1["d"] < 0]
    rules.append(evaluate(sh, "g_mid_h", "g_q_h", "net_h", "AH shorts only (leader down) hedged [diagnostic]"))
    for s, lab in (("SOXL_AH", "SOXL (mapped SMH/SOXX) AH"), ("SOXL_PM", "SOXL (mapped SMH/SOXX) PM"), ("TQQQ_AH", "TQQQ (mega) AH"), ("TQQQ_PM", "TQQQ (mega) PM")):
        D = sub(s)
        rules.append(evaluate(D, "g_mid_u", "g_q_u", "net_u", lab + " unhedged"))
        rules.append(evaluate(D, "g_mid_h", "g_q_h", "net_h", lab + " hedged Lx SPY"))
    for s, lab in (("QQQ_AH", "QQQ-vs-SPY mega AH"), ("QQQ_PM", "QQQ-vs-SPY mega PM")):
        D = sub(s)
        rules.append(evaluate(D, "g_mid_h", "g_q_h", "net_h", lab + " hedged"))
        rules.append(evaluate(D, "g_mid_u", "g_q_u", "net_u", lab + " unhedged"))
    HD = pd.DataFrame(rules)
    HD.to_csv(RES / "afterhours_etf_headline.csv", index=False)
    # ---- by year (primary)
    yr = []
    for lab, D, nt in (("PRIMARY hedged", p1, "net_h"), ("AH top-1 unhedged", p1, "net_u"), ("AH top-2 hedged", p2, "net_h"), ("PM top-1 hedged", pm, "net_h")):
        for y in range(2021, 2027):
            g = D[D["year"] == y]
            gm = "g_mid_h" if nt == "net_h" else "g_mid_u"
            s = stat(g[nt], g["cluster"], 5)
            yr.append(dict(rule=lab, year=y, n=s["n"], nights=s["days"], gross_mid=round(g[gm].mean(), 1) if len(g) else np.nan,
                           net=round(s["mean"], 1) if s["n"] else np.nan, t=round(s["t"], 2) if np.isfinite(s["t"]) else np.nan))
    YR = pd.DataFrame(yr)
    YR.to_csv(RES / "afterhours_etf_byyear.csv", index=False)
    # ---- spreads by ETF (all rows with a valid quote, incl. > 30 bps)
    Q = TR[TR["spread"].notna()].drop_duplicates(["eid", "etf"])
    Q = Q[~Q["set"].str.startswith(("TQQQ", "SOXL"))]
    sp = Q.groupby("etf").agg(n=("spread", "size"), med_spread=("spread", "median"), mean_spread=("spread", "mean"),
                              share_le30=("spread", lambda s: (s <= MAXSP).mean()), med_lots=("side_lots", "median"),
                              med_usd=("size_usd", "median"), share_10k=("size_usd", lambda s: (s >= 1e4).mean())).reset_index()
    spl = TR[TR["spread"].notna() & TR["set"].str.startswith(("TQQQ", "SOXL"))].drop_duplicates(["eid", "etf"])
    spl = spl.groupby("etf").agg(n=("spread", "size"), med_spread=("spread", "median"), mean_spread=("spread", "mean"),
                                 share_le30=("spread", lambda s: (s <= MAXSP).mean()), med_lots=("side_lots", "median"),
                                 med_usd=("size_usd", "median"), share_10k=("size_usd", lambda s: (s >= 1e4).mean())).reset_index()
    SP = pd.concat([sp.sort_values("n", ascending=False), spl]).round(1)
    SP.to_csv(RES / "afterhours_etf_spreads.csv", index=False)
    allq = Q
    # ---- mechanical weight (beta terciles) primary AH, hedged
    mt = []
    b = p1["beta"].dropna()
    q1, q2 = b.quantile([1 / 3, 2 / 3])
    for lab, m in (("low beta (bottom tercile)", p1["beta"] <= q1), ("mid", (p1["beta"] > q1) & (p1["beta"] < q2)), ("high beta (top tercile)", p1["beta"] >= q2)):
        D = p1[m]
        r = evaluate(D, "g_mid_h", "g_q_h", "net_h", lab)
        r["beta_range"] = f"{D['beta'].min():.2f}..{D['beta'].max():.2f}"
        r["mean_spread"] = round(D["spread"].mean(), 1)
        mt.append(r)
    MT = pd.DataFrame(mt)
    MT.to_csv(RES / "afterhours_etf_beta_terciles.csv", index=False)
    # ---- multi-leader nights (EXPLORATORY)
    ml = []
    for lab, m in (("1 leader that night on this ETF", p1["n_all"] == 1), (">=2 leaders", p1["n_all"] >= 2), (">=2, all same direction", (p1["n_all"] >= 2) & (p1["n_opp"] == 0))):
        ml.append(evaluate(p1[m], "g_mid_h", "g_q_h", "net_h", lab))
    ML = pd.DataFrame(ml)
    ML.to_csv(RES / "afterhours_etf_multileader_EXPLORATORY.csv", index=False)
    # ---- placebo
    pl = []
    if len(PL):
        keyset = {}
        for s in ("AH1", "PM1", "QQQ_AH", "QQQ_PM"):
            keyset[s] = set(zip(EN[EN["set"] == s]["eid"], EN[EN["set"] == s]["etf"]))
        for s, lab in (("AH1", "AH top-1"), ("PM1", "PM top-1"), ("QQQ_AH", "QQQ mega AH"), ("QQQ_PM", "QQQ mega PM")):
            real = TR[(TR["set"] == s) & TR["g_bar_h"].notna()]
            plc = PL[[(e, t) in keyset[s] for e, t in zip(PL["eid"], PL["etf"])]]
            for per in ("DISC", "CONF"):
                for kind, D in (("real (bar entry)", real), ("placebo (bar entry)", plc)):
                    g = D[D["period"] == per]
                    sh, su = stat(g["g_bar_h"], g["cluster"]), stat(g["g_bar_u"], g["cluster"])
                    pl.append(dict(set=lab, period=per, kind=kind, n=sh["n"], nights=sh["days"], gross_hedged=round(sh["mean"], 1) if sh["n"] else np.nan,
                                   t_h=round(sh["t"], 2) if np.isfinite(sh["t"]) else np.nan, gross_unhedged=round(su["mean"], 1) if su["n"] else np.nan,
                                   t_u=round(su["t"], 2) if np.isfinite(su["t"]) else np.nan))
    PLT = pd.DataFrame(pl)
    PLT.to_csv(RES / "afterhours_etf_placebo.csv", index=False)
    # ---- portfolio (CONF, primary)
    sess = pd.to_datetime(pd.Series(dates))
    last = pd.Timestamp(TR["date"].max())
    sess = sess[(sess >= SPLIT) & (sess <= last)]
    port = []
    for lab, D, nt in (("primary hedged", p1, "net_h"), ("primary unhedged", p1, "net_u"), ("long-only hedged", p1[p1["d"] > 0], "net_h"),
                       ("long-only unhedged", p1[p1["d"] > 0], "net_u")):
        cf = D[D["period"] == "CONF"]
        sel = cf.sort_values(["cluster", "lmove"], ascending=[True, False]).groupby("cluster").head(5)
        daily = sel.groupby("cluster")[nt].sum() / 5 / 1e4
        pnl = pd.Series(0.0, index=[str(x.date()) for x in sess])
        ix = daily.index.intersection(pnl.index)
        pnl.loc[ix] = daily.loc[ix]
        eq = (1 + pnl).cumprod()
        sd = pnl.std(ddof=1)
        act = pnl[pnl != 0]
        yrs = pd.to_datetime(pd.Series(act.index)).dt.year.value_counts().sort_index().to_dict()
        port.append(dict(variant=lab, sessions=len(pnl), nights_active=len(act), names_per_active_night=round(sel.groupby("cluster").size().mean(), 2),
                         ann_arith=round(pnl.mean() * 252, 4), ann_compound=round(eq.iloc[-1] ** (252 / len(pnl)) - 1, 4),
                         sharpe=round(pnl.mean() / sd * math.sqrt(252), 2) if sd > 0 else np.nan, max_dd=round((eq / eq.cummax() - 1).min(), 4),
                         worst_night=round(pnl.min(), 4), best_night=round(pnl.max(), 4), active_by_year=str(yrs)))
    PT = pd.DataFrame(port)
    PT.to_csv(RES / "afterhours_etf_portfolio.csv", index=False)
    # ---- practicalities
    prac = {}
    E1 = p1.merge(EV[["eid", "tny", "tmad"]], on="eid", how="left")
    ny = pd.to_datetime(E1["tny"].str[:19])
    mad = pd.to_datetime(E1["tmad"].str[:19])
    h = lambda s: " / ".join(hhmm(x) for x in (s.dt.hour + s.dt.minute / 60).quantile([0.25, 0.5, 0.75]))  # noqa: E731
    prac["trigger clock AH primary entries NY (q25/med/q75)"] = h(ny)
    prac["trigger clock Madrid"] = h(mad)
    ty = pd.to_datetime(p1["tq"], unit="ns", utc=True)
    prac["entry (quote) clock NY"] = " / ".join(hhmm(x) for x in (ty.dt.tz_convert(NY).dt.hour + ty.dt.tz_convert(NY).dt.minute / 60).quantile([0.25, 0.5, 0.75]))
    prac["median minutes T -> entry quote"] = f"{p1['tmin'].median():.1f}"
    pm_ = p1.assign(m=p1["date"].dt.to_period("M"))
    prac["primary entries (night x ETF) per month; nights per month"] = f"{len(p1) / pm_['m'].nunique():.1f}; {p1['cluster'].nunique() / pm_['m'].nunique():.1f}"
    prac["median displayed size at touch, primary entries (lots x100 sh x mid) $; raw size x mid $"] = f"{p1['size_usd'].median():,.0f}; {p1['size_usd_raw'].median():,.0f}"
    prac["share primary entries with >= $10,000 displayed (lots x 100 assumption / raw size)"] = f"{(p1['size_usd'] >= 1e4).mean():.2f} / {(p1['size_usd_raw'] >= 1e4).mean():.2f}"
    prac["primary rows: median / mean quoted spread at entry (bps, traded rows)"] = f"{p1['spread'].median():.1f} / {p1['spread'].mean():.1f}"
    prac["median / mean spread across ALL AH1 quotes incl. > 30 bps"] = (f"{TR[(TR['set'] == 'AH1') & TR['spread'].notna()]['spread'].median():.1f} / "
                                                                         f"{TR[(TR['set'] == 'AH1') & TR['spread'].notna()]['spread'].mean():.1f}")
    ev = OK[OK["exit_vs_daily_open_bps"].notna()]
    prac["09:30 bar open vs ETF daily open (bps): median abs / 95th pct abs / share > 10 bps"] = (
        f"{ev['exit_vs_daily_open_bps'].abs().median():.1f} / {ev['exit_vs_daily_open_bps'].abs().quantile(0.95):.1f} / {(ev['exit_vs_daily_open_bps'].abs() > 10).mean():.3f}")
    # ---- text
    pc = HD.iloc[0]
    W("# After-hours ETF study: does a leader's extended-hours move carry over to sector ETFs, tradable at ETF spreads?\n")
    W("Generated by `scripts/afterhours_etf_study.py` (design, parameters, costs in its docstring, fixed before any ETF return was computed). "
      "Leader triggers are exactly the table of `afterhours_collateral_study.py`. Prices: Alpaca SIP 1-min bars (extended hours) and quotes. "
      "bps; SPY-abnormal = hedged. Extras are labelled EXPLORATORY.\n")
    W("## Funnel\n")
    for k, v in fun.items():
        W(f"- {k}: {v}")
    W("\n" + md_table(FS))
    W("\n(`traded` = two-sided quote found 2-30 min after T, spread <= 30 bps, 09:30 exit bar present. Sets: AH1 = primary; AH2 = top-2; PM1 = pre-market; "
      "QQQ_* = mega-cap QQQ-vs-SPY; SOXL_*/TQQQ_* = leveraged.)\n")
    W("## Measured ETF spreads / displayed size at entry (unique night x ETF, all quotes found incl. those > 30 bps)\n")
    W("Size: Alpaca `bs/as` are in round lots; $ = lots x 100 x mid (assumption; `size_usd_raw` in the entries csv treats the field as shares).\n")
    W(md_table(SP))
    W("\n## Time profile (rank-1 mapped ETF, hedged, signed by the leader's direction): fraction of the total 15:59-close -> 09:30-open move done by each checkpoint\n")
    W(md_table(PF))
    W("\n## Headline and secondary rules (bar: DISC net t > 3.0, CONF net > 0 and t > 2.0, >= 4 of 6 years positive)\n")
    W(md_table(HD[["rule", "n_DISC", "gross_mid_DISC", "gross_q_DISC", "net_DISC", "t_DISC", "n_CONF", "gross_mid_CONF", "gross_q_CONF", "net_CONF", "t_CONF", "years_pos", "pass"]].round(2)))
    W("\n`gross_mid` = from the quote midpoint at entry (signal), `gross_q` = at ask/bid (signal minus half spread), net = after 3 bps slippage + 2 x 1 bp fee (+2 borrow short) (+ 2 bps hedge leg when hedged).\n")
    W("## By year\n")
    W(md_table(YR))
    W("\n## Mechanical-weight control: beta of the ETF on the leader (primary AH, hedged)\n")
    W(md_table(MT.round(2)))
    W("\nA remaining drift in an ETF that holds the leader could be either slow constituent peers or a stale ETF price; holdings are not available so this cannot be separated.\n")
    W("## Multi-leader nights (EXPLORATORY, 3 variants)\n")
    W(md_table(ML.round(2)))
    W("\n## Placebo (same ETFs, same clock time on the leader's previous quiet day; bar-based entry, no quotes; gross, exit 09:30)\n")
    W(md_table(PLT))
    W("\n## Portfolio simulation (CONF, primary rule, <= 5 ETF positions per night at 1/5 capital each, ranked by leader |move|, net)\n")
    W(md_table(PT))
    W("\nHedged variants hold an equal-notional SPY leg on top of each ETF position (so gross exposure is 2x per name; capital counted on the ETF leg only).\n")
    W("## Practicalities\n")
    for k, v in prac.items():
        W(f"- {k}: {v}")
    W("\n## Caveats\n")
    W("- The trigger definition and the after-hours focus were chosen after seeing the single-stock study (not a fresh hypothesis family, though ETFs were never looked at before); "
      "confirmation runs to Nov 2026 so there is no untouched hold-out; the ETF list is today's survivors; point-in-time mapping uses only data up to 2 sessions before the event.\n"
      "- Extended-hours quotes can be thin for niche ETFs; the first two-sided quote may be a small-size quote; fills at the touch ignore queue/size; the SPY hedge leg uses bar opens "
      "(no SPY quotes downloaded) with a flat 2 bps charge; exit at the 09:30 auction price is assumed obtainable with 3 bps slippage.\n"
      "- European retail investors cannot buy US-domiciled ETFs under PRIIPs unless classified professional; the UCITS equivalents do not trade in US extended hours. "
      "Options/CFDs/futures such as NQ/ES micro futures (trading nearly 24h) may be the practical vehicle - not tested here.\n")
    (RES / "afterhours_etf.md").write_text("\n".join(L) + "\n")
    TR.to_csv(RES / "afterhours_etf_entries.csv.gz", index=False, compression="gzip")
    log("report written")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["all", "prep", "bars", "quotes", "placebo", "trades", "report"])
    a = ap.parse_args()
    st = {"prep": stage_prep, "bars": stage_bars, "quotes": stage_quotes, "placebo": stage_placebo_bars, "trades": stage_trades, "report": stage_report}
    for s in ["prep", "bars", "quotes", "placebo", "trades", "report"] if a.stage == "all" else [a.stage]:
        st[s]()


if __name__ == "__main__":
    main()
