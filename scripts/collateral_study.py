#!/usr/bin/env python
"""Collateral-damage event study: when a large, widely followed stock (LEADER) gaps >= 5% on company news, do related stocks
(PEERS) keep moving with it (slow diffusion) or revert (overreaction)? Tradable net of costs from a 09:35 entry?

Run from cache (only Alpaca's data API is ever contacted; never sec.gov; credentials via nes.load_creds(), never printed):
    .venv/bin/python scripts/collateral_study.py --stage all
Stages: prep (panel -> leaders, peers, placebo, needs list) -> minute (1-min features; reuses data/edgar_pilot/minute and
data/gap_fade/minute READ-ONLY, downloads the rest from Alpaca SIP, raw, cached in data/collateral/feat) -> analyze (report).
Outputs: data/collateral/*, results/collateral.md, results/collateral_*.csv.

PRE-SPECIFIED DESIGN (fixed before any return was computed)
 Leader: stock-day, adjusted-bar panel of data/edgar_pilot/daily (adjustment=all), 20-day median dollar volume (prior 20 sessions)
   >= 200M, prior close >= 10, |abnormal overnight gap| >= 5% (gap minus SPY gap), AND an 8-K accepted between the prior close and
   09:30 NY (gap_news_study 'news' flag: acceptance after the prior 16:00 and before the open; regular-hours filings excluded).
   PRIMARY population = with 8-K (all events). SECONDARY population (labelled NO8K) = same criteria WITHOUT an 8-K: it is run
   on the complement (disjoint from PRIMARY, so the two can be compared) and, to bound the download, on a seeded
   (seed 42) year-stratified (water-filling cap) sample of SEC_N events; funnel and per-year counts of the full set are reported.
 Peers (point in time): correlation of daily SPY-abnormal close-to-close returns between leader and every other eligible stock
   over the 250 sessions ending t-2 (min 200 overlapping observations); top 10 by correlation with corr >= 0.3, 20-day median
   dollar volume >= 25M, prior close >= 5, not the leader.  SIC peers (second definition): same 3-digit SIC (from the SEC
   submissions JSON already on disk), same liquidity/price filters, top 10 by 20-day dollar volume.  If several leaders on one
   day list the same peer, the peer goes to the leader with the largest |gap| (separately within each peer definition).
 Flags: own_news (peer has its own pre-open 8-K that day); g_p (peer abnormal overnight gap); expected gap = beta_pl x leader gap
   (beta_pl = OLS slope of peer on leader abnormal returns, same 250-day window); UNDER if wrong sign or |g_p| < 0.5|exp|;
   OVER if same sign and |g_p| > 1.5|exp|; IN-LINE otherwise.
 Returns (all SPY-abnormal, signed in the LEADER's gap direction, positive = peer continues with the leader):
   daily bars: open->close day 0 (D0, the open print is not executable), close0->close+1 (C1), close0->close+5 (C5);
   1-min bars: 09:35 open -> close of the bar stamped 15:55 (M1555), -> close of the bar stamped 10:30 (M1030), -> 12:00 (M1200)
   (same bar convention as scripts/gap_fade_study.py).  Leader's own 09:35->15:55 is recorded.
 Costs (bps round trip) = 1.5 x (0.5 x entry spread + 0.5 x exit spread) + 2 fees, [+5 if the traded side is short], spread =
   MEDIAN quoted spread of results/gap_fade_spreads.csv for the stock's liquidity bucket (25-100M, >100M) and period
   (DISC/CONF), gap bucket 4-7% (the smallest gap, closest to peers): s0935 for entries at 09:35 and for D0 entries (open),
   s1555 for 15:55 exits and for close entries/exits, s0935 for the 10:30/12:00 exits (as in gap_fade_study).
   Both trade sides are evaluated: CONT (trade in the leader's direction; short if the leader gapped down) and REV (against).
 Split: DISC < 2024-01-01 <= CONF.  SE clustered by event day.  Cells: population x peer definition x leader direction x peer
   response (UNDER/IN-LINE/OVER/ALL) x horizon (6) x side (2), peers WITHOUT own news (own_news is exploratory only).
   Selection in DISC: N >= 100 and >= 30 day-clusters; one-sided p of the net t; Benjamini-Hochberg 10% over the cell family
   (PRIMARY: its own family; SECONDARY: its own).  ESTABLISHED = DISC net t > 2.5 AND CONF net > 0 with t > 1.5.
 Placebo: PRIMARY events only; each leader event is moved to a random quiet day of the same leader in the same year (|gap| < 2%,
   no 8-K, leader still passes the size/price filters), the same peers are taken on that day (if eligible), sign copied.
 Portfolio (CONF only, at most two rules, chosen by DISC net t among BH survivors, otherwise top DISC net t flagged as such):
   <= 5 positions/day (ranked by leader |gap| then correlation), each 1/5 of capital, no leverage; alternative sizing: capital
   split equally among the day's entries.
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
ROOT, RES = ees.ROOT, ees.RES
CD = ROOT / "data" / "collateral"
MIN = nes.MIN
log = nes.log
SEED = 42
SPLIT = pd.Timestamp("2024-01-01")
LEAD_DV, LEAD_PX, LEAD_GAP = 200e6, 10.0, 0.05
PEER_DV, PEER_PX, PEER_CORR, PEER_K, WIN, MINOBS = 25e6, 5.0, 0.3, 10, 250, 200
SEC_N = 2000
PLACEBO_MAXGAP = 0.02
COMM, BORROW = 2.0, 5.0
HOR = ["D0", "C1", "C5", "M1030", "M1200", "M1555"]
SIDES = ["CONT", "REV"]
RESP = ["UNDER", "IN-LINE", "OVER", "ALL"]
OLD_MIN = [ROOT / "data" / "edgar_pilot" / "minute", ROOT / "data" / "gap_fade" / "minute"]  # read-only


def cdir(n):
    d = CD / n
    d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------ panel
def load_panel_arrays():
    cal = ees.Cal()
    syms, si, O, C, V = gns.load_panel(cal)
    sp = si["SPY"]
    dv = C * V
    dv20 = pd.DataFrame(dv.T).rolling(20, min_periods=15).median().shift(1).to_numpy().T
    prevC = np.full_like(C, np.nan)
    prevC[:, 1:] = C[:, :-1]
    sprev = np.r_[np.nan, C[sp][:-1]]
    with np.errstate(invalid="ignore", divide="ignore"):
        G = (O / prevC - 1) - (O[sp] / sprev - 1)[None, :]
        R = (C / prevC - 1) - (C[sp] / sprev - 1)[None, :]
    R[~np.isfinite(R)] = np.nan
    R[np.abs(R) > 1.5] = np.nan  # guard against bad prints
    days = pd.to_datetime(pd.Series(cal.sdates))
    inwin = ((days >= ees.EV_START.tz_localize(None)) & (days < ees.EV_END.tz_localize(None))).to_numpy()
    F = gns.load_filings(cal, si)
    news = np.zeros(O.shape, bool)
    Fn = F[F["jnews"] >= 0]
    news[Fn["i"].to_numpy(), Fn["jnews"].to_numpy()] = True
    return dict(cal=cal, syms=syms, si=si, O=O, C=C, V=V, dv20=dv20, prevC=prevC, sprev=sprev, G=G, R=R, inwin=inwin, news=news,
                sp=sp, F=F, dates=pd.to_datetime(pd.Series(cal.sdates)).to_numpy())


def load_sic(syms):
    f = pd.read_csv(ees.DATA / "filings_8k.csv.gz", keep_default_na=False, usecols=["sym", "cik"]).drop_duplicates("sym")
    cik = dict(zip(f["sym"], f["cik"]))
    out = {}
    for k, s in enumerate(syms):
        c = cik.get(s)
        if c is None:
            continue
        p = ees.SUBS / f"CIK{int(c):010d}.json"
        if not p.exists():
            continue
        try:
            d = json.loads(p.read_text() or "{}")
        except Exception:
            continue
        sic = d.get("sic")
        if sic not in (None, "", "0"):
            try:
                out[k] = int(sic) // 10
            except ValueError:
                pass
    return out


def waterfill(pool, total):
    pool = np.asarray(pool)
    lo, hi = 0, int(pool.max())
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if np.minimum(pool, mid).sum() <= total:
            lo = mid
        else:
            hi = mid - 1
    return lo


class Peers:
    def __init__(self, P):
        self.P = P
        self.R0 = np.nan_to_num(P["R"])
        self.M = np.isfinite(P["R"]).astype(float)
        self.cand = ((P["dv20"] >= PEER_DV) & (P["prevC"] >= PEER_PX) & np.isfinite(P["O"]) & np.isfinite(P["G"]) & P["inwin"][None, :])
        self.cand[P["sp"]] = False

    def stats(self, i, t, ci):
        w = slice(t - WIN - 1, t - 1)
        x, mx = self.R0[i, w], self.M[i, w]
        Y, My = self.R0[ci][:, w], self.M[ci][:, w]
        n = My @ mx
        sx, sy, sxy = My @ x, Y @ mx, Y @ x
        sxx, syy = My @ (x * x), (Y * Y) @ mx
        with np.errstate(all="ignore"):
            cov = n * sxy - sx * sy
            vx, vy = n * sxx - sx ** 2, n * syy - sy ** 2
            return cov / np.sqrt(vx * vy), cov / vx, n

    def corr_peers(self, i, t):
        if t - WIN - 1 < 0:
            return []
        ci = np.nonzero(self.cand[:, t])[0]
        ci = ci[ci != i]
        corr, beta, n = self.stats(i, t, ci)
        ok = (n >= MINOBS) & (corr >= PEER_CORR)
        ci, corr, beta, n = ci[ok], corr[ok], beta[ok], n[ok]
        o = np.argsort(-corr, kind="stable")[:PEER_K]
        return list(zip(ci[o], corr[o], beta[o], n[o]))

    def sic_peers(self, i, t, sic):
        if i not in sic or t - WIN - 1 < 0:
            return []
        ci = np.nonzero(self.cand[:, t])[0]
        ci = ci[(ci != i) & np.array([sic.get(k) == sic[i] for k in ci], bool)] if len(ci) else ci
        if not len(ci):
            return []
        dv = self.P["dv20"][ci, t]
        ci = ci[np.argsort(-dv, kind="stable")[:PEER_K]]
        corr, beta, n = self.stats(i, t, ci)
        return [(a, b, c, d) for a, b, c, d in zip(ci, corr, beta, n)]


# ------------------------------------------------------------------ stage prep
def stage_prep():
    P = load_panel_arrays()
    cal, syms, O, C, G, dv20, prevC, news = P["cal"], P["syms"], P["O"], P["C"], P["G"], P["dv20"], P["prevC"], P["news"]
    S = cal.S
    sp = P["sp"]
    sic = load_sic(syms)
    yrs = np.array([d.year for d in cal.sdates])
    fin = np.isfinite(O) & np.isfinite(G) & P["inwin"][None, :]
    fin[sp] = False
    fun = {"symbols in daily panel": len(syms), "symbol-days with finite open/gap inside 2019-2026 window": int(fin.sum())}
    a = fin & (dv20 >= LEAD_DV)
    fun["  and 20d median dollar volume >= 200M"] = int(a.sum())
    b = a & (prevC >= LEAD_PX)
    fun["  and prior close >= 10"] = int(b.sum())
    c = b & (np.abs(G) >= LEAD_GAP)
    fun["  and |abnormal gap| >= 5%  (= SECONDARY pool incl. 8-K ones)"] = int(c.sum())
    L = c.copy()
    fun["  of which with pre-open 8-K  (= PRIMARY leader events)"] = int((L & news).sum())
    fun["  of which without 8-K (NO8K complement)"] = int((L & ~news).sum())
    li, lj = np.nonzero(L)
    ev = pd.DataFrame({"i": li, "j": lj, "sym": syms[li], "G": G[li, lj], "dv20": dv20[li, lj], "prevC": prevC[li, lj],
                       "news": news[li, lj]})
    ev["date"] = pd.to_datetime(pd.Series(cal.sdates[lj])).to_numpy()
    ev["year"] = ev["date"].dt.year
    ev["dir"] = np.where(ev["G"] > 0, "up", "down")
    ev["period"] = np.where(ev["date"] < SPLIT, "DISC", "CONF")
    # populations
    yc = ev.groupby(["news", "year"]).size().unstack(0).fillna(0).astype(int)
    yc.columns = ["NO8K_all", "PRIMARY_all"]
    yc.to_csv(RES / "collateral_events_per_year.csv")
    prim = ev[ev["news"]].copy()
    prim["pop"] = "PRIMARY"
    sec = ev[~ev["news"]].copy()
    pool = sec.groupby("year").size()
    cap = waterfill(pool.to_numpy(), SEC_N)
    rng = np.random.default_rng(SEED)
    parts = []
    for y, g in sec.groupby("year"):
        k = min(len(g), cap)
        parts.append(g.iloc[np.sort(rng.choice(len(g), k, replace=False))])
    sec = pd.concat(parts)
    sec["pop"] = "NO8K"
    fun[f"NO8K sample: year cap {cap}, events sampled"] = len(sec)
    E = pd.concat([prim, sec], ignore_index=True)
    E["eid"] = np.arange(len(E))
    PR = Peers(P)
    rows, plc = [], []
    nop = 0
    rng2 = np.random.default_rng(SEED + 1)
    qd = (fin & (np.abs(G) < PLACEBO_MAXGAP) & ~news & (dv20 >= LEAD_DV) & (prevC >= LEAD_PX)) & ~L
    for e in E.itertuples():
        cp = PR.corr_peers(e.i, e.j)
        sp_ = PR.sic_peers(e.i, e.j, sic)
        for dname, lst in (("corr", cp), ("sic", sp_)):
            for rk, (p, rho, beta, n) in enumerate(lst):
                rows.append((e.eid, dname, rk, int(p), float(rho), float(beta), int(n)))
        # placebo (PRIMARY only, correlation peers only)
        if e.pop == "PRIMARY" and cp:
            days = np.nonzero(qd[e.i] & (yrs == e.year) & (np.arange(S) > WIN + 2))[0]
            if len(days):
                jp = int(rng2.choice(days))
                plc.append((e.eid, jp, [int(p) for p, *_ in cp]))
            else:
                nop += 1
    PE = pd.DataFrame(rows, columns=["eid", "def", "rank", "pi", "corr", "beta", "nobs"])
    # leader assignment: peer-day goes to the leader with the largest |gap| (separately by population and definition)
    PE = PE.merge(E[["eid", "pop", "j", "G", "i"]].rename(columns={"i": "li"}), on="eid")
    PE["agap"] = PE["G"].abs()
    PE = PE.sort_values(["pop", "def", "j", "pi", "agap"], ascending=[True, True, True, True, False])
    fun["peer rows before conflict resolution (corr+sic)"] = len(PE)
    PEall = PE.copy()
    PE = PE.drop_duplicates(["pop", "def", "j", "pi"], keep="first")
    fun["peer rows after assigning shared peers to the largest-|gap| leader"] = len(PE)
    PE["kind"] = "event"
    pj = PE["j"].to_numpy()
    pi = PE["pi"].to_numpy()
    PE["sym"] = syms[pi]
    PE["dv20"] = dv20[pi, pj]
    PE["prevC"] = prevC[pi, pj]
    PE["g_p"] = G[pi, pj]
    PE["own_news"] = news[pi, pj]
    PE["exp_g"] = PE["beta"] * PE["G"]
    # placebo peers
    PP = []
    for eid, jp, plist in plc:
        e = E.iloc[eid]
        for rk, p in enumerate(plist):
            if PR.cand[p, jp]:
                PP.append((eid, "corr", rk, p, jp, G[e.i, jp]))
    PP = pd.DataFrame(PP, columns=["eid", "def", "rank", "pi", "j", "lgap_placebo"])
    PP = PP.merge(PEall[PEall["def"] == "corr"][["eid", "pi", "corr", "beta"]].drop_duplicates(["eid", "pi"]), on=["eid", "pi"], how="left")
    # beta/corr for placebo peers that lost their event-day assignment: recompute from list order not needed (flags use event data)
    PP = PP.merge(E[["eid", "G", "pop", "i"]].rename(columns={"i": "li", "G": "G"}), on="eid")
    PP["kind"] = "placebo"
    pj, pi = PP["j"].to_numpy(), PP["pi"].to_numpy()
    PP["sym"] = syms[pi]
    PP["dv20"] = dv20[pi, pj]
    PP["prevC"] = prevC[pi, pj]
    PP["g_p"] = G[pi, pj]
    PP["own_news"] = news[pi, pj]
    PP["exp_g"] = PP["beta"] * PP["G"]
    fun["placebo days found for primary events"] = len(plc)
    fun["primary events with no placebo day"] = nop
    A = pd.concat([PE, PP], ignore_index=True)
    # daily-bar abnormal returns of peers on (event or placebo) day
    j = A["j"].to_numpy()
    p = A["pi"].to_numpy()
    spO, spC = O[sp], C[sp]

    def ar(a, b):
        with np.errstate(invalid="ignore", divide="ignore"):
            return a / b - 1

    A["r_D0"] = ar(C[p, j], O[p, j]) - ar(spC[j], spO[j])
    for h, nm in ((1, "C1"), (5, "C5")):
        jh = np.minimum(j + h, S - 1)
        ok = (j + h) < S
        A["r_" + nm] = np.where(ok, ar(C[p, jh], C[p, j]) - ar(spC[jh], spC[j]), np.nan)
    A["date"] = pd.to_datetime(pd.Series(cal.sdates[j])).to_numpy()
    # leaders daily returns (event day only)
    E["r_D0"] = ar(C[E["i"], E["j"]], O[E["i"], E["j"]]) - ar(spC[E["j"]], spO[E["j"]])
    # response flag
    g, x = A["g_p"].to_numpy(), A["exp_g"].to_numpy()
    resp = np.where(~np.isfinite(x) | ~np.isfinite(g), "NA",
                    np.where((np.sign(g) != np.sign(x)) | (np.abs(g) < 0.5 * np.abs(x)), "UNDER",
                             np.where(np.abs(g) > 1.5 * np.abs(x), "OVER", "IN-LINE")))
    A["resp"] = resp
    E.to_csv(cdir("") / "events.csv.gz", index=False)
    A.to_csv(cdir("") / "peers.csv.gz", index=False)
    # minute needs: (sym, day) for leaders, peers, placebo peers (+ SPY handled per day)
    need = pd.concat([pd.DataFrame({"sym": E["sym"], "j": E["j"]}), pd.DataFrame({"sym": A["sym"], "j": A["j"]})]).drop_duplicates()
    need.to_csv(cdir("") / "needs.csv.gz", index=False)
    fun["unique (symbol, day) needing minute features"] = len(need)
    fun["days"] = int(need["j"].nunique())
    (cdir("") / "funnel.json").write_text(json.dumps(fun, indent=1, default=str))
    for k, v in fun.items():
        log(f"{k}: {v:,}" if isinstance(v, (int, np.integer)) else f"{k}: {v}")


# ------------------------------------------------------------------ stage minute
def bar_at(t, T, maxlag=3 * MIN):
    k = int(np.searchsorted(t, T, "left"))
    return k if k < len(t) and t[k] - T <= maxlag else -1


def last_bar(t, T, minidx, maxback=30 * MIN):
    k = int(np.searchsorted(t, T, "right")) - 1
    return k if k >= minidx and k >= 0 and t[k] >= T - maxback else -1


FEATC = ["o930", "e35", "x1030", "x1200", "x1555", "v5", "nb"]


def feat(g, so):
    g = g.sort_values("t").drop_duplicates("t")
    t, o, c, v = g["t"].to_numpy(np.int64), g["o"].to_numpy(float), g["c"].to_numpy(float), g["v"].to_numpy(float)
    out = dict.fromkeys(FEATC, np.nan)
    out["nb"] = len(t)
    k0 = bar_at(t, so)
    if k0 >= 0:
        out["o930"] = o[k0]
    out["v5"] = float(v[(t >= so) & (t < so + 5 * MIN)].sum())
    ke = bar_at(t, so + 5 * MIN)
    if ke >= 0:
        out["e35"] = o[ke]
        for nm, m in (("x1030", 60), ("x1200", 150), ("x1555", 385)):
            kx = last_bar(t, so + m * MIN, ke)
            if kx >= 0:
                out[nm] = c[kx]
    return out


def fetch_multi(ch, s, e):
    q = {"symbols": ",".join(ch), "timeframe": "1Min", "start": nes.rfc(s), "end": nes.rfc(e), "limit": 10000,
         "adjustment": "raw", "feed": "sip"}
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


def feats_from_df(df, so, wanted):
    """df columns sym,t(ns),o,c,v"""
    res = []
    for s, g in df[df["sym"].isin(wanted)].groupby("sym"):
        f = feat(g, so)
        f["sym"] = s
        res.append(f)
    return res


def stage_minute():
    cal = ees.Cal()
    need = pd.read_csv(cdir("") / "needs.csv.gz")
    fd = cdir("feat")
    reused = fd / "reused.csv.gz"
    if not reused.exists():
        rows = []
        days = sorted(need["j"].unique())

        def scan(j):
            d = str(cal.sdates[j])
            want = set(need.loc[need["j"] == j, "sym"]) | {"SPY"}
            out = []
            for dr in OLD_MIN:
                for f in dr.glob(f"{d}_*.csv.gz"):
                    try:
                        df = pd.read_csv(f, usecols=["sym", "t", "o", "c", "v"])
                    except Exception:
                        continue
                    if not len(df):
                        continue
                    df["t"] = nes.to_ns(pd.to_datetime(df["t"], utc=True))
                    for r in feats_from_df(df, int(cal.so[j]), want):
                        r["j"] = j
                        out.append(r)
            return out

        with ThreadPoolExecutor(4) as ex:
            for k, o in enumerate(ex.map(scan, days)):
                rows += o
                if (k + 1) % 200 == 0:
                    log(f"reuse scan {k + 1}/{len(days)}")
        R = pd.DataFrame(rows).sort_values(["j", "sym", "nb"], ascending=[True, True, False]).drop_duplicates(["j", "sym"])
        R.to_csv(reused, index=False, compression="gzip")
        log(f"reused features (symbol-days from existing caches): {len(R):,}")
    R = pd.read_csv(reused)
    have = set(zip(R["j"], R["sym"]))
    # downloads: only still-missing symbols, chunks of 20 (+SPY unless this day's SPY is already available)
    jobs = []
    for j, g in need.groupby("j"):
        miss = sorted(s for s in set(g["sym"]) - {"SPY"} if (j, s) not in have)
        chunks = [miss[i:i + 20] for i in range(0, len(miss), 20)]
        for ch in chunks:
            ch = ["SPY"] + ch
            p = fd / f"{cal.sdates[j]}_{hashlib.md5(','.join(ch).encode()).hexdigest()[:10]}.csv.gz"
            if not p.exists():
                jobs.append((j, ch, p))
    log(f"minute chunks to download: {len(jobs)}")
    nes.LIM = nes.Limiter(185)

    def go(x):
        j, ch, p = x
        s, e = pd.Timestamp(int(cal.so[j]), tz="UTC"), pd.Timestamp(int(cal.sc[j]), tz="UTC")
        try:
            rows = fetch_multi(ch, s, e)
        except nes.ApiError as err:
            log("minute fail", p.name, err)
            return
        df = pd.DataFrame(rows, columns=["sym", "t", "o", "c", "v"])
        if len(df):
            df["t"] = nes.to_ns(pd.to_datetime(df["t"], utc=True))
        res = feats_from_df(df, int(cal.so[j]), set(ch)) if len(df) else []
        out = pd.DataFrame(res, columns=FEATC + ["sym"])
        for s in ch:  # explicit marker rows so that empty symbols are not re-downloaded forever
            if s not in set(out["sym"]):
                out.loc[len(out)] = dict(sym=s, nb=0, v5=0.0)
        out["j"] = j
        out.to_csv(p, index=False, compression="gzip")

    with ThreadPoolExecutor(6) as ex:
        for i, _ in enumerate(ex.map(go, jobs)):
            if (i + 1) % 200 == 0:
                log(f"minute chunks {i + 1}/{len(jobs)}")
    log("minute stage finished")


def load_feat():
    fd = cdir("feat")
    parts = [pd.read_csv(f) for f in sorted(fd.glob("*.csv.gz"))]
    F = pd.concat(parts, ignore_index=True)
    F = F.sort_values(["j", "sym", "nb"], ascending=[True, True, False]).drop_duplicates(["j", "sym"])
    return F.set_index(["j", "sym"])


# ------------------------------------------------------------------ analysis helpers
def stat(x, g, minc=30):
    x = np.asarray(x, float)
    g = np.asarray(g)
    m = np.isfinite(x)
    x, g = x[m], g[m]
    n = len(x)
    if n < 2:
        return dict(n=n, days=0, mean=np.nan, t=np.nan, hit=np.nan)
    _, mu, se = gns.cl_mean(x, g)
    ncl = len(np.unique(g))
    return dict(n=n, days=ncl, mean=mu, t=gns.tval(mu, se) if ncl >= minc else np.nan, hit=float((x > 0).mean()))


def pnorm_sf(t):
    return 0.5 * math.erfc(t / math.sqrt(2))


def bh_survivors(p, q=0.10):
    p = np.asarray(p, float)
    ok_ = np.isfinite(p)
    keep = np.zeros(len(p), bool)
    idx = np.nonzero(ok_)[0]
    if not len(idx):
        return keep
    o = idx[np.argsort(p[idx])]
    m = len(o)
    thr = q * np.arange(1, m + 1) / m
    ok = np.nonzero(p[o] <= thr)[0]
    if len(ok):
        keep[o[: ok.max() + 1]] = True
    return keep


def load_spreads():
    sp = pd.read_csv(RES / "gap_fade_spreads.csv")
    sp = sp[sp["gap"] == "4-7%"]
    return {(r.period, r.liq): (r.s0935, r.s1555) for r in sp.itertuples()}


def build_trades():
    E = pd.read_csv(cdir("") / "events.csv.gz", parse_dates=["date"])
    A = pd.read_csv(cdir("") / "peers.csv.gz", parse_dates=["date"], keep_default_na=False, na_values=[""])
    F = load_feat()
    SP = load_spreads()
    # leaders' day-0 side & period
    ldir = E.set_index("eid")["dir"]
    A["sgn"] = np.where(A["G"] > 0, 1.0, -1.0)
    A["dir"] = np.where(A["G"] > 0, "up", "down")
    A["period"] = np.where(A["date"] < SPLIT, "DISC", "CONF")
    A["liq"] = np.where(A["dv20"] >= 100e6, ">100M", "25-100M")
    sp0935 = np.array([SP[(p, l)][0] for p, l in zip(A["period"], A["liq"])])
    sp1555 = np.array([SP[(p, l)][1] for p, l in zip(A["period"], A["liq"])])

    def lookup(df, col, sym, j):
        idx = pd.MultiIndex.from_arrays([j, sym])
        return F[col].reindex(idx).to_numpy()

    sj, jj = A["sym"].to_numpy(), A["j"].to_numpy()
    spy = lambda col: F[col].xs("SPY", level="sym").reindex(jj).to_numpy()  # noqa: E731
    E35, SE35 = lookup(F, "e35", sj, jj), spy("e35")
    with np.errstate(invalid="ignore", divide="ignore"):
        for nm, c in (("M1030", "x1030"), ("M1200", "x1200"), ("M1555", "x1555")):
            A["r_" + nm] = (lookup(F, c, sj, jj) / E35 - 1) - (spy(c) / SE35 - 1)
    # costs (bps) by horizon for the CONT (leader direction) and REV trade sides
    ent = {"D0": sp0935, "C1": sp1555, "C5": sp1555, "M1030": sp0935, "M1200": sp0935, "M1555": sp0935}
    ext = {"D0": sp1555, "C1": sp1555, "C5": sp1555, "M1030": sp0935, "M1200": sp0935, "M1555": sp1555}
    short_cont = (A["G"] < 0).to_numpy()  # continuation of a down leader = short the peer
    for h in HOR:
        base = 1.5 * (0.5 * ent[h] + 0.5 * ext[h]) + COMM
        A["cost_CONT_" + h] = base + BORROW * short_cont
        A["cost_REV_" + h] = base + BORROW * (~short_cont)
        A["s_" + h] = A["sgn"] * A["r_" + h] * 1e4  # signed bps, positive = continuation
    # leaders own 09:35->15:55
    jl, sl = E["j"].to_numpy(), E["sym"].to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        spyL = lambda col: F[col].xs("SPY", level="sym").reindex(jl).to_numpy()  # noqa: E731
        E["r_M1555"] = (lookup(F, "x1555", sl, jl) / lookup(F, "e35", sl, jl) - 1) - (spyL("x1555") / spyL("e35") - 1)
    E["s_M1555"] = np.where(E["G"] > 0, 1.0, -1.0) * E["r_M1555"] * 1e4
    A["has_min"] = np.isfinite(A["r_M1555"])
    return E, A


def trade_vals(g, h, side):
    """gross (bps, trade-direction signed) and net."""
    s = g["s_" + h].to_numpy()
    gross = s if side == "CONT" else -s
    return gross, gross - g[f"cost_{side}_{h}"].to_numpy()


def cell_table(A, pop, extra_filter=None):
    rows = []
    D = A[(A["kind"] == "event") & (A["pop"] == pop) & (~A["own_news"].astype(bool))]
    for pdef in ("corr", "sic"):
        Dp = D[D["def"] == pdef]
        for ld in ("down", "up"):
            for rsp in RESP:
                sub = Dp[(Dp["dir"] == ld) & ((Dp["resp"] == rsp) if rsp != "ALL" else True)]
                for h in HOR:
                    for side in SIDES:
                        rec = dict(pop=pop, peerdef=pdef, leader=ld, resp=rsp, horizon=h, side=side)
                        for per in ("DISC", "CONF"):
                            g = sub[sub["period"] == per]
                            gross, net = trade_vals(g, h, side)
                            sg, sn = stat(gross, g["j"]), stat(net, g["j"])
                            rec.update({f"n_{per}": sn["n"], f"days_{per}": sn["days"], f"gross_{per}": sg["mean"],
                                        f"net_{per}": sn["mean"], f"t_net_{per}": sn["t"], f"t_gross_{per}": sg["t"],
                                        f"hit_{per}": sn["hit"]})
                        rows.append(rec)
    return pd.DataFrame(rows)


def add_bh(CT):
    CT["p_DISC"] = [pnorm_sf(t) if np.isfinite(t) else np.nan for t in CT["t_net_DISC"]]
    elig = (CT["n_DISC"] >= 100) & (CT["days_DISC"] >= 30) & (CT["net_DISC"] > 0)
    CT["testable"] = elig
    p = np.where(elig, CT["p_DISC"], np.nan)
    CT["bh"] = False
    for pop in CT["pop"].unique():
        m = (CT["pop"] == pop).to_numpy()
        # BH over ALL cells of the family (non-testable cells count in m with p=1)
        pp = np.where(np.isfinite(p[m]), p[m], 1.0)
        CT.loc[m, "bh"] = bh_survivors(pp) & elig[m].to_numpy()
    CT["established"] = CT["bh"] & (CT["t_net_DISC"] > 2.5) & (CT["net_CONF"] > 0) & (CT["t_net_CONF"] > 1.5)
    return CT


# ------------------------------------------------------------------ portfolio
def rule_trades(A, rule, per):
    pdef, ld, rsp, h, side = rule
    g = A[(A["kind"] == "event") & (A["pop"] == "PRIMARY") & (~A["own_news"].astype(bool)) & (A["def"] == pdef) & (A["dir"] == ld)
          & (A["period"] == per)]
    if rsp != "ALL":
        g = g[g["resp"] == rsp]
    gross, net = trade_vals(g, h, side)
    g = g.assign(net=net, gross=gross)
    return g[np.isfinite(g["net"])]


def simulate(T, h, sessions, sizing):
    """T trades with columns j,net(bps),agap,corr. Booked on exit day j+hd. returns daily pnl series (fraction of capital)."""
    hd = {"D0": 0, "C1": 1, "C5": 5, "M1030": 0, "M1200": 0, "M1555": 0}[h]
    pnl = np.zeros(len(sessions))
    inmkt = np.zeros(len(sessions), bool)
    pos = {s: k for k, s in enumerate(sessions)}
    open_exits = []
    ntr = 0
    T = T.assign(agap=T["G"].abs()).sort_values(["j", "agap", "corr"], ascending=[True, False, False])
    for j, g in T.groupby("j", sort=True):
        open_exits = [x for x in open_exits if x >= j]
        slots = 5 - len(open_exits)
        if slots <= 0:
            continue
        take = g.head(slots)
        k = len(take)
        w = 1.0 / 5 if sizing == "fixed 1/5" else 1.0 / (k * (hd + 1))
        for net in take["net"].to_numpy():
            if j + hd in pos:
                pnl[pos[j + hd]] += w * net / 1e4
            open_exits.append(j + hd)
            ntr += 1
        for d in range(j, j + hd + 1):
            if d in pos:
                inmkt[pos[d]] = True
    return pnl, inmkt, ntr


def perf(pnl, inmkt, ntr):
    n = len(pnl)
    eq = np.cumprod(1 + pnl)
    dd = eq / np.maximum.accumulate(eq) - 1
    sd = pnl.std(ddof=1)
    return dict(trades=ntr, days_in_market=int(inmkt.sum()), sessions=n, ann_arith=pnl.mean() * 252,
                ann_compound=eq[-1] ** (252 / n) - 1, sharpe=pnl.mean() / sd * math.sqrt(252) if sd > 0 else np.nan,
                max_dd=dd.min(), worst_day=pnl.min(), best_day=pnl.max())


# ------------------------------------------------------------------ report
def f1(x, d=1):
    return "nan" if pd.isna(x) else f"{x:+.{d}f}"


def tt(x):
    return "nan" if pd.isna(x) else f"{x:.2f}"


def stage_analyze():
    P = load_panel_arrays()
    E, A = build_trades()
    fun = json.loads((cdir("") / "funnel.json").read_text())
    cal = P["cal"]
    L = []
    W = L.append
    # coverage
    ev = A[A["kind"] == "event"]
    cov = ev.groupby("pop")["has_min"].mean()
    ypc = pd.read_csv(RES / "collateral_events_per_year.csv")
    # cells
    CTp = add_bh(pd.concat([cell_table(A, "PRIMARY"), cell_table(A, "NO8K")], ignore_index=True))
    CTp.to_csv(RES / "collateral_cells.csv", index=False)
    surv = CTp[CTp["bh"]]
    # headline
    head = []
    for pop in ("PRIMARY", "NO8K"):
        for pdef in ("corr", "sic"):
            for ld in ("down", "up"):
                for side in SIDES:
                    r = CTp[(CTp["pop"] == pop) & (CTp["peerdef"] == pdef) & (CTp["leader"] == ld) & (CTp["resp"] == "ALL")
                            & (CTp["horizon"] == "M1555") & (CTp["side"] == side)].iloc[0]
                    head.append(r)
    H = pd.DataFrame(head)
    H.to_csv(RES / "collateral_headline.csv", index=False)
    # all-horizon continuation view (gross) for PRIMARY, corr, ALL
    # own_news exploratory
    own = []
    for pdef in ("corr", "sic"):
        for ld in ("down", "up"):
            for ow in (True, False):
                g = A[(A["kind"] == "event") & (A["pop"] == "PRIMARY") & (A["def"] == pdef) & (A["dir"] == ld) &
                      (A["own_news"].astype(bool) == ow)]
                for per in ("DISC", "CONF"):
                    gg = g[g["period"] == per]
                    gross, net = trade_vals(gg, "M1555", "CONT")
                    sg, sn = stat(gross, gg["j"]), stat(net, gg["j"])
                    own.append(dict(peerdef=pdef, leader=ld, own_news=ow, period=per, n=sg["n"], gross_cont=sg["mean"],
                                    t_gross=sg["t"]))
    OW = pd.DataFrame(own)
    OW.to_csv(RES / "collateral_ownnews_EXPLORATORY.csv", index=False)
    # placebo
    pl = []
    for ld in ("down", "up"):
        for kind, pdd in (("event", A[(A["kind"] == "event") & (A["pop"] == "PRIMARY") & (A["def"] == "corr")]),
                          ("placebo", A[A["kind"] == "placebo"])):
            d0 = pdd[(~pdd["own_news"].astype(bool)) & (pdd["dir"] == ld)]
            for per in ("DISC", "CONF"):
                dd = d0[d0["period"] == per]
                for h in HOR:
                    gross, _ = trade_vals(dd, h, "CONT")
                    s = stat(gross, dd["j"])
                    pl.append(dict(kind=kind, leader=ld, period=per, horizon=h, n=s["n"], days=s["days"], gross_cont=s["mean"], t=s["t"]))
    PL = pd.DataFrame(pl)
    PL.to_csv(RES / "collateral_placebo.csv", index=False)
    # events per year, peers count
    npeer = ev[(ev["def"] == "corr") & (ev["pop"] == "PRIMARY")].groupby("eid").size()
    nsic = ev[(ev["def"] == "sic") & (ev["pop"] == "PRIMARY")].groupby("eid").size()
    Ep = E[E["pop"] == "PRIMARY"].copy()
    Ep["n_corr"] = Ep["eid"].map(npeer).fillna(0)
    Ep["n_sic"] = Ep["eid"].map(nsic).fillna(0)
    Es = E[E["pop"] == "NO8K"].copy()
    Es["n_corr"] = Es["eid"].map(ev[(ev["def"] == "corr") & (ev["pop"] == "NO8K")].groupby("eid").size()).fillna(0)
    # leader own
    lead = Ep.groupby(["dir", "period"]).apply(lambda g: pd.Series(stat(g["s_M1555"], g["j"]))).reset_index()
    lead.to_csv(RES / "collateral_leader_own.csv", index=False)
    # horizon profile (PRIMARY, corr, ALL, no own news)
    prof = CTp[(CTp["pop"] == "PRIMARY") & (CTp["resp"] == "ALL") & (CTp["side"] == "CONT")][
        ["peerdef", "leader", "horizon", "n_DISC", "gross_DISC", "net_DISC", "t_net_DISC", "n_CONF", "gross_CONF", "net_CONF", "t_net_CONF"]]
    prof.to_csv(RES / "collateral_horizon_profile.csv", index=False)
    # response shares
    shares = ev[(ev["pop"] == "PRIMARY") & (ev["def"] == "corr")].groupby(["dir", "resp"]).size().unstack(fill_value=0)
    # portfolio
    sessions = [k for k in range(cal.S) if cal.sdates[k] >= SPLIT.date() and np.isfinite(P["O"][P["sp"], k])]
    selected = CTp[CTp["bh"] & (CTp["pop"] == "PRIMARY")].sort_values("t_net_DISC", ascending=False)
    flag = "BH survivors in DISC"
    if len(selected) < 2:
        fb = CTp[(CTp["pop"] == "PRIMARY") & CTp["testable"] & ~CTp["bh"]].sort_values("t_net_DISC", ascending=False)
        selected = pd.concat([selected, fb]).head(2)
        flag = "FEWER THAN TWO BH SURVIVORS: filled with the top DISC net-t cells (not significant after BH; illustration only)"
    selected = selected.head(2)
    sim = []
    for r in selected.itertuples():
        rule = (r.peerdef, r.leader, r.resp, r.horizon, r.side)
        Tc = rule_trades(A, rule, "CONF")
        for sz in ("fixed 1/5", "split among entries"):
            pnl, inm, ntr = simulate(Tc, r.horizon, sessions, sz)
            d = perf(pnl, inm, ntr)
            d.update(rule=" / ".join(rule), sizing=sz, t_net_DISC=r.t_net_DISC, bh=r.bh)
            sim.append(d)
    SIM = pd.DataFrame(sim)
    SIM.to_csv(RES / "collateral_portfolio.csv", index=False)
    # illustrative table: 10 largest |gap| primary events 2025-2026
    ill = Ep[Ep["date"] >= pd.Timestamp("2025-01-01")].assign(ag=lambda d: d["G"].abs()).sort_values("ag", ascending=False).head(10)
    ILL = []
    for e in ill.itertuples():
        pp = ev[(ev["eid"] == e.eid) & (ev["def"] == "corr")].sort_values("rank")
        ILL.append(dict(leader=e.sym, date=str(e.date.date()), gap=f"{e.G * 1e2:+.1f}%", leader_0935_1555=f"{e.r_M1555 * 1e2:+.1f}%",
                        peers="; ".join(f"{r.sym} ({r.g_p * 1e2:+.1f}% gap, {r.r_M1555 * 1e2:+.1f}% 09:35->15:55)" for r in pp.itertuples()
                                        if np.isfinite(r.r_M1555))))
    ILL = pd.DataFrame(ILL)
    ILL.to_csv(RES / "collateral_top10_illustrative.csv", index=False)
    # ---------------- text
    W("# Collateral-damage event study (leader gaps on 8-K news; do peers continue or revert?)\n")
    W("Generated by `scripts/collateral_study.py`. Design, parameters and cost model are in the script docstring (fixed before any return "
      "was computed). Nothing here was tuned after seeing returns; anything extra is labelled EXPLORATORY.\n")
    W("## Funnel\n")
    for k, v in fun.items():
        W(f"- {k}: {v:,}" if isinstance(v, int) else f"- {k}: {v}")
    W(f"\nMinute-bar coverage of peer rows (09:35 and 15:55 prices found): PRIMARY {cov.get('PRIMARY', np.nan):.3f}, NO8K {cov.get('NO8K', np.nan):.3f}.\n")
    W("## Leader events per year (all events, before sampling)\n")
    W("| year | PRIMARY (with 8-K) | NO8K (no 8-K) |\n|---|---|---|")
    for r in ypc.itertuples():
        W(f"| {r.year} | {r.PRIMARY_all} | {r.NO8K_all} |")
    W(f"\nQualifying peers per PRIMARY event (after assigning shared peers to the largest-|gap| leader): correlation definition median "
      f"{Ep['n_corr'].median():.0f} (mean {Ep['n_corr'].mean():.1f}, share with 0 peers {(Ep['n_corr'] == 0).mean():.2f}); SIC median "
      f"{Ep['n_sic'].median():.0f} (mean {Ep['n_sic'].mean():.1f}). NO8K sample (correlation) median {Es['n_corr'].median():.0f}.\n")
    W("Peer response to the leader gap (PRIMARY, correlation peers, all peers): \n")
    W(shares.to_markdown() if hasattr(shares, "to_markdown") and _has_tab() else shares.to_string())
    W("\n## Leader's own 09:35 -> 15:55 (signed in its gap direction, abnormal, gross bps)\n")
    W("| gap | period | N | mean bps | t |\n|---|---|---|---|---|")
    for r in lead.itertuples():
        W(f"| {r.dir} | {r.period} | {int(r.n)} | {f1(r.mean)} | {tt(r.t)} |")
    W("\n## Headline: peers excluding own news, 09:35 -> 15:55, all responses\n")
    W("Gross = SPY-abnormal return in the TRADE direction (CONT = same direction as the leader's gap: short peers after a down-gap, "
      "long after an up-gap; REV = against). Net = gross minus costs (1.5 x median spread + 2 bps, + 5 bps if short). t clustered by day.\n")
    W("| pop | peers | leader | trade | N disc | gross disc | net disc | t disc | N conf | gross conf | net conf | t conf |\n|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in H.itertuples():
        W(f"| {r.pop} | {r.peerdef} | {r.leader} | {r.side} | {r.n_DISC} | {f1(r.gross_DISC)} | {f1(r.net_DISC)} | {tt(r.t_net_DISC)} | "
          f"{r.n_CONF} | {f1(r.gross_CONF)} | {f1(r.net_CONF)} | {tt(r.t_net_CONF)} |")
    W("\n## Horizon profile, PRIMARY, CONT side, all responses, peers excl. own news (bps)\n")
    W("| peers | leader | horizon | N disc | gross disc | net disc | t disc | N conf | gross conf | net conf | t conf |\n|---|---|---|---|---|---|---|---|---|---|---|")
    for r in prof.itertuples():
        W(f"| {r.peerdef} | {r.leader} | {r.horizon} | {r.n_DISC} | {f1(r.gross_DISC)} | {f1(r.net_DISC)} | {tt(r.t_net_DISC)} | "
          f"{r.n_CONF} | {f1(r.gross_CONF)} | {f1(r.net_CONF)} | {tt(r.t_net_CONF)} |")
    W("\n## Cell selection\n")
    for pop in ("PRIMARY", "NO8K"):
        c = CTp[CTp["pop"] == pop]
        nt = int(c["testable"].sum())
        W(f"- {pop}: {len(c)} cells in the family (peer def x leader dir x response x horizon x side); testable in DISC (N>=100, >=30 day clusters, "
          f"net>0): {nt}; BH survivors at 10%: {int(c['bh'].sum())}; expected false positives at t>2.5 (p=0.0062) among testable: {nt * 0.0062:.1f}; "
          f"cells with DISC net t > 2.5: {int((c['t_net_DISC'] > 2.5).sum())}; established (bar met): {int(c['established'].sum())}.")
    W("\nDiscovery survivors (BH 10%) and their confirmation result:\n")
    W("| pop | peers | leader | resp | horizon | side | N disc | net disc | t disc | N conf | net conf | t conf | established |\n|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in surv.sort_values("t_net_DISC", ascending=False).itertuples():
        W(f"| {r.pop} | {r.peerdef} | {r.leader} | {r.resp} | {r.horizon} | {r.side} | {r.n_DISC} | {f1(r.net_DISC)} | {tt(r.t_net_DISC)} | "
          f"{r.n_CONF} | {f1(r.net_CONF)} | {tt(r.t_net_CONF)} | {r.established} |")
    if not len(surv):
        W("| (no survivors) | | | | | | | | | | | | |")
    W("\nTop 10 DISC cells by net t (for context; PRIMARY and NO8K, all cells incl. non-survivors):\n")
    W("| pop | peers | leader | resp | horizon | side | N disc | gross disc | net disc | t disc | N conf | net conf | t conf |\n|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in CTp[CTp["testable"]].sort_values("t_net_DISC", ascending=False).head(10).itertuples():
        W(f"| {r.pop} | {r.peerdef} | {r.leader} | {r.resp} | {r.horizon} | {r.side} | {r.n_DISC} | {f1(r.gross_DISC)} | {f1(r.net_DISC)} | "
          f"{tt(r.t_net_DISC)} | {r.n_CONF} | {f1(r.net_CONF)} | {tt(r.t_net_CONF)} |")
    W("\n## Placebo (PRIMARY, correlation peers, CONT sign convention, gross bps; leader moved to a random quiet day of the same year)\n")
    W("| leader dir | period | horizon | real gross | real t | real N | placebo gross | placebo t | placebo N |\n|---|---|---|---|---|---|---|---|---|")
    for ld in ("down", "up"):
        for per in ("DISC", "CONF"):
            for h in HOR:
                a = PL[(PL.kind == "event") & (PL.leader == ld) & (PL.period == per) & (PL.horizon == h)].iloc[0]
                b = PL[(PL.kind == "placebo") & (PL.leader == ld) & (PL.period == per) & (PL.horizon == h)].iloc[0]
                W(f"| {ld} | {per} | {h} | {f1(a.gross_cont)} | {tt(a.t)} | {int(a.n)} | {f1(b.gross_cont)} | {tt(b.t)} | {int(b.n)} |")
    W("\n## Portfolio simulation (CONFIRMATION only)\n")
    W(f"Rule selection: {flag}. <=5 positions per day (ranked by leader |gap|, then correlation), no leverage; annualised over all "
      "confirmation sessions (idle days count as zero); multi-day horizons are booked on the exit day.\n")
    if len(SIM):
        W("| rule (peers / leader / response / horizon / side) | sizing | trades | days in market | ann arith | ann compound | Sharpe | max DD | worst day | t net disc |\n|---|---|---|---|---|---|---|---|---|---|")
        for r in SIM.itertuples():
            W(f"| {r.rule} | {r.sizing} | {r.trades} | {r.days_in_market}/{r.sessions} | {r.ann_arith * 100:+.1f}% | {r.ann_compound * 100:+.1f}% | "
              f"{r.sharpe:.2f} | {r.max_dd * 100:.1f}% | {r.worst_day * 100:.2f}% | {tt(r.t_net_DISC)} |")
    W("\n## Illustrative: 10 largest-|gap| PRIMARY leader events of 2025-2026 (correlation peers; no selection)\n")
    W("| leader | date | gap | leader 09:35->15:55 | peers (own gap, 09:35->15:55 abnormal) |\n|---|---|---|---|---|")
    for r in ILL.itertuples():
        W(f"| {r.leader} | {r.date} | {r.gap} | {r.leader_0935_1555} | {r.peers} |")
    W("\n## EXPLORATORY: peers with own news (correlation/SIC, M1555, CONT gross bps)\n")
    W("| peers | leader | own_news | period | N | gross | t |\n|---|---|---|---|---|---|---|")
    for r in OW.itertuples():
        W(f"| {r.peerdef} | {r.leader} | {r.own_news} | {r.period} | {r.n} | {f1(r.gross_cont)} | {tt(r.t_gross)} |")
    W("\n## Caveats\n")
    W("- Survivorship: only currently listed tickers with 8-K/SEC metadata on disk; delisted names are missing from leaders and peers.\n"
      "- The confirmation period (2024-2026) was already seen in earlier project studies (gap fade, EDGAR), so it is not a pristine out-of-sample.\n"
      "- Correlation peers are statistical co-movers, not supply-chain/competitor links; SIC peers are coarse (3-digit SIC from SEC metadata).\n"
      "- Fills at minute-bar prices (open of 09:35 bar, close of exit bar) with no market impact, no queue/latency; borrow availability for shorts is assumed. "
      "Spreads come from the gap-fade quote sample (gap-day stocks), the 4-7% gap-bucket median, 15:55 spreads for closes; peers on a quiet day may be tighter or wider.\n"
      "- Prices are split/dividend adjusted (adjustment=all): price and dollar-volume filters use adjusted values, which are conservative for old years.\n"
      "- NO8K is a seeded year-stratified sample (complement of PRIMARY); 'no 8-K' is not 'no news'.\n"
      "- Peer assignment: a peer listed by several same-day leaders goes to the largest |gap| leader; smaller same-day leaders can themselves be peers.\n"
      "- Daily-bar horizons D0 uses the daily open print (not executable); C1/C5 enter at the close of day 0 (MOC).\n"
      "- Borrow is applied as a flat 5 bps per short trade.\n")
    (RES / "collateral.md").write_text("\n".join(L) + "\n")
    log("report written")


def _has_tab():
    try:
        import tabulate  # noqa: F401
        return True
    except ImportError:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["all", "prep", "minute", "analyze"])
    a = ap.parse_args()
    st = {"prep": stage_prep, "minute": stage_minute, "analyze": stage_analyze}
    for s in ["prep", "minute", "analyze"] if a.stage == "all" else [a.stage]:
        st[s]()


if __name__ == "__main__":
    main()
