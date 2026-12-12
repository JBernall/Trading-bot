#!/usr/bin/env python
"""Collateral-damage study with ECONOMIC links (LLM-written supplier/customer/competitor/ecosystem links) instead of statistical peers.

    .venv/bin/python scripts/collateral_links_study.py --stage all      # prep -> minute -> analyze
Only Alpaca's data API is contacted (GET, via nes.get_json, credentials via nes.load_creds, never printed); never sec.gov.
Reuses (read-only) the daily panel / gap / 8-K labelling / correlation-beta machinery and 1-minute caches of scripts/collateral_study.py;
missing symbol-days go to data/collateral/links_cache/.  Outputs: results/collateral_links.md, results/collateral_links_*.csv.

PRE-SPECIFIED DESIGN (fixed before any return was computed)
 Leader events: leaders of data/collateral/links_llm.csv; |abnormal overnight gap| (stock gap - SPY gap, adjusted daily bars) >= 4%,
   prior close >= 10, 2019-01-01..latest day of the cache. Two populations reported separately: pre-open 8-K ("8K", collateral_study NEWS
   labelling: accepted after the prior close, before the open) and "NO8K". ("ALL" = both, shown for convenience.)
 Linked names for an event in year Y: rows with since_year <= Y, expected_sign != 0; a name linked from several leaders that day goes to
   the largest-|gap| leader; names with their own pre-open 8-K are excluded from the primary analysis. Sanity filter (mine): linked name
   must have finite open/gap and prior close >= 5.
 Expected direction = sign(leader gap) * expected_sign; every return is SPY-abnormal and signed by it (positive = moved as the link predicts).
 Measures: (1) overnight abnormal gap in the expected direction; (2) 09:35 bar open -> close of bar 15:55 / 10:30 / 12:00;
   (3) daily open->close day 0 (D0), close0->close+1 (C1), close0->close+5 (C5).
 Breakdowns: relation, strength (3 vs 1-2), leader direction, response class at the open vs the correlation-beta expectation exactly as in
   collateral_study (UNDER/IN-LINE/OVER), leader |gap| bucket 4-7/7-12/>12.
 Costs (bps round trip) = 1.5 x (0.5 x entry spread + 0.5 x exit spread) + 2 fees; spread = median quoted spread of results/gap_fade_spreads.csv
   (4-7% bucket, period DISC/CONF, liquidity bucket from the name's 20d median dollar volume: >100M, 25-100M, else 5-25M); s0935 for 09:35 and
   open entries/exits, s1555 for 15:55 and close entries/exits. Short: +5 bps intraday (D0, M*), +3 bps per session held for C1 (1) / C5 (5).
 Split DISC < 2024-01-01 <= CONF; SE clustered by leader-event day; cell family = pop x {ALL, 4 relations, 2 strength levels, 2 directions,
   3 response classes, 3 gap buckets} x 6 horizons x 2 sides (EXP = trade in expected direction, REV = against); testable in DISC: N>=100,
   >=30 day clusters, net>0; one-sided p of net t; Benjamini-Hochberg 10% (per population).  ESTABLISHED = DISC net t > 2.5 and CONF net > 0, t > 1.5.
 PRIMARY RULE: all relations, expected_sign != 0, strength >= 2, EXP side, 09:35 -> 15:55, no own news.
 SECONDARY RULE: same but REV side, only names classed OVER.
 Placebo: each leader event is moved to a random non-event day of the same leader in the same year (|gap| < 2%, no 8-K, prior close >= 10);
   the same linked names/signs (sign of the real event) are measured there.
 Look-ahead control: primary table restricted to events >= 2026-07-01; and long-standing links (since_year 2018) vs later ones.
"""
import argparse
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collateral_study as cs  # noqa: E402

ees, gns, nes = cs.ees, cs.gns, cs.nes
ROOT, RES, CD, log = cs.ROOT, cs.RES, cs.CD, cs.log
LC = CD / "links_cache"
LC.mkdir(parents=True, exist_ok=True)
SPLIT = cs.SPLIT
CUTOFF = pd.Timestamp("2026-07-01")
GAP_MIN, LEAD_PX, LINK_PX = 0.04, 10.0, 5.0
HOR = ["D0", "C1", "C5", "M1030", "M1200", "M1555"]
SIDES = ["EXP", "REV"]
SEED = 7


