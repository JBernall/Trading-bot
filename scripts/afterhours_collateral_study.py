#!/usr/bin/env python
"""After-hours collateral study: can the leader->peer transfer (peers gap with a big leader at the next open) be captured in the
EXTENDED-HOURS session, between the leader's news and the next regular open?

    .venv/bin/python scripts/afterhours_collateral_study.py --stage all   # prep -> bars -> trades -> quotes -> report
Only Alpaca market-data GET requests (bars, quotes) via nes.get_json (credentials via nes.load_creds, never printed). No sec.gov.
Throttled to 95 requests/min (shared account), 429 back-off from nes.get_json, every response cached in data/afterhours/, resumable.
Outputs: data/afterhours/*, results/afterhours_collateral.md, results/afterhours_collateral_*.csv.

PRE-SPECIFIED DESIGN (fixed before any return was computed)
 Leader events: PRIMARY events of data/collateral/events.csv.gz (>= $200M/day, |abnormal gap| >= 5%, 8-K accepted between the prior
   close and the open) from 2021-01-01.  8-K acceptance time: earliest filing accepted in that window.
 Peers: correlation peers of collateral_study with corr >= 0.45 (<0.45 never used) plus links_llm.csv links (supplier/customer/ecosystem/
   competitor, strength >= 2, since_year <= event year, expected_sign ignored: ALL traded in the leader's direction).  A peer listed
   by several leaders the same day goes to the largest-|gap| leader.  Peers with their own 8-K in the window are excluded.  Peer type =
   supplier/customer/ecosystem (link) > corr>=0.60 > corr 0.45-0.60 > competitor (competitors with corr >= 0.45 count as corr peers).
   PRIMARY RULE = every peer type except 'competitor'.
 Data: Alpaca SIP 1-minute bars, adjustment=split, covering (prior regular close - 10 min) .. (open + 10 min); extended hours included.
 Reference: close of the last bar starting before the regular close (15:59) of the prior session (the 16:00 bar holds the closing cross).
 Trigger T: the END of the first leader bar (start >= max(acceptance - 30 min, close + 1 min), start < 09:30) at which the leader's
   close is >= 4% away from its reference in SPY-abnormal terms, with >= 5 leader bars in the 15 minutes up to that bar.  No trigger ->
   event dropped.  Direction d = sign of that abnormal move.  AH trigger = T on the prior session date, PM trigger = T on event day.
 Entry: open of the first peer bar starting >= T + 2 min and <= T + 30 min and before 09:30 (else no trade).  Exit PRIMARY: open of the
   09:30 bar (first bar in [09:30, 09:33)); SECONDARY: 09:35 bar (first bar in [09:35, 09:38)).  Return = SPY-abnormal (SPY open at the
   same timestamp, else last SPY close), signed by d (positive = peer follows the leader).
 Costs (bps, round trip): 0.5 x MEAN quoted spread of the entry-minute (measured from Alpaca quotes on a seeded stratified sample of
   entries; strata = entry session AH/PM x liquidity bucket of the peer's 20d dollar volume) + 0.5 x 1.5 x regular-session 09:31 spread
   (results/gap_fade_spreads.csv, 4-7% bucket, period x liquidity) + 2 fees (+5 if short).  If quotes are unavailable: 3 x the 09:31 spread.
 Split DISC < 2024-01-01 <= CONF, SE clustered by event date.  Cell family = ALL + single-dimension levels of {trigger session, leader
   direction, peer type, minutes T->entry, leader |move| at T} x {exit 09:30, 09:35}; testable in DISC N>=100 & >=30 clusters & net>0;
   one-sided p of the net t, Benjamini-Hochberg 10% over the family; confirmation for survivors.
   BAR: primary rule (exit 09:30) net t > 2.5 in DISC AND net > 0 with t > 1.5 in CONF.
 Placebo: same peers and clock times on the leader's previous quiet day (no 8-K, |gap| < 2%); direction copied from the real event.
 Portfolio (CONF only, primary rule): per event day equal weight over that day's entries, at most 10 (ranked by leader |move| at T,
   then correlation), 1/10 of capital each, no leverage.
"""
import argparse
import hashlib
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
AD = ROOT / "data" / "afterhours"
MIN = nes.MIN
NY = "America/New_York"
START = pd.Timestamp("2021-01-01")
SPLIT = cs.SPLIT
RATE = 95
SEED = 42
TRIG, MINBARS = 0.04, 5
FEES, BORROW = 2.0, 5.0
PEER_CORR = 0.45
PTYPES = ["corr 0.45-0.60", "corr>=0.60", "supplier", "customer", "ecosystem", "competitor"]
RELP = {"supplier": 0, "customer": 1, "ecosystem": 2, "competitor": 3}
CHK = ["T-15m", "T", "T+2m", "T+5m", "T+15m", "T+60m", "20:00", "08:00", "09:30"]
LIQS = [">100M", "25-100M", "5-25M"]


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
    for s, g in df.groupby("sym"):
        g = g.sort_values("t").drop_duplicates("t")
        out[s] = Arr(g["t"].to_numpy(np.int64), g["o"].to_numpy(float), g["c"].to_numpy(float), g["v"].to_numpy(float))
    return out


