#!/usr/bin/env python
"""Adversarial audit of the after-hours collateral study + ONE pre-specified refinement (R1 / R2).

    .venv/bin/python scripts/afterhours_audit.py --stage all      # cands -> fetch -> clean -> cfetch -> analyze
Only Alpaca market-data GET requests (quotes, trades, bars) via nes.get_json (credentials via nes.load_creds, never printed).
No sec.gov.  Throttle 120 requests/min, every response cached under data/afterhours/quotes_audit/, resumable.
Reads (never writes) data/afterhours/* and results/afterhours_collateral_* of scripts/afterhours_collateral_study.py.
Outputs: results/afterhours_audit.md, results/afterhours_audit_*.csv.

PRE-SPECIFIED REFINEMENT (given by the user; chosen AFTER seeing the first study -> NO untouched hold-out)
 R1: after-hours triggers only (T in 16:00-20:00 NY); primary-rule peers with 20-day dollar volume >= $100M; entry at the FIRST
     quote with timestamp in [T+2m, T+30m] (Alpaca SIP NBBO); buy at the ASK (leader up) / sell at the BID (leader down); skipped if
     that quote is not two-sided (bid or ask <= 0, or crossed) or its spread > 60 bps of mid; exit at the 09:30 opening AUCTION price
     (official-open print of the primary market, see auction()) minus 4 bps slippage + 1 bp fee; shorts pay 5 bps more;
     SPY-abnormal (SPY NBBO mid in force at the entry quote time -> SPY 09:30 open), signed by the leader direction.
 R2: same candidates and skip rule; passive limit at the MIDPOINT of that quote; filled only if a strictly later 1-minute bar
     (start >= next minute boundary after the quote, start < quote + 15 min; raw SIP bars) trades at or through the limit
     (low <= mid for buys, high >= mid for sells); unfilled dropped (their mid->auction return is reported).  Costs as R1.
 Split DISC < 2024-01-01 <= CONF (by event date); t clustered by event date.
 BAR: net t > 3.0 in DISC AND net > 0 with t > 2.0 in CONF AND net > 0 in >= 4 of the 6 years 2021-2026.
 Portfolio: each event day <= 10 names (leader |move| at T, then corr), 1/10 capital each, no leverage, overnight; long-only too.
AUDIT FIX (not a variant): the original event set is selected on the leader's NEXT-OPEN |gap| >= 5% (unknown at T).  'clean' adds
 every other leader-day passing the same filters (>= $200M/day, prior close >= 10, pre-open 8-K) with |gap| < 5%, using the identical
 trigger; peers already assigned that day to an original event stay there; among new events a shared peer goes to the largest
 |move at T|.  R1/R2 are reported on the original set (as specified) and on original+clean (look-ahead free w.r.t. the gap).
"""
import argparse
import gzip
import json
import math
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import afterhours_collateral_study as ahs  # noqa: E402

cs, nes, gns = ahs.cs, ahs.nes, ahs.gns
ROOT, RES, log = ahs.ROOT, ahs.RES, ahs.log
AD = ahs.AD
QA = AD / "quotes_audit"
MIN, NY, SPLIT = ahs.MIN, ahs.NY, ahs.SPLIT
SEC = 10 ** 9
RATE = 120
SEED = 7
MAXSP = 60.0
SLIP, FEE, BORROW = 4.0, 1.0, 5.0
DV_MIN = 100e6
BASE = "https://data.alpaca.markets/v2/stocks/"


def qd(n):
    d = QA / n
    d.mkdir(parents=True, exist_ok=True)
    return d


def rfcn(ns):
    ts = pd.Timestamp(int(ns), tz="UTC")
    return ts.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ts.microsecond:06d}Z"


def tns(strs):
    if not len(strs):
        return np.zeros(0, np.int64)
    return np.array([s.rstrip("Z") for s in strs], dtype="datetime64[ns]").astype(np.int64)


def jload(p):
    with gzip.open(p, "rt") as f:
        return json.load(f)


def jsave(p, obj):
    tmp = p.with_suffix(".tmp")
    with gzip.open(tmp, "wt") as f:
        json.dump(obj, f)
    tmp.replace(p)


def run(jobs, fn, label, threads=4):
    nes.LIM = nes.Limiter(RATE)
    log(f"{label}: {len(jobs)} jobs")
    out = []
    with ThreadPoolExecutor(threads) as ex:
        for i, r in enumerate(ex.map(fn, jobs)):
            out.append(r)
            if (i + 1) % 250 == 0:
                log(f"{label} {i + 1}/{len(jobs)}")
    return out


# ------------------------------------------------------------------ fetchers (all cached)
def quotes(sym, t0, t1, limit=1000):
    """one page of quotes in [t0, t1), asc. -> dict t, bp, bs, ap, as (lists) + trunc flag."""
    p = qd("q") / f"{sym}_{t0}_{limit}.json.gz"
    if p.exists():
        return jload(p)
    url = BASE + urllib.parse.quote(sym) + "/quotes?" + urllib.parse.urlencode(
        {"start": rfcn(t0), "end": rfcn(t1), "limit": limit, "feed": "sip"})
    try:
        d = nes.get_json(url)
    except nes.ApiError as err:
        out = dict(err=err.code, t=[], bp=[], bs=[], ap=[], az=[], trunc=False)
        if err.code != -1:
            jsave(p, out)
        return out
    qs = d.get("quotes") or []
    out = dict(t=tns([q["t"] for q in qs]).tolist(), bp=[q.get("bp", 0) for q in qs], bs=[q.get("bs", 0) for q in qs],
               ap=[q.get("ap", 0) for q in qs], az=[q.get("as", 0) for q in qs], trunc=bool(d.get("next_page_token")))
    jsave(p, out)
    return out


def inforce(sym, t):
    """NBBO in force at t: last quote update in (t - 6h, t]."""
    p = qd("qi") / f"{sym}_{t}.json.gz"
    if p.exists():
        return jload(p)
    url = BASE + urllib.parse.quote(sym) + "/quotes?" + urllib.parse.urlencode(
        {"start": rfcn(t - 6 * 3600 * SEC), "end": rfcn(t), "limit": 1, "feed": "sip", "sort": "desc"})
    try:
        d = nes.get_json(url)
    except nes.ApiError as err:
        out = dict(err=err.code)
        if err.code != -1:
            jsave(p, out)
        return out
    qs = d.get("quotes") or []
    out = dict(t=int(tns([qs[0]["t"]])[0]), bp=qs[0].get("bp", 0), bs=qs[0].get("bs", 0), ap=qs[0].get("ap", 0), az=qs[0].get("as", 0)) if qs else {}
    jsave(p, out)
    return out


LOTCUT = pd.Timestamp("2025-11-03", tz=NY).value  # Alpaca SIP sizes: round lots before, shares from this date (checked)


def entry_quote(sym, t0, T, literal=False):
    """R1 entry quote: NBBO in force at T+2m (primary); else / if literal: first quote update in [T+2m, T+30m].
    -> dict(qt, bp, ap, bs, az, mode) or dict(why=...)."""
    if not literal:
        qi = inforce(sym, t0)
        if qi.get("t") is not None:
            return dict(qt=t0, qage=(t0 - qi["t"]) / SEC, bp=qi["bp"], ap=qi["ap"], bs=qi["bs"], az=qi["az"], mode="in-force")
    q = quotes(sym, t0, t0 + 30 * MIN)
    if q.get("err") is not None or not len(q["t"]) or int(q["t"][0]) > T + 30 * MIN:
        return dict(why="no quote in [T+2m,T+30m]")
    return dict(qt=int(q["t"][0]), qage=0.0, bp=q["bp"][0], ap=q["ap"][0], bs=q["bs"][0], az=q["az"][0], mode="first update")


def quote_ok(e):
    if "why" in e:
        return e["why"]
    bp, ap = e["bp"], e["ap"]
    if not (bp > 0 and ap > 0 and ap >= bp):
        return "not two-sided"
    if (ap - bp) / ((ap + bp) / 2) * 1e4 > MAXSP:
        return "spread > 60bps"
    return "ok"