# ------------------------------------------------------------------ prep
def stage_prep():
    P = cs.load_panel_arrays()
    cal, syms, si = P["cal"], P["syms"], P["si"]
    O, C, G, dv20, prevC, news, sp = P["O"], P["C"], P["G"], P["dv20"], P["prevC"], P["news"], P["sp"]
    S = cal.S
    fin = np.isfinite(O) & np.isfinite(G) & P["inwin"][None, :]
    links = pd.read_csv(CD / "links_llm.csv")
    fun = {"links in file": len(links), "leaders in file": links["leader"].nunique()}
    lead = [s for s in links["leader"].unique() if s in si]
    fun["leaders found in daily panel"] = len(lead)
    fun["linked tickers in file / found in panel"] = f'{links["linked"].nunique()} / {links["linked"].isin(si).sum() and links.drop_duplicates("linked")["linked"].isin(si).sum()}'
    rows = []
    n_ld = 0
    for s in lead:
        i = si[s]
        m0 = fin[i] & (np.abs(G[i]) >= GAP_MIN)
        n_ld += int(m0.sum())
        m = m0 & (prevC[i] >= LEAD_PX)
        for j in np.nonzero(m)[0]:
            rows.append((i, j, s, G[i, j], news[i, j], dv20[i, j]))
    fun["leader-days with |abn gap| >= 4%"] = n_ld
    E = pd.DataFrame(rows, columns=["i", "j", "sym", "G", "news", "dv20"])
    fun["  and prior close >= 10 (= leader events)"] = len(E)
    fun["  of which with pre-open 8-K"] = int(E["news"].sum())
    fun["  of which without"] = int((~E["news"]).sum())
    E["date"] = pd.to_datetime(pd.Series(cal.sdates[E["j"].to_numpy()])).to_numpy()
    E["year"] = E["date"].dt.year
    E["dir"] = np.where(E["G"] > 0, "up", "down")
    E["pop"] = np.where(E["news"], "8K", "NO8K")
    E["period"] = np.where(E["date"] < SPLIT, "DISC", "CONF")
    E["agap"] = E["G"].abs()
    E["bucket"] = pd.cut(E["agap"], [0.04, 0.07, 0.12, 9], right=False, labels=["4-7%", "7-12%", ">12%"]).astype(str)
    E["eid"] = np.arange(len(E))
    # link rows
    R = E.merge(links.rename(columns={"leader": "sym"}), on="sym")
    fun["event x link rows"] = len(R)
    R = R[R["since_year"] <= R["year"]]
    fun["  with since_year <= event year"] = len(R)
    R = R[R["expected_sign"] != 0]
    fun["  with expected_sign != 0"] = len(R)
    R = R[R["linked"].isin(si) & (R["linked"] != R["sym"])]
    R["pi"] = R["linked"].map(si)
    fun["  linked ticker in panel, not the leader"] = len(R)
    jj, pi = R["j"].to_numpy(), R["pi"].to_numpy()
    ok = fin[pi, jj] & (prevC[pi, jj] >= LINK_PX)
    R = R[ok]
    fun["  linked name has finite open/gap and prior close >= 5"] = len(R)
    R = R.sort_values(["j", "pi", "agap"], ascending=[True, True, False]).drop_duplicates(["j", "pi"], keep="first")
    fun["  after assigning shared linked names to the largest-|gap| leader"] = len(R)
    R["kind"] = "event"
    R["own_news"] = news[R["pi"], R["j"]]
    fun["  excluded: own pre-open 8-K"] = int(R["own_news"].sum())
    fun["  = primary-analysis rows (any strength)"] = int((~R["own_news"]).sum())
    fun["  of which strength >= 2"] = int(((~R["own_news"]) & (R["strength"] >= 2)).sum())
    # linked name is itself a leader event that day
    lead_today = set(zip(E["i"], E["j"]))
    R["lead_today"] = [(a, b) in lead_today for a, b in zip(R["pi"], R["j"])]
    # beta / response class (correlation-beta expectation as in collateral_study)
    PR = cs.Peers(P)
    beta = np.full(len(R), np.nan)
    R = R.reset_index(drop=True)
    for (i, j), g in R.groupby(["i", "j"]):
        if j - cs.WIN - 1 < 0:
            continue
        ci = g["pi"].to_numpy()
        corr, b, n = PR.stats(i, j, ci)
        b = np.where(n >= cs.MINOBS, b, np.nan)
        beta[g.index.to_numpy()] = b
    R["beta"] = beta
    # placebo days
    rng = np.random.default_rng(SEED)
    yrs = np.array([d.year for d in cal.sdates])
    qd = fin & (np.abs(G) < cs.PLACEBO_MAXGAP) & ~news & (prevC >= LEAD_PX)
    plc = {}
    nop = 0
    for e in E.itertuples():
        days = np.nonzero(qd[e.i] & (yrs == e.year))[0]
        if len(days):
            plc[e.eid] = int(rng.choice(days))
        else:
            nop += 1
    fun["events without a placebo day"] = nop
    Q = R[R["eid"].isin(plc)].copy()
    Q["j"] = Q["eid"].map(plc)
    jj, pi = Q["j"].to_numpy(), Q["pi"].to_numpy()
    ok = fin[pi, jj] & (prevC[pi, jj] >= LINK_PX)
    Q = Q[ok].copy()
    Q["kind"] = "placebo"
    Q["own_news"] = news[Q["pi"], Q["j"]]
    Q["lead_today"] = False
    Q["beta"] = np.nan
    fun["placebo rows (finite data on the placebo day)"] = len(Q)
    A = pd.concat([R, Q], ignore_index=True)
    # leader gap that applies to the row (placebo: the leader's gap on the placebo day is small, sign copied from the real event)
    j, p = A["j"].to_numpy(), A["pi"].to_numpy()
    A["sym_l"] = A["linked"]
    A["date"] = pd.to_datetime(pd.Series(cal.sdates[j])).to_numpy()
    A["period"] = np.where(A["date"] < SPLIT, "DISC", "CONF")
    A["g_p"] = G[p, j]
    A["dv20_p"] = dv20[p, j]
    A["edir"] = np.where(A["G"] > 0, 1.0, -1.0) * A["expected_sign"]
    spO, spC = O[sp], C[sp]

    def ar(a, b):
        with np.errstate(invalid="ignore", divide="ignore"):
            return a / b - 1

    A["r_D0"] = ar(C[p, j], O[p, j]) - ar(spC[j], spO[j])
    for h, nm in ((1, "C1"), (5, "C5")):
        jh = np.minimum(j + h, S - 1)
        A["r_" + nm] = np.where((j + h) < S, ar(C[p, jh], C[p, j]) - ar(spC[jh], spC[j]), np.nan)
    exp_g = A["beta"] * A["G"]
    g, x = A["g_p"].to_numpy(), exp_g.to_numpy()
    A["resp"] = np.where(~np.isfinite(x) | ~np.isfinite(g), "NA",
                         np.where((np.sign(g) != np.sign(x)) | (np.abs(g) < 0.5 * np.abs(x)), "UNDER",
                                  np.where(np.abs(g) > 1.5 * np.abs(x), "OVER", "IN-LINE")))
    A = A.rename(columns={"sym": "leader"}).drop(columns=["sym_l"])
    E.to_csv(LC / "events.csv.gz", index=False)
    A.to_csv(LC / "rows.csv.gz", index=False)
    need = A.loc[~A["own_news"], ["linked", "j"]].rename(columns={"linked": "sym"}).drop_duplicates()
    need.to_csv(LC / "needs.csv.gz", index=False)
    fun["unique (symbol, day) needing minute features"] = len(need)
    fun["days"] = int(need["j"].nunique())
    (LC / "funnel.json").write_text(json.dumps(fun, indent=1, default=str))
    for k, v in fun.items():
        log(f"{k}: {v}")