# ------------------------------------------------------------------ prep
def stage_prep():
    P = cs.load_panel_arrays()
    cal, si, syms, O, dv20, prevC, G, news, F = (P[k] for k in ("cal", "si", "syms", "O", "dv20", "prevC", "G", "news", "F"))
    E = pd.read_csv(cs.CD / "events.csv.gz", parse_dates=["date"])
    fun = {"PRIMARY leader events in collateral table": int((E["pop"] == "PRIMARY").sum())}
    E = E[(E["pop"] == "PRIMARY") & (E["date"] >= START)].copy()
    fun["  from 2021-01-01"] = len(E)
    fts = {i: np.sort(g["ts"].to_numpy(np.int64)) for i, g in F.groupby("i")}
    Fn = F[F["jnews"] >= 0].groupby(["i", "jnews"])["ts"].min()
    E["acc"] = [int(Fn.get((i, j), -1)) for i, j in zip(E["i"], E["j"])]
    fun["  with an identifiable pre-open 8-K acceptance time"] = int((E["acc"] > 0).sum())
    E = E[E["acc"] > 0].copy()
    S = cal.S

    def has8k(i, lo, hi):
        a = fts.get(i)
        return bool(a is not None and np.searchsorted(a, hi, "left") > np.searchsorted(a, lo, "left"))

    # placebo day: previous quiet day of the leader
    jp = []
    for i, j in zip(E["i"], E["j"]):
        r = -1
        for k in range(j - 1, max(j - 40, 2), -1):
            if np.isfinite(O[i, k]) and np.isfinite(G[i, k]) and abs(G[i, k]) < 0.02 and not news[i, k]:
                r = k
                break
        jp.append(r)
    E["jp"] = jp
    E["dir"] = np.where(E["G"] > 0, "up", "down")
    E["period"] = np.where(E["date"] < SPLIT, "DISC", "CONF")
    # peers: correlation
    A = pd.read_csv(cs.CD / "peers.csv.gz", usecols=["eid", "def", "kind", "pop", "pi", "corr"])
    A = A[(A["def"] == "corr") & (A["kind"] == "event") & (A["pop"] == "PRIMARY") & (A["corr"] >= PEER_CORR)][["eid", "pi", "corr"]]
    # links
    L = pd.read_csv(cs.CD / "links_llm.csv")
    L = L[L["strength"] >= 2].rename(columns={"leader": "sym", "linked": "psym"})
    LK = E[["eid", "sym", "year"]].merge(L, on="sym")
    LK = LK[LK["since_year"] <= LK["year"]]
    LK = LK[LK["psym"].isin(si) & (LK["psym"] != LK["sym"])].copy()
    LK["pi"] = LK["psym"].map(si)
    LK["rp"] = LK["relation"].map(RELP)
    LK = LK.sort_values(["eid", "pi", "rp"]).drop_duplicates(["eid", "pi"])[["eid", "pi", "relation", "strength"]]
    fun["event x link rows (strength>=2, since_year<=year)"] = len(LK)
    fun["event x corr>=0.45 peer rows"] = len(A)
    R = A.merge(LK, on=["eid", "pi"], how="outer")
    R = R.merge(E[["eid", "i", "j", "jp", "G", "sym", "date", "period", "dir"]], on="eid")
    pj, pi = R["j"].to_numpy(), R["pi"].to_numpy()
    ok = np.isfinite(O[pi, pj]) & (prevC[pi, pj] >= 5) & (pi != R["i"].to_numpy())
    fun["  union before panel filters (finite open, prior close>=5)"] = len(R)
    R = R[ok].copy()
    R["agap"] = R["G"].abs()
    R = R.sort_values(["j", "pi", "agap"], ascending=[True, True, False]).drop_duplicates(["j", "pi"])
    fun["  after assigning shared peers to the largest-|gap| leader"] = len(R)
    R["psym"] = syms[R["pi"].to_numpy()]
    R["dv20_p"] = dv20[R["pi"].to_numpy(), R["j"].to_numpy()]
    rel = R["relation"].fillna("")
    cr = R["corr"].fillna(-1)
    R["ptype"] = np.where(rel.isin(["supplier", "customer", "ecosystem"]), rel,
                          np.where(cr >= 0.6, "corr>=0.60", np.where(cr >= PEER_CORR, "corr 0.45-0.60", "competitor")))
    R["primary"] = R["ptype"] != "competitor"
    lo = cal.sc[R["j"].to_numpy() - 1]
    hi = cal.so[R["j"].to_numpy()]
    R["own8k"] = [has8k(p, a, b) for p, a, b in zip(R["pi"], lo, hi)]
    jpv = R["jp"].to_numpy()
    R["own8k_pl"] = [(jq < 2) or has8k(p, cal.sc[jq - 1], cal.so[jq]) for p, jq in zip(R["pi"], jpv)]
    fun["  excluded: own 8-K in the window"] = int(R["own8k"].sum())
    fun["  peer rows kept (all types)"] = int((~R["own8k"]).sum())
    for t in PTYPES:
        fun[f"    type {t}"] = int(((R["ptype"] == t) & ~R["own8k"]).sum())
    R = R.rename(columns={"sym": "leader"})
    E.to_csv(ad("") / "events.csv.gz", index=False)
    R.to_csv(ad("") / "peers.csv.gz", index=False)
    (ad("") / "funnel_prep.json").write_text(json.dumps(fun, indent=1, default=str))
    for k, v in fun.items():
        log(f"{k}: {v}")
    sess = pd.DataFrame({"j": np.arange(S), "date": pd.to_datetime(pd.Series(cal.sdates)), "so": cal.so, "sc": cal.sc})
    sess.to_csv(ad("") / "sessions.csv.gz", index=False)


def load_prep():
    E = pd.read_csv(ad("") / "events.csv.gz", parse_dates=["date"])
    R = pd.read_csv(ad("") / "peers.csv.gz", parse_dates=["date"], keep_default_na=False, na_values=[""])
    for c in ("own8k", "own8k_pl", "primary"):
        R[c] = R[c].astype(str) == "True"
    S = pd.read_csv(ad("") / "sessions.csv.gz")
    return E, R, S["so"].to_numpy(np.int64), S["sc"].to_numpy(np.int64), S["date"].to_numpy()


# ------------------------------------------------------------------ bars download
def fetch_multi(ch, s, e):
    q = {"symbols": ",".join(ch), "timeframe": "1Min", "start": nes.rfc(s), "end": nes.rfc(e), "limit": 10000,
         "adjustment": "split", "feed": "sip"}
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
        if err.code not in (400, 422) or len(ch) == 1:
            if len(ch) == 1:
                return []
            raise
        rows = []
        for sy in ch:
            rows += fetch_multi([sy], s, e)
    return rows