def bars(syms, s, e, adj, path, tf="1Min"):
    if path.exists():
        return pd.read_csv(path)
    q = {"symbols": ",".join(syms), "timeframe": tf, "start": rfcn(s) if tf == "1Min" else s, "end": rfcn(e) if tf == "1Min" else e,
         "limit": 10000, "adjustment": adj, "feed": "sip"}
    rows, tok = [], None
    while True:
        qq = dict(q, **({"page_token": tok} if tok else {}))
        try:
            d = nes.get_json(BASE + "bars?" + urllib.parse.urlencode(qq))
        except nes.ApiError as err:
            if len(syms) > 1 and err.code in (400, 422):
                parts = [bars([x], s, e, adj, path.with_name(path.name + f".{x}.csv.gz"), tf) for x in syms]
                df = pd.concat(parts) if parts else pd.DataFrame()
                df.to_csv(path, index=False, compression="gzip")
                return df
            if err.code == -1:
                raise
            break
        for sy, bs in (d.get("bars") or {}).items():
            for y in bs:
                rows.append((sy, y["t"], y["o"], y["h"], y["l"], y["c"], y["v"]))
        tok = d.get("next_page_token")
        if not tok:
            break
    df = pd.DataFrame(rows, columns=["sym", "t", "o", "h", "l", "c", "v"])
    if tf == "1Min" and len(df):
        df["t"] = tns(df["t"].tolist())
    tmp = path.with_suffix(".tmp")
    df.to_csv(tmp, index=False, compression="gzip")
    tmp.replace(path)
    return df


def auction(sym, so):
    """official opening print: largest-size trade with condition 'Q' (market-center official open) in [so, so+15m) (<= 3 pages);
    else largest 'O' (opening print).  Also the first trade (any) and first non-odd-lot trade."""
    p = qd("auc") / f"{sym}_{so}.json.gz"
    if p.exists():
        return jload(p)
    q = {"start": rfcn(so), "end": rfcn(so + 15 * MIN), "limit": 10000, "feed": "sip"}
    best, bestO, first, first_rl, tok, pages = None, None, None, None, None, 0
    try:
        while pages < 3:
            qq = dict(q, **({"page_token": tok} if tok else {}))
            d = nes.get_json(BASE + urllib.parse.quote(sym) + "/trades?" + urllib.parse.urlencode(qq))
            pages += 1
            for t in d.get("trades") or []:
                c = t.get("c") or []
                if first is None:
                    first = t
                if first_rl is None and "I" not in c:
                    first_rl = t
                if "Q" in c and (best is None or t["s"] > best["s"]):
                    best = t
                if "O" in c and (bestO is None or t["s"] > bestO["s"]):
                    bestO = t
            tok = d.get("next_page_token")
            if not tok or (best is not None and best["s"] >= 100):
                break
    except nes.ApiError as err:
        out = dict(err=err.code)
        if err.code != -1:
            jsave(p, out)
        return out
    a = best if best is not None and best["s"] >= 100 else (bestO or best)
    out = dict(px=a["p"] if a else None, sz=a["s"] if a else None, x=a["x"] if a else None, c=a.get("c") if a else None,
               t=a["t"] if a else None, first=first["p"] if first else None, first_rl=first_rl["p"] if first_rl else None, pages=pages)
    jsave(p, out)
    return out


# ------------------------------------------------------------------ shared loaders
def sessions():
    S = pd.read_csv(AD / "sessions.csv.gz")
    return S["so"].to_numpy(np.int64), S["sc"].to_numpy(np.int64), pd.to_datetime(S["date"]).to_numpy()


def orig_tables():
    EV = pd.read_csv(AD / "events_trig.csv.gz", parse_dates=["date"])
    TR = pd.read_csv(AD / "trades_real.csv.gz", parse_dates=["date"])
    E = pd.read_csv(AD / "events.csv.gz", parse_dates=["date"])
    EV = EV.merge(E[["eid", "i", "j", "acc", "dv20"]], on="eid")
    return EV, TR


def r1_cands(EV, TR):
    ev = EV[(EV["sess"] == "AH")].copy()
    ev["hny"] = pd.to_datetime(ev["tny"].str[:19]).dt.hour
    ev = ev[ev["hny"].between(16, 20)]
    C = TR[TR["primary"] & (TR["dv20_p"] >= DV_MIN) & TR["eid"].isin(ev["eid"])].copy()
    C = C.merge(ev[["eid", "T", "leader", "acc", "dv20", "tny"]].rename(columns={"dv20": "dv20_l"}), on="eid")
    C["t0"] = C["T"].astype(np.int64) + 2 * MIN
    return C.rename(columns={"p_T+2m": "p_T2"})


# ------------------------------------------------------------------ stage: original-set downloads
def stage_fetch():
    EV, TR = orig_tables()
    so, sc, dates = sessions()
    C = r1_cands(EV, TR)
    log(f"R1 candidates (original set): {len(C)} rows, {C['eid'].nunique()} events")
    # A2 entries: all AH entries + seeded sample of 1000 PM entries
    P0 = TR[TR["primary"] & TR["entry"] & TR["g0930"].notna()].copy()
    ah = P0[P0["sess"] == "AH"]
    pm = P0[P0["sess"] == "PM"]
    pm = pm.iloc[np.sort(np.random.default_rng(SEED).choice(len(pm), min(1000, len(pm)), replace=False))]
    A2 = pd.concat([ah, pm])
    A2 = A2.assign(entry_t=A2["entry_t"].astype(np.int64))
    qd("")
    A2[["eid", "psym", "entry_t"]].to_csv(QA / "a2_rows.csv", index=False)
    jobs = {(s, int(t)) for s, t in zip(C["psym"], C["t0"])}
    jobs |= {(s, int(t)) for s, t in zip(A2["psym"], A2["entry_t"])}
    jobs = sorted(jobs)
    run(jobs, lambda x: inforce(x[0], x[1]), "in-force quotes")
    jr1 = sorted({(s, int(t)) for s, t in zip(C["psym"], C["t0"])})  # asc pages only for R1 candidates (fallback + literal variant)
    run(jr1, lambda x: quotes(x[0], x[1], x[1] + 30 * MIN), "peer quotes")
    fetch_hl_auc(C, so, "", set(A2["psym"]))


def passing(C):
    """rows whose first quote in [T+2m, T+30m] is two-sided with spread <= 60 bps (only these need SPY/bars/auction)."""
    keep = []
    for r in C.itertuples():
        keep.append(any(quote_ok(entry_quote(r.psym, int(r.t0), int(r.T), lit)) == "ok" for lit in (False, True)))
    return C[np.array(keep, bool)]


def fetch_hl_auc(C, so, tag="", extra_syms=()):
    C = passing(C)
    log(f"{tag or 'orig'}: {len(C)} candidates pass the quote/spread check")
    ts = sorted(set(int(t) for t in C["t0"]))
    run(ts, lambda t: quotes("SPY", t, t + 30 * MIN, 10000), "SPY quotes")
    # raw 1-min bars with high/low for R2 fills
    jobs = []
    for eid, g in C.groupby("eid"):
        t0 = int(g["t0"].iloc[0])
        jobs.append((sorted(set(g["psym"])), t0, t0 + 47 * MIN, qd("hl") / f"{tag}E{eid}.csv.gz"))
    run(jobs, lambda x: bars(x[0], x[1], x[2], "raw", x[3]), "hl bars")
    # auctions for every candidate (sym, exit session)
    aj = sorted({(s, int(so[j])) for s, j in zip(C["psym"], C["j"])})
    aj += sorted({("SPY", int(so[j])) for j in C["j"]})
    run(aj, lambda x: auction(x[0], x[1]), "auction trades")
    # daily bars raw + split for split detection and close checks
    syms = sorted(set(C["psym"]) | set(extra_syms))
    chunks = [syms[k:k + 25] for k in range(0, len(syms), 25)]
    jobs = []
    for adj in ("raw", "split"):
        for k, ch in enumerate(chunks):
            name = f"{tag}D2_{adj}_{k}_{len(ch)}_{ch[0]}_{ch[-1]}.csv.gz"
            jobs.append((ch, "2020-12-01", "2026-12-04", adj, qd("daily") / name))
    run(jobs, lambda x: bars(x[0], x[1], x[2], x[3], x[4], "1Day"), "daily bars", threads=2)