# ------------------------------------------------------------------ minute
def stage_minute():
    cal = ees.Cal()
    need = pd.read_csv(LC / "needs.csv.gz")
    have = set()
    for f in sorted((CD / "feat").glob("*.csv.gz")) + sorted(LC.glob("f_*.csv.gz")):
        d = pd.read_csv(f, usecols=["j", "sym", "nb"])
        have |= set(zip(d["j"], d["sym"]))
    miss = need[[(j, s) not in have for j, s in zip(need["j"], need["sym"])]]
    log(f"needed symbol-days {len(need):,}; missing from existing caches {len(miss):,}")
    # 1) reuse older minute caches (read-only) for missing symbol-days
    ru = LC / "reused_links.csv.gz"
    if not ru.exists():
        days = sorted(miss["j"].unique())

        def scan(j):
            d = str(cal.sdates[j])
            want = set(miss.loc[miss["j"] == j, "sym"]) | {"SPY"}
            out = []
            for dr in cs.OLD_MIN:
                for f in dr.glob(f"{d}_*.csv.gz"):
                    try:
                        df = pd.read_csv(f, usecols=["sym", "t", "o", "c", "v"])
                    except Exception:
                        continue
                    if not len(df):
                        continue
                    df["t"] = nes.to_ns(pd.to_datetime(df["t"], utc=True))
                    for r in cs.feats_from_df(df, int(cal.so[j]), want):
                        r["j"] = j
                        out.append(r)
            return out

        rows = []
        with ThreadPoolExecutor(4) as ex:
            for k, o in enumerate(ex.map(scan, days)):
                rows += o
                if (k + 1) % 200 == 0:
                    log(f"reuse scan {k + 1}/{len(days)}")
        R = pd.DataFrame(rows, columns=cs.FEATC + ["sym", "j"])
        R = R.sort_values(["j", "sym", "nb"], ascending=[True, True, False]).drop_duplicates(["j", "sym"])
        R.to_csv(ru, index=False, compression="gzip")
        log(f"reused from older caches: {len(R):,}")
    R = pd.read_csv(ru)
    have |= set(zip(R["j"], R["sym"]))
    # 2) download the rest (chunks of 20 symbols/day, SPY added when that day's SPY is not available anywhere)
    jobs = []
    for j, g in miss.groupby("j"):
        todo = sorted(s for s in set(g["sym"]) - {"SPY"} if (j, s) not in have)
        for i in range(0, len(todo), 20):
            ch = todo[i:i + 20]
            if (j, "SPY") not in have:
                ch = ["SPY"] + ch
            p = LC / f"f_{cal.sdates[j]}_{hashlib.md5(','.join(ch).encode()).hexdigest()[:10]}.csv.gz"
            if not p.exists():
                jobs.append((j, ch, p))
    log(f"minute chunks to download: {len(jobs)}")
    nes.LIM = nes.Limiter(185)

    def go(x):
        j, ch, p = x
        s, e = pd.Timestamp(int(cal.so[j]), tz="UTC"), pd.Timestamp(int(cal.sc[j]), tz="UTC")
        try:
            rows = cs.fetch_multi(ch, s, e)
        except nes.ApiError as err:
            log("minute fail", p.name, err)
            return
        df = pd.DataFrame(rows, columns=["sym", "t", "o", "c", "v"])
        if len(df):
            df["t"] = nes.to_ns(pd.to_datetime(df["t"], utc=True))
        res = cs.feats_from_df(df, int(cal.so[j]), set(ch)) if len(df) else []
        out = pd.DataFrame(res, columns=cs.FEATC + ["sym"])
        for s_ in ch:
            if s_ not in set(out["sym"]):
                out.loc[len(out)] = dict(sym=s_, nb=0, v5=0.0)
        out["j"] = j
        out.to_csv(p, index=False, compression="gzip")

    with ThreadPoolExecutor(6) as ex:
        for i, _ in enumerate(ex.map(go, jobs)):
            if (i + 1) % 200 == 0:
                log(f"minute chunks {i + 1}/{len(jobs)}")
    log("minute stage finished")