def run_jobs(jobs, label):
    """jobs: (path, symbols, start_ts, end_ts); skips cached paths; atomic writes."""
    jobs = [x for x in jobs if not x[0].exists()]
    log(f"{label}: {len(jobs)} requests-groups to download")
    nes.LIM = nes.Limiter(RATE)

    def go(x):
        p, ch, s, e = x
        try:
            rows = fetch_multi(ch, s, e)
        except nes.ApiError as err:
            log("fail", p.name, err)
            return
        df = pd.DataFrame(rows, columns=["sym", "t", "o", "c", "v"])
        if len(df):
            df["t"] = nes.to_ns(pd.to_datetime(df["t"], utc=True))
        tmp = p.with_suffix(".tmp")
        df.to_csv(tmp, index=False, compression="gzip")
        os.replace(tmp, p)

    with ThreadPoolExecutor(3) as ex:
        for i, _ in enumerate(ex.map(go, jobs)):
            if (i + 1) % 100 == 0:
                log(f"{label} {i + 1}/{len(jobs)}")


def win(so, sc, j):
    return pd.Timestamp(int(sc[j - 1]) - 10 * MIN, tz="UTC"), pd.Timestamp(int(so[j]) + 10 * MIN, tz="UTC")


def stage_bars():
    E, R, so, sc, _ = load_prep()
    bd = ad("bars")
    jobs = []
    for e in E.itertuples():
        syms = ["SPY", e.sym] + sorted(R.loc[(R["eid"] == e.eid) & ~R["own8k"], "psym"])
        s, t = win(so, sc, e.j)
        jobs.append((bd / f"R_{e.eid}.csv.gz", list(dict.fromkeys(syms)), s, t))
    run_jobs(jobs, "real windows")
    TG = compute_events(E, R, so, sc)
    pj = []
    for e in E.itertuples():
        if e.eid not in TG or e.jp < 2:
            continue
        syms = ["SPY"] + sorted(R.loc[(R["eid"] == e.eid) & ~R["own8k_pl"], "psym"])
        if len(syms) < 2:
            continue
        s, t = win(so, sc, e.jp)
        pj.append((bd / f"P_{e.eid}.csv.gz", syms, s, t))
    run_jobs(pj, "placebo windows")
    log("bars stage finished")


# ------------------------------------------------------------------ measurement helpers
def ref_close(a, close_ns):
    if a is None or not len(a.t):
        return np.nan
    k = int(np.searchsorted(a.t, close_ns, "left")) - 1
    return a.c[k] if k >= 0 and a.t[k] >= close_ns - 15 * MIN else np.nan


def px_at(a, t, ref, tmin):
    """last close of a bar starting before t (and >= tmin), else ref."""
    if a is None:
        return ref
    k = int(np.searchsorted(a.t, t, "left")) - 1
    return a.c[k] if k >= 0 and a.t[k] >= tmin else ref


def spy_open_at(S, t):
    k = int(np.searchsorted(S.t, t, "left"))
    if k < len(S.t) and S.t[k] == t:
        return S.o[k]
    return S.c[k - 1] if k >= 1 else np.nan


def find_trigger(L, S, refL, refS, sc0, so0, acc):
    t0 = max(acc - 30 * MIN, sc0 + MIN)
    k0, k1 = int(np.searchsorted(L.t, t0, "left")), int(np.searchsorted(L.t, so0, "left"))
    if k1 <= k0:
        return None
    idx = np.arange(k0, k1)
    st = L.t[idx]
    ks = np.searchsorted(S.t, st, "right") - 1
    spc = np.where(ks >= 0, S.c[np.clip(ks, 0, None)], refS)
    r = (L.c[idx] / refL - 1) - (spc / refS - 1)
    cnt = np.searchsorted(L.t, st, "right") - np.searchsorted(L.t, st - 15 * MIN, "right")
    ok = (np.abs(r) >= TRIG) & (cnt >= MINBARS)
    if not ok.any():
        return None
    q = int(np.argmax(ok))
    return int(st[q] + MIN), float(r[q])


def compute_events(E, R, so, sc):
    """trigger per event from cached leader bars -> dict eid -> dict."""
    out, stats = {}, dict(nofile=0, noref=0, notrig=0)
    bd = ad("bars")
    for e in E.itertuples():
        p = bd / f"R_{e.eid}.csv.gz"
        if not p.exists():
            stats["nofile"] += 1
            continue
        B = load_bars(p)
        L, S = B.get(e.sym), B.get("SPY")
        if L is None or S is None:
            stats["noref"] += 1
            continue
        c0 = int(sc[e.j - 1])
        refL, refS = ref_close(L, c0), ref_close(S, c0)
        if not (np.isfinite(refL) and np.isfinite(refS)):
            stats["noref"] += 1
            continue
        tr = find_trigger(L, S, refL, refS, c0, int(so[e.j]), int(e.acc))
        if tr is None:
            stats["notrig"] += 1
            continue
        T, r = tr
        tny = pd.Timestamp(T, tz="UTC").tz_convert(NY)
        pm = tny.date() == e.date.date()
        # leader's own path
        kx = int(np.searchsorted(L.t, int(so[e.j]), "left"))
        ltot = np.nan
        if kx < len(L.t) and L.t[kx] - so[e.j] <= 3 * MIN:
            ltot = ((L.o[kx] / refL - 1) - (spy_open_at(S, L.t[kx]) / refS - 1))
        out[e.eid] = dict(eid=e.eid, T=T, d=1.0 if r > 0 else -1.0, lmove=r, ltot=ltot, sess="PM" if pm else "AH", tny=tny,
                          refL=refL, refS=refS)
    log("trigger stats", stats, "triggered", len(out))
    compute_events.stats = stats
    return out