# ------------------------------------------------------------------ stage: clean universe (no next-open gap filter)
def stage_clean():
    P = cs.load_panel_arrays()
    cal, si, syms, O, dv20, prevC, G, news, F, inwin = (P[k] for k in ("cal", "si", "syms", "O", "dv20", "prevC", "G", "news", "F", "inwin"))
    so, sc = cal.so, cal.sc
    d = pd.to_datetime(pd.Series(cal.sdates))
    yr = (d >= ahs.START).to_numpy()
    fin = np.isfinite(O) & np.isfinite(G) & inwin[None, :] & yr[None, :]
    fin[P["sp"]] = False
    b = fin & (dv20 >= cs.LEAD_DV) & (prevC >= cs.LEAD_PX) & news & (np.abs(G) < cs.LEAD_GAP)
    li, lj = np.nonzero(b)
    N = pd.DataFrame({"i": li, "j": lj, "sym": syms[li], "G": G[li, lj], "dv20": dv20[li, lj]})
    Fn = F[F["jnews"] >= 0].groupby(["i", "jnews"])["ts"].min()
    N["acc"] = [int(Fn.get((i, j), -1)) for i, j in zip(N["i"], N["j"])]
    N = N[N["acc"] > 0]
    N["ah_end"] = [pd.Timestamp(f"{pd.Timestamp(cal.sdates[j - 1]).date()} 20:00", tz=NY).value for j in N["j"]]
    fun = {"clean: leader-days with 8-K, filters, |gap|<5%, 2021+": int(b.sum()), "  with acceptance time": len(N)}
    N = N[N["acc"] - 30 * MIN < N["ah_end"]]
    fun["  acceptance - 30m before 20:00 of prior day (AH trigger possible)"] = len(N)
    # leader bars per date (after-hours only), split-adjusted like the original
    jobs = []
    for j, g in N.groupby("j"):
        s = int(sc[j - 1]) - 10 * MIN
        e = int(g["ah_end"].iloc[0]) + MIN
        jobs.append((["SPY"] + sorted(set(g["sym"])), s, e, "split", qd("lbars") / f"D_{j}.csv.gz"))
    run(jobs, lambda x: bars(x[0], x[1], x[2], x[3], x[4]), "clean leader bars")
    trig = []
    for j, g in N.groupby("j"):
        B = arrs(pd.read_csv(qd("lbars") / f"D_{j}.csv.gz"))
        S = B.get("SPY")
        if S is None:
            continue
        c0 = int(sc[j - 1])
        refS = ahs.ref_close(S, c0)
        for r in g.itertuples():
            L = B.get(r.sym)
            if L is None:
                continue
            refL = ahs.ref_close(L, c0)
            if not (np.isfinite(refL) and np.isfinite(refS)):
                continue
            tr = ahs.find_trigger(L, S, refL, refS, c0, int(so[j]), int(r.acc))
            if tr is None:
                continue
            T, mv = tr
            tny = pd.Timestamp(T, tz="UTC").tz_convert(NY)
            if tny.date() == pd.Timestamp(cal.sdates[j]).date() or tny.hour < 16:
                continue
            trig.append(dict(i=r.i, j=j, sym=r.sym, G=r.G, dv20=r.dv20, acc=r.acc, T=T, d=1.0 if mv > 0 else -1.0, lmove=mv, tny=str(tny)))
    NT = pd.DataFrame(trig)
    fun["  with an after-hours trigger (16:00-20:00, >=4% abnormal)"] = len(NT)
    # peers (same construction as the original: corr>=0.45 of collateral top-10 + links)
    PR = cs.Peers(P)
    L = pd.read_csv(cs.CD / "links_llm.csv")
    L = L[L["strength"] >= 2]
    rows = []
    for k, e in enumerate(NT.itertuples()):
        year = pd.Timestamp(cal.sdates[e.j]).year
        pr = {}
        for p, rho, beta, n in PR.corr_peers(e.i, e.j):
            if rho >= ahs.PEER_CORR:
                pr[int(p)] = dict(corr=float(rho), relation=None)
        lk = L[(L["leader"] == e.sym) & (L["since_year"] <= year) & L["linked"].isin(si)].copy()
        lk["rp"] = lk["relation"].map(ahs.RELP)
        for x in lk.sort_values("rp").drop_duplicates("linked").itertuples():
            pi = si[x.linked]
            if pi == e.i:
                continue
            pr.setdefault(pi, dict(corr=np.nan, relation=None))["relation"] = x.relation
        for pi, v in pr.items():
            rows.append(dict(ceid=k, pi=pi, j=e.j, corr=v["corr"], relation=v["relation"], amove=abs(e.lmove)))
    R = pd.DataFrame(rows)
    pj, pi = R["j"].to_numpy(), R["pi"].to_numpy()
    R = R[np.isfinite(O[pi, pj]) & (prevC[pi, pj] >= 5)]
    # peers already used by an original event that day stay there
    R0 = pd.read_csv(AD / "peers.csv.gz")
    used = set(zip(R0["j"], R0["pi"]))
    R = R[[(a, b) not in used for a, b in zip(R["j"], R["pi"])]]
    R = R.sort_values(["j", "pi", "amove"], ascending=[True, True, False]).drop_duplicates(["j", "pi"])
    fts = {i: np.sort(g["ts"].to_numpy(np.int64)) for i, g in F.groupby("i")}

    def has8k(i, lo, hi):
        a = fts.get(i)
        return bool(a is not None and np.searchsorted(a, hi, "left") > np.searchsorted(a, lo, "left"))

    R["own8k"] = [has8k(p, sc[j - 1], so[j]) for p, j in zip(R["pi"], R["j"])]
    R = R[~R["own8k"]].copy()
    R["psym"] = syms[R["pi"].to_numpy()]
    R["dv20_p"] = dv20[R["pi"].to_numpy(), R["j"].to_numpy()]
    rel = R["relation"].fillna("")
    cr = R["corr"].fillna(-1)
    R["ptype"] = np.where(rel.isin(["supplier", "customer", "ecosystem"]), rel,
                          np.where(cr >= 0.6, "corr>=0.60", np.where(cr >= ahs.PEER_CORR, "corr 0.45-0.60", "competitor")))
    R["primary"] = R["ptype"] != "competitor"
    fun["  clean peer rows (no own 8-K, not used by an original event)"] = len(R)
    fun["    primary"] = int(R["primary"].sum())
    NT["ceid"] = np.arange(len(NT))
    NT["date"] = [pd.Timestamp(cal.sdates[j]) for j in NT["j"]]
    NT.to_csv(QA / "clean_events.csv.gz", index=False)
    R.to_csv(QA / "clean_peers.csv.gz", index=False)
    (QA / "clean_funnel.json").write_text(json.dumps(fun, indent=1))
    for k, v in fun.items():
        log(k, v)
    # full window bars for leader + peers (split-adjusted, like the original) -> original-method gross
    jobs = []
    for e in NT.itertuples():
        ps = sorted(set(R.loc[R["ceid"] == e.ceid, "psym"]))
        if not ps:
            continue
        s, t = int(sc[e.j - 1]) - 10 * MIN, int(so[e.j]) + 10 * MIN
        jobs.append((list(dict.fromkeys(["SPY", e.sym] + ps)), s, t, "split", qd("cbars") / f"C_{e.ceid}.csv.gz"))
    run(jobs, lambda x: bars(x[0], x[1], x[2], x[3], x[4]), "clean event bars")


def arrs(df):
    out = {}
    for s, g in df.groupby("sym"):
        g = g.sort_values("t").drop_duplicates("t")
        a = ahs.Arr(g["t"].to_numpy(np.int64), g["o"].to_numpy(float), g["c"].to_numpy(float), g["v"].to_numpy(float))
        if "h" in g:
            a.h, a.l = g["h"].to_numpy(float), g["l"].to_numpy(float)
        out[s] = a
    return out