def load_all_feat():
    parts = [pd.read_csv(f) for f in sorted((CD / "feat").glob("*.csv.gz"))]
    parts += [pd.read_csv(f) for f in sorted(LC.glob("f_*.csv.gz"))] + [pd.read_csv(LC / "reused_links.csv.gz")]
    F = pd.concat(parts, ignore_index=True)
    F = F.sort_values(["j", "sym", "nb"], ascending=[True, True, False]).drop_duplicates(["j", "sym"])
    return F.set_index(["j", "sym"])


# ------------------------------------------------------------------ trades
def build():
    E = pd.read_csv(LC / "events.csv.gz", parse_dates=["date"])
    A = pd.read_csv(LC / "rows.csv.gz", parse_dates=["date"], keep_default_na=False, na_values=[""])
    A["own_news"] = A["own_news"].astype(bool)
    A["lead_today"] = A["lead_today"].astype(bool)
    A["resp"] = A["resp"].fillna("NA")
    F = load_all_feat()
    SP = cs.load_spreads()
    A["liq"] = np.where(A["dv20_p"] >= 100e6, ">100M", np.where(A["dv20_p"] >= 25e6, "25-100M", "5-25M"))
    s0935 = np.array([SP[(p, l)][0] for p, l in zip(A["period"], A["liq"])])
    s1555 = np.array([SP[(p, l)][1] for p, l in zip(A["period"], A["liq"])])
    sj, jj = A["linked"].to_numpy(), A["j"].to_numpy()

    def lk(col):
        return F[col].reindex(pd.MultiIndex.from_arrays([jj, sj])).to_numpy()

    def spy(col):
        return F[col].xs("SPY", level="sym").reindex(jj).to_numpy()

    E35, SE35 = lk("e35"), spy("e35")
    with np.errstate(invalid="ignore", divide="ignore"):
        for nm, c in (("M1030", "x1030"), ("M1200", "x1200"), ("M1555", "x1555")):
            A["r_" + nm] = (lk(c) / E35 - 1) - (spy(c) / SE35 - 1)
    A["has_min"] = np.isfinite(A["r_M1555"])
    ent = {"D0": s0935, "C1": s1555, "C5": s1555, "M1030": s0935, "M1200": s0935, "M1555": s0935}
    ext = {"D0": s1555, "C1": s1555, "C5": s1555, "M1030": s0935, "M1200": s0935, "M1555": s1555}
    sess = {"D0": 0, "C1": 1, "C5": 5, "M1030": 0, "M1200": 0, "M1555": 0}
    short_exp = (A["edir"] < 0).to_numpy()
    for h in HOR:
        base = 1.5 * (0.5 * ent[h] + 0.5 * ext[h]) + cs.COMM
        bor = (lambda m: (cs.BORROW * m) if sess[h] == 0 else (3.0 * sess[h] * m))  # noqa: E731
        A["cost_EXP_" + h] = base + bor(short_exp)
        A["cost_REV_" + h] = base + bor(~short_exp)
        A["s_" + h] = A["edir"] * A["r_" + h] * 1e4
    A["s_gap"] = A["edir"] * A["g_p"] * 1e4
    A["strength_c"] = np.where(A["strength"] >= 3, "3", "1-2")
    return E, A


def tv(g, h, side):
    s = g["s_" + h].to_numpy()
    gross = s if side == "EXP" else -s
    return gross, gross - g[f"cost_{side}_{h}"].to_numpy()


def st(g, h, side, minc=30):
    gross, net = tv(g, h, side)
    a, b = cs.stat(gross, g["j"], minc), cs.stat(net, g["j"], minc)
    return dict(n=b["n"], days=b["days"], gross=a["mean"], t_gross=a["t"], net=b["mean"], t_net=b["t"], hit=b["hit"])


def base_rows(A, pop=None, kind="event"):
    d = A[(A["kind"] == kind) & (~A["own_news"])]
    if pop in ("8K", "NO8K"):
        d = d[d["pop"] == pop]
    return d