def peer_rows(B, peers, T, d, c0, o0, e_date, prev_date, kind, profile):
    """one dict per peer. B: sym->Arr; T: trigger ns; c0/o0: prior close / open of the evaluated session."""
    S = B.get("SPY")
    rows = []
    if S is None:
        return rows
    refS = ref_close(S, c0)
    tmin = c0 + MIN
    for r in peers.itertuples():
        a = B.get(r.psym)
        row = dict(eid=r.eid, kind=kind, psym=r.psym, ptype=r.ptype, primary=r.primary, corr=r.corr, dv20_p=r.dv20_p, j=r.j,
                   date=r.date, period=r.period, d=d, entry=False, why="no bars", dv30=0.0, nb30=0)
        if a is None or not len(a.t):
            rows.append(row)
            continue
        m30 = (a.t >= T) & (a.t < T + 30 * MIN)
        row["dv30"] = float((a.c[m30] * a.v[m30]).sum())
        row["nb30"] = int(m30.sum())
        refP = ref_close(a, c0)
        ke = int(np.searchsorted(a.t, T + 2 * MIN, "left"))
        kx0 = int(np.searchsorted(a.t, o0, "left"))
        kx1 = int(np.searchsorted(a.t, o0 + 5 * MIN, "left"))
        xb0 = kx0 if kx0 < len(a.t) and a.t[kx0] - o0 < 3 * MIN else -1
        xb1 = kx1 if kx1 < len(a.t) and a.t[kx1] - (o0 + 5 * MIN) < 3 * MIN else -1
        if profile and np.isfinite(refP) and np.isfinite(refS) and xb0 >= 0:
            tot = (a.o[xb0] / refP - 1) - (spy_open_at(S, a.t[xb0]) / refS - 1)
            row["tot"] = d * tot * 1e4
            t2000 = pd.Timestamp(f"{prev_date.date()} 20:00", tz=NY).value
            t0800 = pd.Timestamp(f"{e_date.date()} 08:00", tz=NY).value
            pts = {"T-15m": T - 15 * MIN, "T": T, "T+2m": T + 2 * MIN, "T+5m": T + 5 * MIN, "T+15m": T + 15 * MIN,
                   "T+60m": T + 60 * MIN, "20:00": t2000, "08:00": t0800}
            for nm, t in pts.items():
                if t > o0 or (nm in ("20:00", "08:00") and t < T):
                    row["p_" + nm] = np.nan
                    continue
                pp, ss = px_at(a, t, refP, tmin), px_at(S, t, refS, tmin)
                row["p_" + nm] = d * ((pp / refP - 1) - (ss / refS - 1)) * 1e4
            row["p_09:30"] = row["tot"]
        if ke >= len(a.t) or a.t[ke] > T + 30 * MIN:
            row["why"] = "no trade in 30m window"
            rows.append(row)
            continue
        if a.t[ke] >= o0 - 0:
            row["why"] = "window ends after open"
            rows.append(row)
            continue
        if xb0 < 0:
            row["why"] = "no 09:30 bar"
            row["entry_t"] = int(a.t[ke])
            rows.append(row)
            continue
        et = int(a.t[ke])
        se = spy_open_at(S, et)
        row.update(entry=True, why="ok", entry_t=et, tmin=(et - T) / MIN, entry_px=a.o[ke])
        if np.isfinite(refP) and np.isfinite(refS):
            row["pre"] = d * ((a.o[ke] / refP - 1) - (se / refS - 1)) * 1e4
        for nm, xb in (("0930", xb0), ("0935", xb1)):
            if xb < 0:
                row["g" + nm] = np.nan
                continue
            sx = spy_open_at(S, a.t[xb])
            row["g" + nm] = d * ((a.o[xb] / a.o[ke] - 1) - (sx / se - 1)) * 1e4
        rows.append(row)
    return rows


# ------------------------------------------------------------------ trades
def stage_trades():
    E, R, so, sc, dates = load_prep()
    TG = compute_events(E, R, so, sc)
    bd = ad("bars")
    real, plc, ev = [], [], []
    nopl = 0
    for e in E.itertuples():
        if e.eid not in TG:
            continue
        g = TG[e.eid]
        pe = R[(R["eid"] == e.eid) & ~R["own8k"]]
        ev.append(dict(eid=e.eid, leader=e.sym, date=e.date, period=e.period, G=e.G, T=g["T"], d=g["d"], lmove=g["lmove"],
                       ltot=g["ltot"] * 1e4 * g["d"] if np.isfinite(g["ltot"]) else np.nan, sess=g["sess"],
                       tny=str(g["tny"]), tmad=str(pd.Timestamp(g["T"], tz="UTC").tz_convert("Europe/Madrid")),
                       tny_h=g["tny"].hour + g["tny"].minute / 60, n_peers=len(pe), n_primary=int(pe["primary"].sum()),
                       gap_agrees=bool(np.sign(e.G) == g["d"])))
        if len(pe):
            B = load_bars(bd / f"R_{e.eid}.csv.gz")
            for r in peer_rows(B, pe, g["T"], g["d"], int(sc[e.j - 1]), int(so[e.j]), e.date, pd.Timestamp(dates[e.j - 1]), "real", True):
                r.update(sess=g["sess"], lmove=abs(g["lmove"]), cluster=str(e.date.date()))
                real.append(r)
        # placebo: same clock time on the leader's previous quiet day
        p = bd / f"P_{e.eid}.csv.gz"
        if e.jp >= 2 and p.exists():
            pep = R[(R["eid"] == e.eid) & ~R["own8k_pl"]]
            tny = g["tny"]
            pd_date = pd.Timestamp(dates[e.jp]) if g["sess"] == "PM" else pd.Timestamp(dates[e.jp - 1])
            Tp = pd.Timestamp(f"{pd_date.date()} {tny.strftime('%H:%M:%S')}", tz=NY).value
            if Tp < sc[e.jp - 1] + MIN or Tp >= so[e.jp]:
                nopl += 1
                continue
            B = load_bars(p)
            for r in peer_rows(B, pep, Tp, g["d"], int(sc[e.jp - 1]), int(so[e.jp]), pd.Timestamp(dates[e.jp]), pd.Timestamp(dates[e.jp - 1]), "placebo", False):
                r.update(sess=g["sess"], lmove=abs(g["lmove"]), cluster=str(e.date.date()))
                plc.append(r)
    EV, TR, PL = pd.DataFrame(ev), pd.DataFrame(real), pd.DataFrame(plc)
    EV.to_csv(ad("") / "events_trig.csv.gz", index=False)
    TR.to_csv(ad("") / "trades_real.csv.gz", index=False)
    PL.to_csv(ad("") / "trades_placebo.csv.gz", index=False)
    log(f"events triggered {len(EV)}, real peer rows {len(TR)}, entries {int(TR['entry'].sum())}, placebo rows {len(PL)} (skipped {nopl})")