def clean_trades():
    so, sc, dates = sessions()
    NT = pd.read_csv(QA / "clean_events.csv.gz", parse_dates=["date"])
    R = pd.read_csv(QA / "clean_peers.csv.gz", keep_default_na=False, na_values=[""])
    R["primary"] = R["primary"].astype(str) == "True"
    R["eid"] = -1 - R["ceid"]
    R["date"] = pd.to_datetime(np.array([dates[j] for j in R["j"]]))
    R["period"] = np.where(R["date"].to_numpy() < np.datetime64(SPLIT), "DISC", "CONF")
    out = []
    for e in NT.itertuples():
        p = qd("cbars") / f"C_{e.ceid}.csv.gz"
        if not p.exists():
            continue
        B = arrs(pd.read_csv(p))
        pe = R[R["ceid"] == e.ceid]
        for r in ahs.peer_rows(B, pe, int(e["T"]), e.d, int(sc[e.j - 1]), int(so[e.j]), e.date, pd.Timestamp(dates[e.j - 1]), "clean", True):
            r.update(sess="AH", lmove=abs(e.lmove), cluster=str(e.date.date()))
            out.append(r)
    TC = pd.DataFrame(out)
    EVc = NT.assign(eid=-1 - NT["ceid"], leader=NT["sym"], sess="AH", period=np.where(NT["date"] < SPLIT, "DISC", "CONF"))
    return EVc, TC


def stage_cfetch():
    so, sc, dates = sessions()
    EVc, TC = clean_trades()
    TC.to_csv(QA / "clean_trades.csv.gz", index=False)
    EVc.to_csv(QA / "clean_events_trig.csv.gz", index=False)
    C = r1_cands(EVc.assign(acc=EVc["acc"], dv20=EVc["dv20"]), TC)
    log(f"clean R1 candidates: {len(C)} rows, {C['eid'].nunique()} events")
    jobs = sorted({(s, int(t)) for s, t in zip(C["psym"], C["t0"])})
    run(jobs, lambda x: inforce(x[0], x[1]), "clean in-force quotes")
    run(jobs, lambda x: quotes(x[0], x[1], x[1] + 30 * MIN), "clean peer quotes")
    ts = sorted(set(int(t) for t in C["t0"]))
    run(ts, lambda t: quotes("SPY", t, t + 30 * MIN, 10000), "clean SPY quotes")
    fetch_hl_auc(C, so, "c")


# ------------------------------------------------------------------ analysis helpers
def cl_se(x, g):
    x, g = np.asarray(x, float), np.asarray(g)
    m = np.isfinite(x)
    x, g = x[m], g[m]
    n = len(x)
    if n < 3:
        return np.nan, np.nan, 0
    mu = x.mean()
    s = pd.Series(x - mu).groupby(g).sum().to_numpy()
    G = len(s)
    v = (s ** 2).sum() / n ** 2 * G / max(G - 1, 1)
    return mu, math.sqrt(v), G


def st(x, g):
    x = np.asarray(x, float)
    mu, se, G = cl_se(x, g)
    xx = x[np.isfinite(x)]
    return dict(n=len(xx), dates=G, mean=mu, t=mu / se if se and se > 0 else np.nan, med=float(np.median(xx)) if len(xx) else np.nan,
                pos=float((xx > 0).mean()) if len(xx) else np.nan)


def twoway(x, g1, g2):
    x = np.asarray(x, float)
    m = np.isfinite(x)
    x, g1, g2 = x[m], np.asarray(g1)[m], np.asarray(g2)[m]
    n, mu = len(x), x.mean()
    e = x - mu

    def v(g):
        s = pd.Series(e).groupby(g).sum().to_numpy()
        return (s ** 2).sum() / n ** 2
    g12 = pd.Series(g1).astype(str) + "|" + pd.Series(g2).astype(str)
    vv = v(g1) + v(g2) - v(g12.to_numpy())
    viid = (e ** 2).sum() / n ** 2
    return mu, math.sqrt(max(vv, 1e-12)), viid


def mdt(df, nd=1):
    cols = list(df.columns)
    L = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in df.itertuples(index=False):
        L.append("| " + " | ".join(f"{v:.{nd}f}" if isinstance(v, (float, np.floating)) else str(v) for v in r) + " |")
    return "\n".join(L)


def daily_tables(tag=""):
    fr = {"raw": [], "split": []}
    for p in qd("daily").glob(f"{tag}D2_*.csv.gz"):
        if ".csv.gz." in p.name:
            continue
        adj = p.name.split("_")[1]
        df = pd.read_csv(p)
        if len(df):
            fr[adj].append(df)
    out = {}
    for adj in fr:
        df = pd.concat(fr[adj]) if fr[adj] else pd.DataFrame(columns=["sym", "t", "o", "h", "l", "c", "v"])
        df["d"] = pd.to_datetime(df["t"].str[:10])
        out[adj] = df.drop_duplicates(["sym", "d"]).set_index(["sym", "d"])
    return out


def spy_mid(t0, qt):
    sq = quotes("SPY", t0, t0 + 30 * MIN, 10000)
    st_ = np.asarray(sq["t"], np.int64)
    if len(st_) and (qt <= st_[-1] or not sq["trunc"]):
        k = int(np.searchsorted(st_, qt, "right")) - 1
        for kk in list(range(k, -1, -1)) + list(range(k + 1, len(st_))):
            if sq["bp"][kk] > 0 and sq["ap"][kk] >= sq["bp"][kk]:
                return (sq["bp"][kk] + sq["ap"][kk]) / 2
    qi = inforce("SPY", qt)
    if qi.get("t") is not None and qi["bp"] > 0 and qi["ap"] >= qi["bp"]:
        return (qi["bp"] + qi["ap"]) / 2
    return np.nan