def two(d, h, side, minc=30):
    out = {}
    for per in ("DISC", "CONF"):
        r = st(d[d["period"] == per], h, side, minc)
        out.update({f"{k}_{per}": v for k, v in r.items()})
    return out


DIMS = [("ALL", None, None), ("relation", "relation", ["supplier", "customer", "competitor", "ecosystem"]),
        ("strength", "strength_c", ["3", "1-2"]), ("leader_dir", "dir", ["down", "up"]),
        ("response", "resp", ["UNDER", "IN-LINE", "OVER"]), ("gap_bucket", "bucket", ["4-7%", "7-12%", ">12%"])]


def cells(A):
    rows = []
    for pop in ("8K", "NO8K"):
        D = base_rows(A, pop)
        for dn, col, levels in DIMS:
            for lv in ([None] if col is None else levels):
                sub = D if col is None else D[D[col] == lv]
                for h in HOR:
                    for side in SIDES:
                        rec = dict(pop=pop, dim=dn, level="ALL" if lv is None else lv, horizon=h, side=side)
                        rec.update(two(sub, h, side))
                        rows.append(rec)
    CT = pd.DataFrame(rows)
    CT["p_DISC"] = [cs.pnorm_sf(t) if np.isfinite(t) else np.nan for t in CT["t_net_DISC"]]
    elig = (CT["n_DISC"] >= 100) & (CT["days_DISC"] >= 30) & (CT["net_DISC"] > 0)
    CT["testable"] = elig
    CT["bh"] = False
    for pop in ("8K", "NO8K"):
        m = (CT["pop"] == pop).to_numpy()
        pp = np.where(elig[m], CT.loc[m, "p_DISC"], 1.0)
        CT.loc[m, "bh"] = cs.bh_survivors(pp) & elig[m].to_numpy()
    CT["established"] = CT["bh"] & (CT["t_net_DISC"] > 2.5) & (CT["net_CONF"] > 0) & (CT["t_net_CONF"] > 1.5)
    return CT


# ------------------------------------------------------------------ report
f1, tt = cs.f1, cs.tt


def rowfmt(label, r):
    return (f"| {label} | {int(r['n_DISC'])} | {f1(r['gross_DISC'])} | {f1(r['net_DISC'])} | {tt(r['t_net_DISC'])} | "
            f"{int(r['n_CONF'])} | {f1(r['gross_CONF'])} | {f1(r['net_CONF'])} | {tt(r['t_net_CONF'])} |")


HDR = ("| {} | N disc | gross disc | net disc | t disc | N conf | gross conf | net conf | t conf |\n|---|---|---|---|---|---|---|---|---|")