# ------------------------------------------------------------------ quotes
def valid_sp(q):
    ap, bp = q.get("ap", 0.0), q.get("bp", 0.0)
    if not (bp > 0 and ap > bp):
        return None
    sp = (ap - bp) / ((ap + bp) / 2) * 1e4
    return sp if sp < 2000 else None


def entry_spread(sym, es):
    """time-weighted quoted spread (bps) over [es, es+60s) using the quote in force at es (last valid one within 30 min)."""
    qd = ad("quotes")
    p = qd / f"{sym}_{es}.json"
    if p.exists():
        return json.loads(p.read_text())
    ts = lambda ns: nes.rfc(pd.Timestamp(ns, tz="UTC"))  # noqa: E731
    base = "https://data.alpaca.markets/v2/stocks/%s/quotes?" % sym
    try:
        d1 = nes.get_json(base + urllib.parse.urlencode({"start": ts(es - 30 * 60 * 10 ** 9), "end": ts(es), "limit": 10, "feed": "sip",
                                                         "sort": "desc"}))
        d2 = nes.get_json(base + urllib.parse.urlencode({"start": ts(es), "end": ts(es + 60 * 10 ** 9), "limit": 10000, "feed": "sip"}))
    except nes.ApiError as err:
        return dict(sp=None, err=err.code)
    pre = [q for q in (d1.get("quotes") or []) if valid_sp(q) is not None]
    ins = d2.get("quotes") or []
    pts = []
    age = None
    if pre:
        q = pre[0]
        age = (es - nes.to_ns(pd.to_datetime([q["t"]], utc=True))[0]) / 1e9
        pts.append((es, valid_sp(q)))
    for q in ins:
        s = valid_sp(q)
        if s is not None:
            pts.append((int(nes.to_ns(pd.to_datetime([q["t"]], utc=True))[0]), s))
    out = dict(sp=None, n_in=len(ins), age=age, cov=0.0, trunc=bool(d2.get("next_page_token")))
    if pts:
        pts.sort()
        end = es + 60 * 10 ** 9
        tt = [max(t, es) for t, _ in pts] + [end]
        w = np.diff(tt).astype(float)
        sp = np.array([s for _, s in pts])
        if w.sum() > 0:
            out["sp"] = float((w * sp).sum() / w.sum())
            out["cov"] = float(w.sum() / (60 * 10 ** 9))
    p.write_text(json.dumps(out))
    return out


def sess_entry(et, date):
    return "PM" if pd.Timestamp(int(et), tz="UTC").tz_convert(NY).date() == pd.Timestamp(date).date() else "AH"


def liq(dv):
    return ">100M" if dv >= 100e6 else ("25-100M" if dv >= 25e6 else "5-25M")


def stage_quotes():
    TR = pd.read_csv(ad("") / "trades_real.csv.gz", parse_dates=["date"])
    X = TR[TR["entry"] & TR["primary"] & TR["g0930"].notna()].copy()
    X["esess"] = [sess_entry(a, b) for a, b in zip(X["entry_t"], X["date"])]
    X["liq"] = X["dv20_p"].map(liq)
    rng = np.random.default_rng(SEED)
    QUOTA = 100
    parts = []
    for (s, l), g in X.groupby(["esess", "liq"]):
        parts.append(g.iloc[np.sort(rng.choice(len(g), min(QUOTA, len(g)), replace=False))])
    Sm = pd.concat(parts)
    log(f"quote sample: {len(Sm)} entries; strata sizes {Sm.groupby(['esess', 'liq']).size().to_dict()}")
    nes.LIM = nes.Limiter(RATE)
    jobs = list(zip(Sm["psym"], Sm["entry_t"].astype(np.int64)))

    def go(x):
        try:
            return entry_spread(x[0], int(x[1]))
        except Exception as err:  # keep going; recorded as missing
            log("quote fail", x, err)
            return dict(sp=None)

    with ThreadPoolExecutor(3) as ex:
        res = []
        for i, r in enumerate(ex.map(go, jobs)):
            res.append(r)
            if (i + 1) % 100 == 0:
                log(f"quotes {i + 1}/{len(jobs)}")
    Sm = Sm.reset_index(drop=True)
    Sm["sp"] = [r.get("sp") for r in res]
    Sm["age"] = [r.get("age") for r in res]
    Sm["cov"] = [r.get("cov") for r in res]
    Sm["n_in"] = [r.get("n_in") for r in res]
    Sm["err"] = [r.get("err") for r in res]
    Sm[["eid", "psym", "date", "esess", "liq", "dv20_p", "entry_t", "sp", "age", "cov", "n_in", "err"]].to_csv(
        RES / "afterhours_collateral_quotes.csv", index=False)
    log("quotes stage finished; valid spreads:", int(Sm["sp"].notna().sum()))


# ------------------------------------------------------------------ analysis
def stat(x, g, minc=30):
    x = np.asarray(x, float)
    g = np.asarray(g)
    m = np.isfinite(x)
    x, g = x[m], g[m]
    if len(x) < 2:
        return dict(n=len(x), days=0, mean=np.nan, t=np.nan, med=np.nan)
    n, mu, se = gns.cl_mean(x, g)
    nc = len(np.unique(g))
    return dict(n=n, days=nc, mean=mu, t=gns.tval(mu, se) if nc >= minc else np.nan, med=float(np.median(x)))


def fmt(x, d=1):
    return "nan" if pd.isna(x) else f"{x:+.{d}f}"


def tf(x):
    return "nan" if pd.isna(x) else f"{x:.2f}"


def md_table(df):
    cols = list(df.columns)
    L = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in df.itertuples(index=False):
        L.append("| " + " | ".join(str(v) for v in r) + " |")
    return "\n".join(L)