def build_r(C, so, sc, dates, D, tag=""):
    """R1/R2 rows for candidate table C (primary = NBBO in force at T+2m; '_lit' = first quote update >= T+2m)."""
    rows = []
    raw, spl = D["raw"], D["split"]
    hlcache = {}
    for r in C.itertuples():
        t0, T, d = int(r.t0), int(r.T), float(r.d)
        rec = dict(eid=r.eid, leader=r.leader, psym=r.psym, date=r.date, period=r.period, cluster=r.cluster, d=d, lmove=r.lmove,
                   corr=r.corr, dv20_p=r.dv20_p, dv20_l=r.dv20_l, T=T, acc=r.acc, traded=bool(r.entry), g0930_bar=r.g0930,
                   pre_bar=getattr(r, "pre", np.nan), p_T2=getattr(r, "p_T2", np.nan), tot=getattr(r, "tot", np.nan))
        E = {lit: entry_quote(r.psym, t0, T, lit) for lit in (False, True)}
        W = {lit: quote_ok(E[lit]) for lit in (False, True)}
        rec["why"], rec["why_lit"] = W[False], W[True]
        e = E[False]
        if "why" not in e:
            rec.update(qt=e["qt"], qage=e["qage"], bp=e["bp"], ap=e["ap"], bs=e["bs"], az=e["az"])
            if W[False] in ("ok", "spread > 60bps"):
                mid = (e["ap"] + e["bp"]) / 2
                mult = 100 if e["qt"] < LOTCUT else 1
                rec.update(mid=mid, spread=(e["ap"] - e["bp"]) / mid * 1e4,
                           touch_usd=(e["az"] * mult * e["ap"]) if d > 0 else (e["bs"] * mult * e["bp"]))
        if "why" not in E[True]:
            rec["qdelay_lit"] = (E[True]["qt"] - t0) / SEC
        if W[False] != "ok" and W[True] != "ok":
            rows.append(rec)
            continue
        a = auction(r.psym, int(so[r.j]))
        ax = a.get("px")
        rec.update(auc=ax, auc_first=a.get("first_rl"), auc_found=ax is not None)
        sa = auction("SPY", int(so[r.j]))
        spx = sa.get("px") or sa.get("first_rl")
        if ax is None:
            ax = a.get("first_rl")
        try:
            f0 = spl.loc[(r.psym, pd.Timestamp(dates[r.j - 1]))]["c"] / raw.loc[(r.psym, pd.Timestamp(dates[r.j - 1]))]["c"]
            f1 = spl.loc[(r.psym, pd.Timestamp(dates[r.j]))]["c"] / raw.loc[(r.psym, pd.Timestamp(dates[r.j]))]["c"]
            split = abs(f0 / f1 - 1) > 1e-4
            rec["fadj"] = f0
        except KeyError:
            split = False
        bad = "no exit/SPY price" if (ax is None or spx is None) else ("split at exit open" if split else None)
        cost = SLIP + FEE + (BORROW if d < 0 else 0)
        for lit, sfx in ((False, ""), (True, "_lit")):
            if W[lit] != "ok":
                continue
            if bad:
                rec["why" + sfx] = bad
                continue
            e = E[lit]
            spym = spy_mid(t0, e["qt"])
            if not np.isfinite(spym):
                rec["why" + sfx] = "no exit/SPY price"
                continue
            mid = (e["ap"] + e["bp"]) / 2
            spyr = spx / spym - 1
            fill = e["ap"] if d > 0 else e["bp"]
            rec["spyr" + sfx] = spyr * 1e4
            rec["gross_mid" + sfx] = d * ((ax / mid - 1) - spyr) * 1e4
            rec["net_r1" + sfx] = d * ((ax / fill - 1) - spyr) * 1e4 - cost
            if not lit:
                if rec.get("auc_first") is not None:
                    rec["gross_mid_firstprint"] = d * ((rec["auc_first"] / mid - 1) - spyr) * 1e4
                key = f"{tag}E{r.eid}"
                if key not in hlcache:
                    p = qd("hl") / f"{key}.csv.gz"
                    hlcache[key] = arrs(pd.read_csv(p)) if p.exists() and p.stat().st_size > 30 else {}
                hb = hlcache[key].get(r.psym)
                filled = False
                qt = e["qt"]
                if hb is not None:
                    nb = -(-qt // MIN) * MIN
                    m = (hb.t >= nb) & (hb.t < qt + 15 * MIN)
                    hit = (hb.l[m] <= mid) if d > 0 else (hb.h[m] >= mid)
                    filled = bool(hit.any())
                    rec["fill_min"] = float((hb.t[m][np.argmax(hit)] - qt) / MIN) if filled else np.nan
                rec["r2_filled"] = filled
                rec["net_r2"] = rec["gross_mid"] - cost if filled else np.nan
        rows.append(rec)
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ analysis
def summarize(X, col, label):
    out = []
    for per in ("DISC", "CONF", "ALL"):
        g = X if per == "ALL" else X[X["period"] == per]
        s = st(g[col], g["cluster"])
        out.append(dict(rule=label, period=per, n=s["n"], dates=s["dates"], mean=s["mean"], t=s["t"], median=s["med"], pos=s["pos"]))
    return out


def rule_table(X, label, netcol):
    rows = []
    for per in ("DISC", "CONF"):
        g = X[X["period"] == per]
        sg, sn = st(g["gross_mid"], g["cluster"]), st(g[netcol], g["cluster"])
        rows.append(dict(rule=label, period=per, n=sn["n"], dates=sn["dates"], gross_mid=sg["mean"], t_gross=sg["t"], net=sn["mean"],
                         t_net=sn["t"], median_net=sn["med"], pos_net=sn["pos"]))
    return rows


def portfolio(X, netcol, sess_dates, longonly=False):
    Y = X[X[netcol].notna()]
    if longonly:
        Y = Y[Y["d"] > 0]
    sel = Y.sort_values(["cluster", "lmove", "corr"], ascending=[True, False, False]).groupby("cluster").head(10)
    daily = sel.groupby("cluster")[netcol].sum() / 10 / 1e4
    cap = sel.groupby("cluster").size() / 10
    pnl = pd.Series(0.0, index=[str(pd.Timestamp(x).date()) for x in sess_dates])
    ix = daily.index.intersection(pnl.index)
    pnl.loc[ix] = daily.loc[ix]
    eq = (1 + pnl).cumprod()
    sd = pnl.std(ddof=1)
    yrs = len(pnl) / 252
    return dict(nights=len(pnl), active=int((pnl != 0).sum()), active_per_year=(pnl != 0).sum() / yrs, ann_arith=pnl.mean() * 252,
                ann_compound=eq.iloc[-1] ** (1 / yrs) - 1, sharpe=pnl.mean() / sd * math.sqrt(252) if sd > 0 else np.nan,
                max_dd=float((eq / eq.cummax() - 1).min()), worst_night=pnl.min(), best_night=pnl.max(),
                cap_active=float(cap.mean()) if len(cap) else np.nan, cap_all=float(cap.sum() / len(pnl)))


def stage_analyze():
    so, sc, dates = sessions()
    EV, TR = orig_tables()
    D = daily_tables("")
    C = r1_cands(EV, TR)
    X = build_r(C, so, sc, dates, D, "")
    X["universe"] = "original"
    Xc = pd.DataFrame()
    if (QA / "clean_trades.csv.gz").exists():
        TC = pd.read_csv(QA / "clean_trades.csv.gz", parse_dates=["date"])
        EVc = pd.read_csv(QA / "clean_events_trig.csv.gz", parse_dates=["date"])
        Dc = daily_tables("c")
        Cc = r1_cands(EVc, TC)
        Xc = build_r(Cc, so, sc, dates, Dc, "c")
        Xc["universe"] = "clean-add"
    XA = pd.concat([X, Xc], ignore_index=True)
    XA["year"] = pd.to_datetime(XA["date"]).dt.year
    XA["dirn"] = np.where(XA["d"] > 0, "long (leader up)", "short (leader down)")
    XA.to_csv(RES / "afterhours_audit_r1r2_trades.csv.gz", index=False, compression="gzip")
    L = []
    W = L.append
    W("# Adversarial audit of the after-hours collateral study + pre-specified refinement R1/R2\n")
    W("Generated by `scripts/afterhours_audit.py` (design in its docstring). Quotes/trades/bars: Alpaca SIP. bps, SPY-abnormal, signed by the "
      "leader's direction. t = mean / SE clustered by event date unless stated.\n")
    # ================= PART A
    W("## Part A - audit\n")
    # A1 look-ahead
    W("### A1. Look-ahead\n")
    W("- Trigger T = END of the first leader 1-min bar whose close is >= 4% (SPY-abnormal) from the 15:59 close; uses only leader/SPY bars "
      "starting <= T-1m (`find_trigger`). OK.\n- Peer entry = open of the first peer bar STARTING >= T+2m (`peer_rows`, searchsorted on T+2m). OK.\n"
      "- Reference = close of the last bar starting before the session close (the 15:59 bar); the 16:00 bar holds the closing cross. OK "
      "(only affects the trigger and 'already priced', not the entry->exit return).")
    P0 = TR[TR["primary"] & TR["entry"] & TR["g0930"].notna()].merge(EV[["eid", "T", "acc", "leader", "dv20"]], on="eid")
    P0["pre_acc"] = P0["T"] < P0["acc"]
    a1 = []
    for k, g in P0.groupby("pre_acc"):
        for per in ("DISC", "CONF"):
            gg = g[g["period"] == per]
            s = st(gg["g0930"], gg["cluster"])
            a1.append(dict(trigger=("T before 8-K acceptance" if k else "T at/after acceptance"), period=per, n=s["n"], gross=s["mean"], t=s["t"]))
    W("- **8-K acceptance window**: trigger search starts at acceptance - 30 min, so T can PRECEDE the filing (the event is selected because a "
      f"filing arrives later). Share of primary entries with T < acceptance: {P0['pre_acc'].mean():.2f}.\n")
    W(mdt(pd.DataFrame(a1), 1))
    W("\n- **Next-open gap filter (MAJOR look-ahead)**: leader events come from data/collateral/events.csv.gz, which requires the leader's "
      "abnormal gap at the NEXT 09:30 open to be >= 5%. At T this is unknown: leaders that spike >= 4% after hours and then fade before the "
      "open are excluded. Fix ('clean'): add all other leader-days passing the same filters with |gap| < 5% and the identical trigger.")
    if len(Xc):
        TC = pd.read_csv(QA / "clean_trades.csv.gz", parse_dates=["date"])
        fun = json.loads((QA / "clean_funnel.json").read_text())
        for k, v in fun.items():
            W(f"  - {k}: {v}")
        orig_ah = P0[P0["sess"] == "AH"]
        cl = TC[TC["primary"] & TC["entry"] & TC["g0930"].notna()]
        a1b = []
        for nm, g in (("original (|gap|>=5%)", orig_ah), ("added (|gap|<5%)", cl), ("original+added", pd.concat([orig_ah, cl]))):
            for per in ("DISC", "CONF"):
                gg = g[g["period"] == per]
                s = st(gg["g0930"], gg["cluster"])
                a1b.append(dict(set=nm, period=per, n=s["n"], events=gg["eid"].nunique(), gross_bar=s["mean"], t=s["t"]))
        W("\nOriginal-method gross (bar open 2-30m after T -> 09:30 bar open), AH triggers, primary peers:\n")
        W(mdt(pd.DataFrame(a1b), 1))
        A1B = pd.DataFrame(a1b)
        A1B.to_csv(RES / "afterhours_audit_lookahead.csv", index=False)
    W("\n- Minor: peers with their own 8-K up to 09:30 are excluded and shared peers go to the largest-|gap| leader (both use post-T info; "
      "small).\n")
    # A2 stale print
    W("### A2. Stale-print check (entry bar open vs contemporaneous NBBO mid)\n")
    A2 = pd.read_csv(QA / "a2_rows.csv")
    A2 = A2.merge(P0.assign(entry_t=P0["entry_t"].astype(np.int64)), on=["eid", "psym", "entry_t"])
    a2 = []
    Dr, Ds = D["raw"], D["split"]
    for r in A2.itertuples():
        et = int(r.entry_t)
        qi = inforce(r.psym, et)
        pq = qd("q") / f"{r.psym}_{et}_1000.json.gz"
        q = jload(pq) if pq.exists() else dict(t=[], bp=[], ap=[], trunc=False)
        t = np.r_[[qi["t"]] if qi.get("t") is not None else [], q["t"]].astype(np.int64)
        bp = np.r_[[qi["bp"]] if qi.get("t") is not None else [], q["bp"]].astype(float)
        ap = np.r_[[qi["ap"]] if qi.get("t") is not None else [], q["ap"]].astype(float)
        ok = (bp > 0) & (ap >= bp) & (t < et + MIN)
        if not ok.any():
            continue
        k = int(np.argmax(ok))
        mid0 = (bp[k] + ap[k]) / 2
        # time-weighted mid over the entry minute (in-force quote at et + updates, when the asc page is cached)
        tt = np.r_[np.maximum(t[ok], et), min(et + MIN, t[-1]) if q["trunc"] else et + MIN]
        w = np.clip(np.diff(tt), 0, None).astype(float)
        mids = (bp[ok] + ap[ok]) / 2
        midw = float((w * mids).sum() / w.sum()) if w.sum() > 0 else mid0
        jd = int(r.j) - (1 if r.sess == "AH" else 0)
        try:
            f = Ds.loc[(r.psym, pd.Timestamp(dates[jd]))]["c"] / Dr.loc[(r.psym, pd.Timestamp(dates[jd]))]["c"]
        except KeyError:
            f = np.nan
        a2.append(dict(eid=r.eid, psym=r.psym, sess=r.sess, period=r.period, cluster=r.cluster, d=r.d, entry_px=r.entry_px, f=f,
                       mid0=mid0 * f, midw=midw * f, sp0=(ap[k] - bp[k]) / mid0 * 1e4, g0930=r.g0930, dv20_p=r.dv20_p,
                       qage=(et - t[k]) / SEC))
    A2 = pd.DataFrame(a2)
    A2 = A2[np.isfinite(A2["f"])]
    # exact recompute: exit unchanged (09:30 bar open), SPY unchanged; only the peer entry price changes
    for c in ("mid0", "midw"):
        A2["dev_" + c] = A2["d"] * (A2["entry_px"] / A2[c] - 1) * 1e4  # >0: bar open already further in leader's direction than mid
        # g_mid - g_bar = d * xo * (1/mid - 1/eo) ; xo/eo = 1 + d*g/1e4 + spyret (spyret small) -> use xo/eo ~ 1 + d*g/1e4
        A2["g_" + c] = A2["g0930"] + A2["d"] * (1 + A2["d"] * A2["g0930"] / 1e4) * (A2["entry_px"] / A2[c] - 1) * 1e4
    A2 = A2[A2["dev_mid0"].abs() < 2000]
    A2.to_csv(RES / "afterhours_audit_stale.csv", index=False)
    a2t = []
    A2["spb"] = pd.cut(A2["sp0"], [-1, 60, 200, 1e9], labels=["<=60", "60-200", ">200"]).astype(str)
    grp = [((s_, per, "all"), g) for (s_, per), g in A2.groupby(["sess", "period"])]
    grp += [((s_, per, b_), g) for (s_, per, b_), g in A2.groupby(["sess", "period", "spb"])]
    for (s_, per, b_), g in grp:
        sb, s0, sw = st(g["g0930"], g["cluster"]), st(g["g_mid0"], g["cluster"]), st(g["g_midw"], g["cluster"])
        a2t.append(dict(trigger=s_, period=per, spread_bps=b_, n=sb["n"], gross_from_bar_open=sb["mean"], t_bar=sb["t"], gross_from_mid=s0["mean"],
                        t_mid=s0["t"], gross_from_minute_avg_mid=sw["mean"], mean_dev_open_vs_mid=g["dev_mid0"].mean(),
                        median_abs_dev=g["dev_mid0"].abs().median(), share_open_outside_spread=float((g["dev_mid0"].abs() > g["sp0"] / 2 + 0.01).mean())))
    A2T = pd.DataFrame(a2t)
    W("Mid = NBBO in force at the entry bar start (exact), and the time-weighted mid over the entry minute (where the quote page was fetched). Exit (09:30 bar open) "
      "and SPY unchanged, so the difference isolates the peer's entry price. dev > 0 means the bar open was already further in the leader's "
      "direction than the mid (stale-print illusion would show dev < 0). PM rows are a seeded 1,000-row sample.\n")
    W(mdt(A2T, 1))
    A2T.to_csv(RES / "afterhours_audit_stale_summary.csv", index=False)
    # A3 auction
    W("\n### A3. Is the 09:30 bar open the opening auction?\n")
    Y = XA[XA["auc"].notna() | XA["auc_first"].notna()].copy()
    Y["auc_found"] = Y["auc_found"].astype(bool)
    Yf = Y[Y["auc_found"] & Y["auc_first"].notna()]
    dev = (Yf["auc_first"] / Yf["auc"] - 1) * 1e4
    W(f"- (sym, exit day) candidates with an official-open print found ('Q' condition, largest size, or 'O'): {Y['auc_found'].mean():.3f} of {len(Y)}.")
    W(f"- First regular-lot print at/after 09:30 vs auction price: |diff| median {dev.abs().median():.1f} bps, mean {dev.abs().mean():.1f}; "
      f"share |diff| > 5 bps {(dev.abs() > 5).mean():.2f}, > 20 bps {(dev.abs() > 20).mean():.2f}. Alpaca's 1-min and daily bar 'open' = first "
      "eligible print, NOT the auction (checked by hand on AAPL 2025-06-03: bar 201.35 vs Nasdaq cross 201.36; AMD 2022-05-04: 98.18 vs 98.26).")
    if "gross_mid_firstprint" in Yf:
        dd = Yf["d"] * (Yf["auc"] / Yf["auc_first"] - 1) * 1e4
        W(f"- Signed effect on the trade (auction vs first print, in the leader's direction): mean {dd.mean():+.1f} bps (positive = auction "
          "exit is better).\n")
    # A4 selection
    W("### A4. Selection: do the peers that trade in the window differ?\n")
    T0 = TR[TR["primary"] & TR["tot"].notna()]
    a4 = []
    for s_ in ("AH", "PM"):
        for ent in (True, False):
            g = T0[(T0["sess"] == s_) & (T0["entry"] == ent)]
            a4.append(dict(trigger=s_, traded_in_window=ent, n=len(g), already_moved_T2m=g["p_T+2m"].mean(), total_close_to_open=g["tot"].mean(),
                           remaining=(g["tot"] - g["p_T+2m"]).mean(), dv20_median_M=g["dv20_p"].median() / 1e6))
    W("Signed abnormal moves from the 15:59 close (bars; non-traders keep their last price). 'remaining' = total - moved by T+2m.\n")
    W(mdt(pd.DataFrame(a4), 1))
    ok = XA[XA["gross_mid"].notna() & (XA["universe"] == "original")]
    W("\nR1 universe (AH, >= $100M, quote-based so non-traders are included): gross mid->auction, traded-in-window vs not:\n")
    a4b = []
    for ent in (True, False):
        g = ok[ok["traded"] == ent]
        for per in ("DISC", "CONF"):
            gg = g[g["period"] == per]
            s = st(gg["gross_mid"], gg["cluster"])
            a4b.append(dict(traded=ent, period=per, n=s["n"], gross_mid=s["mean"], t=s["t"]))
    W(mdt(pd.DataFrame(a4b), 1))
    # A5 clustering
    W("\n### A5. Clustering, concentration, years\n")
    a5 = []
    for nm, g, col in (("original primary entries (bar)", P0, "g0930"), ("R1 original (net)", XA[(XA["universe"] == "original") & XA["why"].eq("ok")], "net_r1"),
                       ("R1 original+clean (net)", XA[XA["why"].eq("ok")], "net_r1")):
        for per in ("DISC", "CONF"):
            gg = g[(g["period"] == per) & g[col].notna()]
            if len(gg) < 5:
                continue
            x = gg[col].to_numpy(float)
            mu, sed, Gd = cl_se(x, gg["cluster"])
            _, sel_, Gl = cl_se(x, gg["leader"])
            _, se2, viid = twoway(x, gg["cluster"].to_numpy(), gg["leader"].to_numpy())
            deff = sed ** 2 / viid if viid > 0 else np.nan
            srt = np.sort(x)[::-1]
            top = srt[: max(1, int(round(0.05 * len(x))))].sum() / x.sum() if x.sum() != 0 else np.nan
            a5.append(dict(set=nm, period=per, n=len(x), dates=Gd, leaders=Gl, mean=mu, t_date=mu / sed, t_leader=mu / sel_, t_twoway=mu / se2,
                           t_iid=mu / math.sqrt(viid), n_eff=len(x) / deff, top5pct_share_of_pnl=top))
    A5 = pd.DataFrame(a5)
    W(mdt(A5, 2))
    A5.to_csv(RES / "afterhours_audit_cluster.csv", index=False)
    yy = []
    for nm, g, col in (("original entries gross (bar)", P0, "g0930"),):
        g = g.assign(year=pd.to_datetime(g["date"]).dt.year)
        for y, gg in g.groupby("year"):
            s = st(gg[col], gg["cluster"])
            yy.append(dict(set=nm, year=y, n=s["n"], dates=s["dates"], mean=s["mean"], t=s["t"]))
    W("\nBy year, original primary entries (all sessions, gross from bar open):\n")
    W(mdt(pd.DataFrame(yy), 1))
    # megacap / earnings days
    big = set(EV.loc[EV["dv20"] >= 2e9, "date"].dt.strftime("%Y-%m-%d"))
    W(f"\nExcluding event dates on which any triggered leader had 20d $vol >= $2B (megacap earnings days; {len(big)} dates):\n")
    mg = []
    for per in ("DISC", "CONF"):
        g = P0[P0["period"] == per]
        for nm, gg in (("all", g), ("excl. megacap days", g[~g["cluster"].isin(big)]), ("only megacap days", g[g["cluster"].isin(big)])):
            s = st(gg["g0930"], gg["cluster"])
            mg.append(dict(period=per, subset=nm, n=s["n"], gross=s["mean"], t=s["t"]))
    W(mdt(pd.DataFrame(mg), 1))
    # ================= PART B
    W("\n## Part B - pre-specified refinement R1 / R2\n")
    W("**Honesty:** R1/R2 were specified AFTER seeing the first study (after-hours + liquid subset were its best cells) and the 'confirmation' "
      "period (2024 - Nov 2026) has been looked at; there is NO untouched hold-out.\n")
    for uni, XX in (("ORIGINAL event set (as specified; inherits the next-open-gap look-ahead)", XA[XA["universe"] == "original"]),
                    ("ORIGINAL + CLEAN (gap look-ahead removed)", XA)):
        W(f"### {uni}\n")
        fun = XX["why"].value_counts().to_dict()
        W("Candidate funnel: " + ", ".join(f"{k}: {v}" for k, v in fun.items()) + f" (total {len(XX)})\n")
        ok = XX[XX["why"] == "ok"].copy()
        rows = rule_table(ok, "R1 (cross spread)", "net_r1")
        f2 = ok[ok["r2_filled"] == True]  # noqa: E712
        rows += rule_table(f2.assign(gross_mid=f2["gross_mid"]), "R2 (mid limit, filled)", "net_r2")
        RT = pd.DataFrame(rows)
        W(mdt(RT, 2))
        lit = XX[XX["why_lit"] == "ok"]
        rl = rule_table(lit.assign(gross_mid=lit["gross_mid_lit"]), "R1 sensitivity: first quote UPDATE >= T+2m", "net_r1_lit")
        W("\nSensitivity (EXPLORATORY, 1 variant): entry at the first quote update in [T+2m, T+30m] instead of the NBBO in force at T+2m:\n")
        W(mdt(pd.DataFrame(rl), 2))
        W(f"\nIn-force NBBO at T+2m: median age {XX.loc[XX['why'] == 'ok', 'qage'].median():.0f}s; share older than 5 min "
          f"{(XX.loc[XX['why'] == 'ok', 'qage'] > 300).mean():.2f}.\n")
        tag = "orig" if "ORIGINAL event" in uni else "clean"
        RT.to_csv(RES / f"afterhours_audit_rules_{tag}.csv", index=False)
        # R2 fill / adverse selection
        fr = []
        for per in ("DISC", "CONF"):
            g = ok[ok["period"] == per]
            uf = g[g["r2_filled"] == False]  # noqa: E712
            fl = g[g["r2_filled"] == True]  # noqa: E712
            s1, s2 = st(fl["gross_mid"], fl["cluster"]), st(uf["gross_mid"], uf["cluster"])
            fr.append(dict(period=per, candidates=len(g), fill_rate=len(fl) / max(len(g), 1), filled_gross_mid=s1["mean"], t_f=s1["t"],
                           unfilled_gross_mid=s2["mean"], t_u=s2["t"], unfilled_net_if_filled=s2["mean"] - 5 - 5 * (uf["d"] < 0).mean()))
        W("\nR2 fill rate and adverse selection (gross mid->auction of filled vs NOT filled orders):\n")
        W(mdt(pd.DataFrame(fr), 2))
        # by direction
        bd = []
        for dn, g in ok.groupby("dirn"):
            for per in ("DISC", "CONF"):
                gg = g[g["period"] == per]
                s1, s2 = st(gg["net_r1"], gg["cluster"]), st(gg["net_r2"], gg["cluster"])
                bd.append(dict(direction=dn, period=per, n=s1["n"], gross_mid=gg["gross_mid"].mean(), net_r1=s1["mean"], t_r1=s1["t"],
                               n_r2=s2["n"], net_r2=s2["mean"], t_r2=s2["t"]))
        W("\nBy leader direction:\n")
        W(mdt(pd.DataFrame(bd), 2))
        by = []
        for y, gg in ok.groupby("year"):
            s1, s2 = st(gg["net_r1"], gg["cluster"]), st(gg["net_r2"], gg["cluster"])
            by.append(dict(year=y, n=s1["n"], dates=s1["dates"], gross_mid=gg["gross_mid"].mean(), net_r1=s1["mean"], t_r1=s1["t"],
                           n_r2=s2["n"], net_r2=s2["mean"], t_r2=s2["t"]))
        BY = pd.DataFrame(by)
        W("\nBy year:\n")
        W(mdt(BY, 2))
        # bar
        W("\nPass/fail (net t DISC > 3.0; CONF net > 0 & t > 2.0; net > 0 in >= 4 of 6 years 2021-2026):\n")
        verdict = {}
        for rule, col in (("R1", "net_r1"), ("R2", "net_r2")):
            dsc = RT[(RT["rule"].str.startswith(rule)) & (RT["period"] == "DISC")].iloc[0]
            cnf = RT[(RT["rule"].str.startswith(rule)) & (RT["period"] == "CONF")].iloc[0]
            ny = int((BY[BY["year"].between(2021, 2026)]["net_" + rule.lower()] > 0).sum())
            ok1, ok2, ok3 = dsc["t_net"] > 3.0, (cnf["net"] > 0) and (cnf["t_net"] > 2.0), ny >= 4
            verdict[rule] = ok1 and ok2 and ok3
            W(f"- {rule}: DISC t {dsc['t_net']:.2f} ({'ok' if ok1 else 'FAIL'}); CONF net {cnf['net']:+.1f} t {cnf['t_net']:.2f} "
              f"({'ok' if ok2 else 'FAIL'}); positive years {ny}/6 ({'ok' if ok3 else 'FAIL'}) -> **{'PASS' if verdict[rule] else 'FAIL'}**")
        # portfolio
        sd = pd.Series(pd.to_datetime(dates))
        W("\nPortfolio (<= 10 names per event day at 1/10 capital, overnight, net):\n")
        pr = []
        for rule, col in (("R1", "net_r1"), ("R2", "net_r2")):
            for per, lo, hi in (("DISC", pd.Timestamp("2021-01-01"), SPLIT), ("CONF", SPLIT, pd.Timestamp("2026-12-01")),
                                ("ALL", pd.Timestamp("2021-01-01"), pd.Timestamp("2026-12-01"))):
                ss = sd[(sd >= lo) & (sd < hi)]
                ss = ss[ss <= pd.to_datetime(ok["date"]).max()]
                for lo_ in (False, True):
                    g = ok[(pd.to_datetime(ok["date"]) >= lo) & (pd.to_datetime(ok["date"]) < hi)]
                    pp = portfolio(g, col, ss.to_numpy(), lo_)
                    pr.append(dict(rule=rule, period=per, long_only=lo_, **pp))
        PRT = pd.DataFrame(pr)
        W(mdt(PRT, 3))
        PRT.to_csv(RES / f"afterhours_audit_portfolio_{tag}.csv", index=False)
        # capacity
        cap = ok.copy()
        tny = pd.to_datetime(cap["qt"].astype(np.int64), utc=True)
        hny = tny.dt.tz_convert(NY)
        hm = tny.dt.tz_convert("Europe/Madrid")
        W(f"\nCapacity: median displayed size at the touch (shares x price) ${cap['touch_usd'].median():,.0f}; share >= $5,000: "
          f"{(cap['touch_usd'] >= 5000).mean():.2f}; median quoted spread {cap['spread'].median():.1f} bps; share skipped for spread > 60 bps "
          f"among two-sided: {(XX['why'] == 'spread > 60bps').sum() / max(((XX['why'] == 'spread > 60bps') | (XX['why'] == 'ok')).sum(), 1):.2f}; "
          f"median entry clock NY {(hny.dt.hour * 60 + hny.dt.minute).median() // 60:.0f}:"
          f"{(hny.dt.hour * 60 + hny.dt.minute).median() % 60:02.0f}, Madrid {(hm.dt.hour * 60 + hm.dt.minute).median() // 60:.0f}:"
          f"{(hm.dt.hour * 60 + hm.dt.minute).median() % 60:02.0f}; median age of the in-force NBBO at T+2m {cap['qage'].median():.0f}s.")
        # forward sample size
        for rule, col in (("R1", "net_r1"), ("R2", "net_r2")):
            g = ok[ok[col].notna()]
            dm = g.groupby("cluster")[col].mean()
            if len(dm) > 5 and dm.mean() > 0:
                need = (2 * dm.std() / dm.mean()) ** 2
                ntr = (2 * g[col].std() / g[col].mean()) ** 2
                W(f"- Forward evidence for {rule} at t > 2 (if the true mean equals the observed pooled {g[col].mean():+.1f} bps, per-trade sd "
                  f"{g[col].std():.0f}): ~{need:.0f} independent event dates (per-date sd {dm.std():.0f} bps; ~{len(g) / len(dm):.1f} trades/date) "
                  f"= ~{need / (len(dm) / max((pd.to_datetime(g['date']).max() - pd.to_datetime(g['date']).min()).days / 365.25, 0.1)):.1f} years at the "
                  f"historical rate; iid lower bound {ntr:.0f} trades.")
            else:
                W(f"- {rule}: observed pooled mean <= 0 - no forward sample size can confirm it.")
        W("")
    # A6 hand reconstruction
    W("### A6. Five trades reconstructed by hand from raw bars and quotes\n")
    okk = XA[(XA["why"] == "ok") & (XA["universe"] == "original")]
    smp = okk.iloc[np.sort(np.random.default_rng(SEED).choice(len(okk), min(5, len(okk)), replace=False))]
    for r in smp.itertuples():
        e = EV[EV["eid"] == r.eid].iloc[0]
        B = ahs.load_bars(AD / "bars" / f"R_{r.eid}.csv.gz")
        Lb, Pb = B.get(e.leader), B.get(r.psym)
        j = int(e.j)
        c0 = int(sc[j - 1])
        refL = ahs.ref_close(Lb, c0)
        kT = int(np.searchsorted(Lb.t, int(e["T"]) - MIN, "left"))
        ny = lambda ns: pd.Timestamp(int(ns), tz="UTC").tz_convert(NY).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]  # noqa: E731
        ke = int(np.searchsorted(Pb.t, int(e["T"]) + 2 * MIN, "left")) if Pb is not None else -1
        pe = f"bar {ny(Pb.t[ke])} o={Pb.o[ke]:.2f}" if Pb is not None and ke < len(Pb.t) else "no bar"
        W(f"- {e.leader} -> {r.psym} ({'long' if r.d > 0 else 'short'}), event {pd.Timestamp(e.date).date()}: leader 15:59 close {refL:.2f}, trigger bar "
          f"{ny(Lb.t[kT])} close {Lb.c[kT]:.2f} ({(Lb.c[kT] / refL - 1) * 1e4:+.0f} bps raw; abnormal {e.lmove * 1e4:+.0f}), T={ny(e["T"])}; peer first quote "
          f"{ny(r.qt)} bid {r.bp:.2f} ask {r.ap:.2f} (spread {r.spread:.1f} bps, ${r.touch_usd:,.0f} at touch); peer {pe}; auction {r.auc} "
          f"(first print {r.auc_first}); SPY ret {r.spyr:+.1f} bps -> gross mid {r.gross_mid:+.1f}, R1 net {r.net_r1:+.1f}, R2 "
          f"{'filled' if r.r2_filled else 'not filled'}. Check: d*((auc/mid-1)-spy) = "
          f"{r.d * ((r.auc / r.mid - 1) * 1e4 - r.spyr):+.1f}.")
    W("\n## Caveats\n- Quote sizes: Alpaca SIP reports round lots (x100) before 2025-11-03 and shares from that date (checked on AAPL/F/MSFT); converted accordingly.\n"
      "- R2 fill = a later 1-min bar trades at/through the mid: ignores queue priority and odd-lot prints (optimistic) and trades later in the "
      "entry minute (pessimistic).\n- Auction = largest 'Q'/'O' print in 09:30-09:45 (<= 3 pages of trades); when not found the first regular-lot "
      "print is used.\n- Survivorship (currently listed tickers), borrow availability, and the broker's ability to trade 16:00-20:00 are assumed.\n")
    (RES / "afterhours_audit.md").write_text("\n".join(L) + "\n")
    log("report written")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["all", "fetch", "clean", "cfetch", "analyze"])
    ap.add_argument("--offline", action="store_true", help="cache only (no network); uncached items count as missing")
    a = ap.parse_args()
    if a.offline:
        def _no(*_a, **_k):
            raise nes.ApiError(-1, "offline")
        nes.get_json = _no
    st_ = {"fetch": stage_fetch, "clean": stage_clean, "cfetch": stage_cfetch, "analyze": stage_analyze}
    for s in (["fetch", "clean", "cfetch", "analyze"] if a.stage == "all" else [a.stage]):
        st_[s]()


if __name__ == "__main__":
    main()