def stage_analyze():
    E, A = build()
    fun = json.loads((LC / "funnel.json").read_text())
    L = []
    W = L.append
    ev = A[A["kind"] == "event"]
    prim_mask = lambda d: d[d["strength"] >= 2]  # noqa: E731
    pops = ["8K", "NO8K", "ALL"]
    # events per year
    ypc = E.groupby(["year", "pop"]).size().unstack(fill_value=0)
    nl = ev[~ev["own_news"]].groupby("eid").size()
    Ev = E.copy()
    Ev["n_linked"] = Ev["eid"].map(nl).fillna(0)
    Ev["n_linked_s2"] = Ev["eid"].map(ev[(~ev["own_news"]) & (ev["strength"] >= 2)].groupby("eid").size()).fillna(0)
    ypc["n_events"] = ypc.sum(axis=1)
    ypc["median_linked"] = Ev.groupby("year")["n_linked"].median()
    ypc.to_csv(RES / "collateral_links_events_per_year.csv")
    # (1) gap in the expected direction by relation
    gp = []
    for pop in pops:
        D = base_rows(A, None if pop == "ALL" else pop)
        Pl = base_rows(A, None if pop == "ALL" else pop, "placebo")
        for rel in ["ALL", "supplier", "customer", "competitor", "ecosystem"]:
            for per in ("ALL", "DISC", "CONF"):
                for kind, dd in (("event", D), ("placebo", Pl)):
                    d = dd if rel == "ALL" else dd[dd["relation"] == rel]
                    if per != "ALL":
                        d = d[d["period"] == per]
                    s = cs.stat(d["s_gap"], d["j"])
                    x = d["s_gap"].to_numpy()
                    x = x[np.isfinite(x)]
                    gp.append(dict(pop=pop, relation=rel, period=per, kind=kind, n=s["n"], days=s["days"], mean_bps=s["mean"], t=s["t"],
                                   share_abs_ge1pct=float((np.abs(x) >= 100).mean()) if len(x) else np.nan,
                                   share_exp_dir_ge1pct=float((x >= 100).mean()) if len(x) else np.nan,
                                   share_against_ge1pct=float((x <= -100).mean()) if len(x) else np.nan))
    GP = pd.DataFrame(gp)
    GP.to_csv(RES / "collateral_links_gap.csv", index=False)
    # primary / secondary
    prim, sec = [], []
    for pop in pops:
        D0 = base_rows(A, None if pop == "ALL" else pop)
        D = prim_mask(D0)
        for h in HOR:
            r = dict(rule="PRIMARY", pop=pop, horizon=h, side="EXP")
            r.update(two(D, h, "EXP"))
            prim.append(r)
            DO = D[D["resp"] == "OVER"]
            r = dict(rule="SECONDARY", pop=pop, horizon=h, side="REV")
            r.update(two(DO, h, "REV"))
            sec.append(r)
    PR = pd.DataFrame(prim + sec)
    PR.to_csv(RES / "collateral_links_rules.csv", index=False)
    # cells
    CT = cells(A)
    CT.to_csv(RES / "collateral_links_cells.csv", index=False)
    surv = CT[CT["bh"]].sort_values("t_net_DISC", ascending=False)
    # placebo for the primary rule (gross and net, EXP)
    pl = []
    for pop in pops:
        for kind in ("event", "placebo"):
            D = prim_mask(base_rows(A, None if pop == "ALL" else pop, kind))
            for h in HOR:
                r = dict(pop=pop, kind=kind, horizon=h)
                r.update(two(D, h, "EXP"))
                pl.append(r)
    PL = pd.DataFrame(pl)
    PL.to_csv(RES / "collateral_links_placebo.csv", index=False)
    # post-cutoff
    PC = []
    Dp = ev[(~ev["own_news"]) & (ev["date"] >= CUTOFF)]
    nev_pc = int((E["date"] >= CUTOFF).sum())
    for pop in pops:
        d = prim_mask(Dp if pop == "ALL" else Dp[Dp["pop"] == pop])
        for h in HOR:
            gross, net = tv(d, h, "EXP")
            a, b = cs.stat(gross, d["j"], 8), cs.stat(net, d["j"], 8)
            PC.append(dict(pop=pop, horizon=h, n=b["n"], days=b["days"], gross=a["mean"], net=b["mean"], t_net=b["t"], t_gross=a["t"]))
    PC = pd.DataFrame(PC)
    PC.to_csv(RES / "collateral_links_postcutoff.csv", index=False)
    gpc = []
    for pop in pops:
        d = prim_mask(Dp if pop == "ALL" else Dp[Dp["pop"] == pop])
        s = cs.stat(d["s_gap"], d["j"], 8)
        gpc.append(dict(pop=pop, n=s["n"], gap_exp_bps=s["mean"], t=s["t"]))
    # since_year comparison
    SY = []
    for pop in pops:
        D = prim_mask(base_rows(A, None if pop == "ALL" else pop))
        for lab, d in (("since_year 2018 (long-standing)", D[D["since_year"] == 2018]), ("since_year > 2018", D[D["since_year"] > 2018])):
            for h in ("M1555",):
                r = dict(pop=pop, links=lab, horizon=h)
                r.update(two(d, h, "EXP"))
                s = cs.stat(d["s_gap"], d["j"])
                r["gap_exp_bps"], r["gap_t"], r["gap_n"] = s["mean"], s["t"], s["n"]
                SY.append(r)
    SY = pd.DataFrame(SY)
    SY.to_csv(RES / "collateral_links_since_year.csv", index=False)
    # exploratory: excluding linked names that are themselves leader events that day
    EX = []
    for pop in pops:
        D = prim_mask(base_rows(A, None if pop == "ALL" else pop))
        for lab, d in (("all", D), ("excl. linked names that are leaders that day", D[~D["lead_today"]])):
            r = dict(pop=pop, sample=lab, horizon="M1555")
            r.update(two(d, "M1555", "EXP"))
            EX.append(r)
    EX = pd.DataFrame(EX)
    EX.to_csv(RES / "collateral_links_EXPLORATORY_leadtoday.csv", index=False)
    # illustrative top 10
    top = E[E["date"] >= pd.Timestamp("2025-01-01")].sort_values("agap", ascending=False).head(10)
    ILL = []
    for e in top.itertuples():
        d = ev[(ev["eid"] == e.eid) & (~ev["own_news"])].sort_values(["strength", "linked"], ascending=[False, True])
        for r in d.itertuples():
            ILL.append(dict(leader=e.sym, date=str(e.date.date()), leader_gap=e.G, pop=e.pop, linked=r.linked, relation=r.relation,
                            strength=r.strength, expected_sign=r.expected_sign, linked_gap=r.g_p, signed_gap_bps=r.s_gap,
                            signed_0935_1555_bps=r.s_M1555, resp=r.resp))
    ILL = pd.DataFrame(ILL)
    ILL.to_csv(RES / "collateral_links_top10_illustrative.csv", index=False)

    # ---- text
    W("# Collateral damage with economic links (LLM-written supplier/customer/competitor/ecosystem links)\n")
    W("Generated by `scripts/collateral_links_study.py`; design and cost model are fixed in its docstring before any return was computed. "
      "Returns are SPY-abnormal and signed by the expected direction = sign(leader gap) x expected_sign (positive = moved as the link "
      "predicts). EXP = trade in the expected direction, REV = against. bps unless stated; t clustered by leader-event day. "
      "Anything not in the pre-specified list is labelled EXPLORATORY.\n")
    W("## Funnel\n")
    for k, v in fun.items():
        W(f"- {k}: {v:,}" if isinstance(v, int) else f"- {k}: {v}")
    cov = ev[~ev["own_news"]]["has_min"].mean()
    W(f"\nMinute-bar coverage (09:35 and 15:55 prices found) of primary-analysis rows: {cov:.3f}.\n")
    W("## Leader events per year\n")
    W("| year | with 8-K | without 8-K | total | median linked names per event (after exclusions) |\n|---|---|---|---|---|")
    for r in ypc.reset_index().itertuples():
        W(f"| {r.year} | {r._2 if False else ypc.loc[r.year, '8K']} | {ypc.loc[r.year, 'NO8K']} | {r.n_events} | {r.median_linked:.0f} |")
    W(f"\nMedian linked names per event overall: {Ev['n_linked'].median():.0f} (mean {Ev['n_linked'].mean():.1f}; share of events with 0: "
      f"{(Ev['n_linked'] == 0).mean():.2f}); with strength >= 2: median {Ev['n_linked_s2'].median():.0f}. Events from 2026-07-01: {nev_pc}.\n")
    W("## (1) Did linked names gap in the expected direction at the open? (overnight abnormal gap x expected direction, bps)\n")
    W("Excludes own-news names; all strengths. share = share of names with |gap| >= 1% (any direction) / >= +1% in the expected direction / "
      ">= 1% against. 'placebo' = same names on a random quiet day of the leader.\n")
    W("| pop | relation | period | kind | N | mean bps | t | share |gap|>=1% | share exp >=1% | share against >=1% |\n|---|---|---|---|---|---|---|---|---|---|---|")
    for r in GP[GP["period"].isin(["ALL"])].itertuples():
        W(f"| {r.pop} | {r.relation} | {r.period} | {r.kind} | {r.n} | {f1(r.mean_bps)} | {tt(r.t)} | {r.share_abs_ge1pct:.2f} | "
          f"{r.share_exp_dir_ge1pct:.2f} | {r.share_against_ge1pct:.2f} |")
    W("\nBy period (event rows only):\n")
    W("| pop | relation | period | N | mean bps | t | share |gap|>=1% |\n|---|---|---|---|---|---|---|")
    for r in GP[(GP["period"] != "ALL") & (GP["kind"] == "event")].itertuples():
        W(f"| {r.pop} | {r.relation} | {r.period} | {r.n} | {f1(r.mean_bps)} | {tt(r.t)} | {r.share_abs_ge1pct:.2f} |")
    for rule, title, side in (("PRIMARY", "PRIMARY rule: all relations, strength >= 2, EXP side", ""),
                              ("SECONDARY", "SECONDARY rule: strength >= 2, names classed OVER at the open, REV side (overreaction rebound)", "")):
        W(f"\n## {title}\n")
        W("Horizons: M* = 09:35 bar open -> close of the 10:30 / 12:00 / 15:55 bar; D0 = open->close day 0; C1/C5 = close0 -> close+1/+5.\n")
        W(HDR.format("pop / horizon"))
        for r in PR[PR["rule"] == rule].to_dict("records"):
            W(rowfmt(f"{r['pop']} / {r['horizon']}", r))
    W("\n## Breakdowns of the primary measure (09:35 -> 15:55; any strength unless stated; EXP side; own news excluded)\n")
    for pop in ("8K", "NO8K"):
        W(f"\n### Population {pop}\n")
        W(HDR.format("dimension: level"))
        c = CT[(CT["pop"] == pop) & (CT["horizon"] == "M1555") & (CT["side"] == "EXP")]
        for r in c.to_dict("records"):
            W(rowfmt(f"{r['dim']}: {r['level']}", r))
    W("\n## Cell selection (population x level x horizon x side)\n")
    for pop in ("8K", "NO8K"):
        c = CT[CT["pop"] == pop]
        nt = int(c["testable"].sum())
        W(f"- {pop}: {len(c)} cells; testable in DISC (N>=100, >=30 day clusters, net>0): {nt}; BH 10% survivors: {int(c['bh'].sum())}; "
          f"cells with DISC net t > 2.5: {int((c['t_net_DISC'] > 2.5).sum())}; expected false positives at t>2.5 among testable: {nt * 0.0062:.1f}; "
          f"established: {int(c['established'].sum())}.")
    W("\nDiscovery survivors (BH 10%) with confirmation:\n")
    W("| pop | dim: level | horizon | side | N disc | gross disc | net disc | t disc | N conf | net conf | t conf | established |\n|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in surv.itertuples():
        W(f"| {r.pop} | {r.dim}: {r.level} | {r.horizon} | {r.side} | {r.n_DISC} | {f1(r.gross_DISC)} | {f1(r.net_DISC)} | {tt(r.t_net_DISC)} | "
          f"{r.n_CONF} | {f1(r.net_CONF)} | {tt(r.t_net_CONF)} | {r.established} |")
    if not len(surv):
        W("| (no survivors) | | | | | | | | | | | |")
    W("\nTop 8 testable DISC cells by net t (context only):\n")
    W("| pop | dim: level | horizon | side | N disc | gross disc | net disc | t disc | N conf | net conf | t conf |\n|---|---|---|---|---|---|---|---|---|---|---|")
    for r in CT[CT["testable"]].sort_values("t_net_DISC", ascending=False).head(8).itertuples():
        W(f"| {r.pop} | {r.dim}: {r.level} | {r.horizon} | {r.side} | {r.n_DISC} | {f1(r.gross_DISC)} | {f1(r.net_DISC)} | {tt(r.t_net_DISC)} | "
          f"{r.n_CONF} | {f1(r.net_CONF)} | {tt(r.t_net_CONF)} |")
    W("\n## Placebo (primary rule, EXP side, same linked names on a random quiet day of the leader; gross and net bps)\n")
    W(HDR.format("pop / kind / horizon"))
    for r in PL.to_dict("records"):
        W(rowfmt(f"{r['pop']} / {r['kind']} / {r['horizon']}", r))
    W(f"\n## Look-ahead control (events from 2026-07-01, after the link-writer's knowledge cutoff): {nev_pc} leader events\n")
    W("Primary rule (strength >= 2, EXP, own news excluded); clusters < 30 so the t uses a >= 8 day-cluster minimum.\n")
    W("| pop | horizon | N | day clusters | gross | net | t net | t gross |\n|---|---|---|---|---|---|---|---|")
    for r in PC.itertuples():
        W(f"| {r.pop} | {r.horizon} | {r.n} | {r.days} | {f1(r.gross)} | {f1(r.net)} | {tt(r.t_net)} | {tt(r.t_gross)} |")
    W("\nOvernight gap in the expected direction, same subset (bps): " + "; ".join(f"{g['pop']} N={g['n']} {f1(g['gap_exp_bps'])} (t {tt(g['t'])})" for g in gpc) + "\n")
    W("\nLong-standing (since_year 2018) vs later links, primary rule, 09:35 -> 15:55 and open gap:\n")
    W("| pop / links | N disc | gross disc | net disc | t disc | N conf | gross conf | net conf | t conf | open gap exp bps (t) |\n|---|---|---|---|---|---|---|---|---|---|")
    for r in SY.to_dict("records"):
        W(rowfmt(f"{r['pop']} / {r['links']}", r) + f" {f1(r['gap_exp_bps'])} ({tt(r['gap_t'])}) |")
    W("\n## EXPLORATORY: excluding linked names that are themselves >= 4% leaders that day (primary rule, M1555)\n")
    W("| pop / sample | N disc | gross disc | net disc | t disc | N conf | gross conf | net conf | t conf |\n|---|---|---|---|---|---|---|---|---|")
    for r in EX.to_dict("records"):
        W(rowfmt(f"{r['pop']} / {r['sample']}", r))
    W("\n## Illustrative: 10 largest-|gap| leader events of 2025-2026 (all linked names without own news; signed by expected direction)\n")
    W("signed gap = overnight abnormal gap x expected direction; ret = 09:35 -> 15:55 abnormal x expected direction (bps); first 8 names by strength.\n")
    W("| leader | date | leader gap | 8-K | linked | relation | str | sign | linked gap (signed bps) | 09:35->15:55 (signed bps) | resp |\n|---|---|---|---|---|---|---|---|---|---|---|")
    for (ld, dt), g in ILL.groupby(["leader", "date"], sort=False):
        for r in g.head(8).itertuples():
            W(f"| {ld} | {dt} | {r.leader_gap * 100:+.1f}% | {r.pop} | {r.linked} | {r.relation} | {r.strength} | {r.expected_sign:+d} | "
              f"{f1(r.signed_gap_bps, 0)} | {f1(r.signed_0935_1555_bps, 0)} | {r.resp} |")
    W("\n## Caveats\n")
    W("- The links come from an LLM's present-day business knowledge: hindsight about which relations mattered, only current tickers (survivorship), "
      "and since_year is the model's own judgement. The post-2026-07-01 subset and the since_year split are the only look-ahead controls.\n"
      "- Only 76 leaders: events cluster in a few names and days (NVDA, TSLA, ...), effective sample is far smaller than the row counts; SE clustered by day only, "
      "not by leader or by linked name.\n"
      "- The confirmation period (2024-2026) was already seen in earlier project studies, so it is not pristine out-of-sample.\n"
      "- UNDER/IN-LINE/OVER uses the correlation-beta expectation, which for competitor links (expected_sign -1) has the 'wrong' statistical sign by construction.\n"
      "- Fills at minute-bar prices without impact; spreads come from the gap-day quote sample (4-7% bucket median); borrow availability assumed; "
      "multi-day cost for shorts is 3 bps/session. Adjusted daily bars; overlapping events on the same day share SPY and clusters.\n")
    (RES / "collateral_links.md").write_text("\n".join(L) + "\n")
    log("report written")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["all", "prep", "minute", "analyze"])
    a = ap.parse_args()
    st_ = {"prep": stage_prep, "minute": stage_minute, "analyze": stage_analyze}
    for s in ["prep", "minute", "analyze"] if a.stage == "all" else [a.stage]:
        st_[s]()


if __name__ == "__main__":
    main()