def stage_report():
    EV = pd.read_csv(ad("") / "events_trig.csv.gz", parse_dates=["date"])
    TR = pd.read_csv(ad("") / "trades_real.csv.gz", parse_dates=["date"])
    PL = pd.read_csv(ad("") / "trades_placebo.csv.gz", parse_dates=["date"])
    QS = pd.read_csv(RES / "afterhours_collateral_quotes.csv") if (RES / "afterhours_collateral_quotes.csv").exists() else pd.DataFrame()
    funp = json.loads((ad("") / "funnel_prep.json").read_text())
    E, R, so, sc, dates = load_prep()
    SP = pd.read_csv(RES / "gap_fade_spreads.csv")
    SP = SP[SP["gap"] == "4-7%"].set_index(["period", "liq"])
    # ---- costs
    for D in (TR, PL):
        D["liq"] = D["dv20_p"].map(liq)
        D["esess"] = [sess_entry(a, b) if np.isfinite(a) else "" for a, b in zip(D["entry_t"], D["date"])]
        D["short"] = D["d"] < 0
    nvalid = int(QS["sp"].notna().sum()) if len(QS) else 0
    quotes_ok = nvalid >= 50
    qtab = pd.DataFrame()
    spm = {}
    if quotes_ok:
        qtab = QS.dropna(subset=["sp"]).groupby(["esess", "liq"])["sp"].agg(["count", "mean", "median"]).reset_index()
        sess_mean = QS.dropna(subset=["sp"]).groupby("esess")["sp"].mean().to_dict()
        for r in qtab.itertuples():
            spm[(r.esess, r.liq)] = r.mean if r.count >= 10 else sess_mean[r.esess]
        for s in ("AH", "PM"):
            for l in LIQS:
                spm.setdefault((s, l), sess_mean.get(s, np.nan))
    for D in (TR, PL):
        s931 = np.array([SP.loc[(p, l), "s0931"] for p, l in zip(D["period"], D["liq"])])
        s935 = np.array([SP.loc[(p, l), "s0935"] for p, l in zip(D["period"], D["liq"])])
        ent = np.array([spm.get((a, b), np.nan) if quotes_ok else 3 * c for a, b, c in zip(D["esess"], D["liq"], s931)])
        D["c_ent"] = 0.5 * ent
        D["cost0930"] = D["c_ent"] + 0.75 * s931 + FEES + BORROW * D["short"]
        D["cost0935"] = D["c_ent"] + 0.75 * s935 + FEES + BORROW * D["short"]
        D["n0930"] = D["g0930"] - D["cost0930"]
        D["n0935"] = D["g0935"] - D["cost0935"]
        D["tbin"] = pd.cut(D["tmin"], [2, 5, 15, 30.01], right=False, labels=["2-5m", "5-15m", "15-30m"]).astype(str)
        D["mbin"] = pd.cut(D["lmove"], [0.04, 0.07, 0.12, 9], right=False, labels=["4-7%", "7-12%", ">12%"]).astype(str)
        D["ldir"] = np.where(D["d"] > 0, "up", "down")
    TR.to_csv(RES / "afterhours_collateral_entries.csv.gz", index=False, compression="gzip")
    L = []
    W = L.append
    # ---- funnel
    st = getattr(compute_events, "stats", None)
    prim = TR[TR["primary"]]
    ent = prim[prim["entry"]]
    ev_ent = ent["eid"].nunique()
    fun = {"events (PRIMARY, 2021+, with acceptance time)": len(E), "events with a trigger (>=4% abnormal in extended hours)": len(EV),
           "  of which trigger in after-hours": int((EV["sess"] == "AH").sum()), "  of which trigger in pre-market": int((EV["sess"] == "PM").sum()),
           "triggered events whose leader gap sign agrees with the trigger direction": int(EV["gap_agrees"].sum()),
           "peer rows (all types, no own 8-K) of triggered events": len(TR), "  primary-rule peer rows": len(prim),
           "  primary rows with an extended-hours entry (traded in 30m window)": len(ent),
           "  primary rows with entry AND 09:30 exit bar": int(ent["g0930"].notna().sum()),
           "events with >=1 primary entry": ev_ent}
    # ---- profile
    prof = []
    for grp, sel in (("all", slice(None)), ("AH", TR["sess"] == "AH"), ("PM", TR["sess"] == "PM")):
        for tag, m2 in (("all peers", TR["tot"].notna()), ("peers that traded 2-30m after T (tradable)", TR["tot"].notna() & TR["entry"])):
            base = TR[m2 & TR["primary"]]
            base = base[sel] if not isinstance(sel, slice) else base
            for cp in CHK:
                col = "p_" + cp
                b = base[base[col].notna()] if cp != "09:30" else base
                if not len(b):
                    continue
                mc, mt = b[col].mean(), b["tot"].mean()
                prof.append(dict(trigger=grp, peers=tag, checkpoint=cp, n=len(b), mean_bps=mc, total_bps=mt, fraction=mc / mt if mt else np.nan))
    PF = pd.DataFrame(prof)
    PF.to_csv(RES / "afterhours_collateral_profile.csv", index=False)
    # ---- headline
    P0 = TR[TR["primary"] & TR["entry"]]

    def line(D, exitn, label):
        out = dict(group=label, exit=exitn)
        for per in ("DISC", "CONF"):
            g = D[D["period"] == per]
            sg, sn = stat(g["g" + exitn], g["cluster"]), stat(g["n" + exitn], g["cluster"])
            out.update({f"n_{per}": sn["n"], f"clusters_{per}": sn["days"], f"gross_{per}": sg["mean"], f"t_gross_{per}": sg["t"],
                        f"cost_{per}": float(g["cost" + exitn][g["g" + exitn].notna()].mean()) if sn["n"] else np.nan,
                        f"net_{per}": sn["mean"], f"t_net_{per}": sn["t"], f"median_gross_{per}": sg["med"]})
        return out

    heads = []
    for exitn in ("0930", "0935"):
        heads.append(line(P0, exitn, "PRIMARY all"))
        for s in ("AH", "PM"):
            heads.append(line(P0[P0["sess"] == s], exitn, f"PRIMARY trigger {s}"))
        for ld in ("up", "down"):
            heads.append(line(P0[P0["ldir"] == ld], exitn, f"PRIMARY leader {ld}"))
    HD = pd.DataFrame(heads)
    HD.to_csv(RES / "afterhours_collateral_headline.csv", index=False)
    # already priced / remaining
    pr = P0[P0["g0930"].notna()]
    already = {per: (pr[pr["period"] == per]["pre"].mean(), pr[pr["period"] == per]["tot"].mean(), pr[pr["period"] == per]["g0930"].mean())
               for per in ("DISC", "CONF")}
    # ---- cells
    dims = [("ALL", None), ("sess", "sess"), ("ldir", "ldir"), ("ptype", "ptype"), ("tbin", "tbin"), ("mbin", "mbin")]
    cells = []
    pool = TR[TR["entry"] & (TR["primary"] | (TR["ptype"] == "competitor"))]
    for exitn in ("0930", "0935"):
        for dn, col in dims:
            levels = ["ALL"] if col is None else sorted(pool[col].dropna().unique())
            for lv in levels:
                if col is None:
                    g = pool[pool["primary"]]
                elif col == "ptype":
                    g = pool[pool[col] == lv]
                else:
                    g = pool[pool["primary"] & (pool[col] == lv)]
                rec = dict(exit=exitn, dim=dn, level=lv)
                for per in ("DISC", "CONF"):
                    gg = g[g["period"] == per]
                    sg, sn = stat(gg["g" + exitn], gg["cluster"]), stat(gg["n" + exitn], gg["cluster"])
                    rec.update({f"n_{per}": sn["n"], f"clusters_{per}": sn["days"], f"gross_{per}": sg["mean"], f"net_{per}": sn["mean"],
                                f"t_net_{per}": sn["t"]})
                cells.append(rec)
    CT = pd.DataFrame(cells)
    CT["p_DISC"] = [cs.pnorm_sf(t) if np.isfinite(t) else np.nan for t in CT["t_net_DISC"]]
    CT["testable"] = (CT["n_DISC"] >= 100) & (CT["clusters_DISC"] >= 30) & (CT["net_DISC"] > 0)
    pp = np.where(CT["testable"], CT["p_DISC"], 1.0)
    CT["bh"] = cs.bh_survivors(pp) & CT["testable"].to_numpy()
    CT["established"] = CT["bh"] & (CT["t_net_DISC"] > 2.5) & (CT["net_CONF"] > 0) & (CT["t_net_CONF"] > 1.5)
    CT.to_csv(RES / "afterhours_collateral_cells.csv", index=False)
    # ---- placebo
    PLp = PL[PL["primary"] & PL["entry"]]
    pl = []
    for kind, D in (("real", P0), ("placebo", PLp)):
        for grp, g0 in (("all", D), ("AH", D[D["sess"] == "AH"]), ("PM", D[D["sess"] == "PM"])):
            for per in ("DISC", "CONF"):
                g = g0[g0["period"] == per]
                s = stat(g["g0930"], g["cluster"])
                pl.append(dict(kind=kind, trigger=grp, period=per, n=s["n"], clusters=s["days"], gross_bps=s["mean"], t=s["t"]))
    PLT = pd.DataFrame(pl)
    PLT.to_csv(RES / "afterhours_collateral_placebo.csv", index=False)
    # ---- portfolio (CONF)
    cf = P0[(P0["period"] == "CONF") & P0["n0930"].notna()].copy()
    cf["rk"] = cf["lmove"]
    sel = cf.sort_values(["cluster", "lmove", "corr"], ascending=[True, False, False]).groupby("cluster").head(10)
    daily = sel.groupby("cluster")["n0930"].sum() / 10 / 1e4
    sess = pd.to_datetime(pd.Series(dates))
    sess = sess[(sess >= SPLIT) & (sess <= pd.Timestamp(TR["date"].max()))]
    pnl = pd.Series(0.0, index=[str(x.date()) for x in sess])
    pnl.loc[daily.index.intersection(pnl.index)] = daily.loc[daily.index.intersection(pnl.index)]
    eq = (1 + pnl).cumprod()
    dd = (eq / eq.cummax() - 1).min()
    sd = pnl.std(ddof=1)
    port = dict(sessions=len(pnl), active_days=int((pnl != 0).sum()), names_per_active_day=sel.groupby("cluster").size().mean(),
                ann_arith=pnl.mean() * 252, ann_compound=eq.iloc[-1] ** (252 / len(pnl)) - 1, sharpe=pnl.mean() / sd * math.sqrt(252) if sd > 0 else np.nan,
                max_dd=dd, worst_day=pnl.min(), best_day=pnl.max())
    pd.DataFrame([port]).to_csv(RES / "afterhours_collateral_portfolio.csv", index=False)
    # ---- practicalities
    prac = {}
    prac["trigger share AH / PM"] = f"{(EV['sess'] == 'AH').mean():.2f} / {(EV['sess'] == 'PM').mean():.2f}"
    for s in ("AH", "PM"):
        g = EV[EV["sess"] == s]
        q = g["tny_h"].quantile([0.25, 0.5, 0.75])
        hh = lambda x: f"{int(x):02d}:{int(round((x % 1) * 60)) % 60:02d}"  # noqa: E731
        mad = pd.to_datetime(g["tmad"].str[:19]).dt.hour + pd.to_datetime(g["tmad"].str[:19]).dt.minute / 60
        qm = mad.quantile([0.25, 0.5, 0.75])
        prac[f"T clock {s} NY (q25/median/q75)"] = " / ".join(hh(x) for x in q) + f"; Madrid {' / '.join(hh(x) for x in qm)}"
    prac["share of primary peer rows that traded 2-30m after T (entry found)"] = f"{prim['entry'].mean():.3f}"
    prac["  ... by trigger session AH / PM"] = f"{prim[prim['sess'] == 'AH']['entry'].mean():.3f} / {prim[prim['sess'] == 'PM']['entry'].mean():.3f}"
    prac["  ... corr peers / link peers"] = (f"{prim[prim['ptype'].str.startswith('corr')]['entry'].mean():.3f} / "
                                              f"{prim[~prim['ptype'].str.startswith('corr')]['entry'].mean():.3f}")
    prac["median $ volume of a peer in the 30 min after T, all primary peers"] = f"{prim['dv30'].median():,.0f}"
    prac["median $ volume 30 min after T, peers with an entry"] = f"{ent['dv30'].median():,.0f}"
    prac["share of entries with >= $5k / >= $50k traded in the 30 min"] = f"{(ent['dv30'] >= 5e3).mean():.2f} / {(ent['dv30'] >= 5e4).mean():.2f}"
    prac["median 1-min bars traded in the 30 min after T (entries)"] = f"{ent['nb30'].median():.0f}"
    EVe = EV[EV["eid"].isin(ent["eid"].unique())].copy()
    EVe["m"] = EVe["date"].dt.to_period("M")
    prac["events with >=1 entry per month, all / CONF"] = (f"{len(EVe) / EVe['m'].nunique():.1f} / "
                                                          f"{len(EVe[EVe['period'] == 'CONF']) / max(EVe[EVe['period'] == 'CONF']['m'].nunique(), 1):.1f}")
    prac["entries per event with an entry (mean)"] = f"{len(ent) / max(ev_ent, 1):.1f}"
    # ---- text
    W("# After-hours collateral study: can the leader->peer transfer be captured in extended hours?\n")
    W("Generated by `scripts/afterhours_collateral_study.py` (design, parameters and cost model in its docstring, fixed before any return was "
      "computed). Extras are labelled EXPLORATORY. Prices: Alpaca SIP 1-minute bars (adjustment=split, extended hours included), abnormal vs SPY.\n")
    W("## Data availability\n")
    W("- The bars endpoint returned extended-hours bars (pre-market 04:00 and after-hours to 20:00) for all years tested, including 2021; the 16:00 "
      "bar contains the closing cross, so the reference close is the 15:59 bar. Peers that do not trade are simply missing bars.")
    W(f"- Historical SIP quotes for extended hours: {'AVAILABLE; ' + str(nvalid) + ' of ' + str(len(QS)) + ' sampled entry minutes gave a valid spread' if quotes_ok else 'NOT sufficiently available -> 3 x the 09:31 spread assumed'}.\n")
    W("## Funnel\n")
    for k, v in funp.items():
        W(f"- {k}: {v}")
    for k, v in fun.items():
        W(f"- {k}: {v}")
    if st:
        W(f"- dropped events: no cached bars {st['nofile']}, no reference close {st['noref']}, no trigger {st['notrig']}")
    W("\n## Time profile of the transfer (primary-rule peers; mean SPY-abnormal move from the 15:59 close, signed by the leader's direction, bps)\n")
    W("`fraction` = mean move at the checkpoint / mean total close-to-09:30-open move over the same rows. Peers that do not trade keep their last price.\n")
    W(md_table(PF.assign(mean_bps=PF["mean_bps"].round(1), total_bps=PF["total_bps"].round(1), fraction=PF["fraction"].round(3))))
    W("\n## Headline: primary rule (all non-competitor peers, enter 2-30 min after T in extended hours, exit at the open), bps\n")
    W(f"Already priced before entry (mean abnormal move 15:59 -> entry, signed): DISC {fmt(already['DISC'][0])}, CONF {fmt(already['CONF'][0])}; "
      f"total 15:59 -> 09:30 open: DISC {fmt(already['DISC'][1])}, CONF {fmt(already['CONF'][1])}; captured gross entry -> 09:30: "
      f"DISC {fmt(already['DISC'][2])}, CONF {fmt(already['CONF'][2])} (entries with exit bar).\n")
    if quotes_ok:
        W("Measured entry-minute quoted spreads (Alpaca quotes, bps of mid, time-weighted over the entry minute):\n")
        W(md_table(qtab.assign(mean=qtab["mean"].round(1), median=qtab["median"].round(1))))
        W("")
    W(md_table(HD[["group", "exit", "n_DISC", "gross_DISC", "cost_DISC", "net_DISC", "t_net_DISC", "n_CONF", "gross_CONF", "cost_CONF", "net_CONF",
                   "t_net_CONF"]].round(2)))
    W("\n## Cells (count: %d; testable in DISC: %d; BH 10%% survivors: %d; established: %d)\n" % (len(CT), int(CT["testable"].sum()), int(CT["bh"].sum()),
                                                                                              int(CT["established"].sum())))
    W(md_table(CT[CT["testable"] | CT["bh"]].sort_values("t_net_DISC", ascending=False).head(25)[
        ["exit", "dim", "level", "n_DISC", "gross_DISC", "net_DISC", "t_net_DISC", "bh", "n_CONF", "net_CONF", "t_net_CONF", "established"]].round(2)))
    W("\nAll cells are in results/afterhours_collateral_cells.csv.\n")
    W("## Placebo (same peers, same clock time, leader's previous quiet day; signed by the real direction; gross bps, exit 09:30)\n")
    W(md_table(PLT.round(2)))
    W("\n## Portfolio illustration (CONF only, primary rule, exit 09:30, <=10 names/day at 1/10 capital each, net of costs)\n")
    W(md_table(pd.DataFrame([port]).round(4)))
    W("\n## Practicalities\n")
    for k, v in prac.items():
        W(f"- {k}: {v}")
    W("\n## Caveats\n")
    W("- Only currently listed tickers (survivorship); 8-K acceptance time is not the press-release time (trigger searches from acceptance - 30 min).\n"
      "- Extended-hours prints can be odd lots or stale; fills are assumed at bar opens and ignore that the displayed size can be tiny; a limit "
      "order may not fill. Entry spread = measured quoted spread at the entry minute; the mean is outlier-sensitive (medians in the quote table).\n"
      "- The confirmation period was already seen in other studies of this project; many European retail brokers restrict extended-hours "
      "trading or allow limit orders only. Borrow for shorts is assumed (flat 5 bps). The leader's 09:30 gap sign can differ from the trigger direction.\n")
    (RES / "afterhours_collateral.md").write_text("\n".join(L) + "\n")
    log("report written")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["all", "prep", "bars", "trades", "quotes", "report"])
    a = ap.parse_args()
    st = {"prep": stage_prep, "bars": stage_bars, "trades": stage_trades, "quotes": stage_quotes, "report": stage_report}
    for s in ["prep", "bars", "trades", "quotes", "report"] if a.stage == "all" else [a.stage]:
        st[s]()


if __name__ == "__main__":
    main()
