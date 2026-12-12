#!/usr/bin/env python
"""HOLD-vs-FADE pilot for the after-hours collateral trigger (EXPLORATORY).

    .venv/bin/python scripts/holdfade_tasks.py

Population: AH triggers only, primary peers, clean set = original events (eid >= 0) + added events (eid < 0).
Part 1: univariate tercile tables of T-known features vs (a) mean peer gross bps entry->09:30 and (b) leader T+2m->09:30 bps.
Part 2: blind LLM task set (events with date >= 2026-07-01); answers kept in separate files.
Only Alpaca market-data GET requests (news) via nes.get_json (credentials via nes.load_creds, never printed). No sec.gov.
Throttle <= 100 req/min; every response cached under data/holdfade/cache/.  Writes data/holdfade/*, results/holdfade_prep.md.
"""
import json
import math
import random
import sys
import urllib.parse
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import afterhours_audit as aud  # noqa: E402

ahs, nes = aud.ahs, aud.nes
ROOT, AD, QA, MIN, NY = aud.ROOT, aud.AD, aud.QA, aud.MIN, aud.NY
OUT = ROOT / "data" / "holdfade"
CACHE = OUT / "cache"
RES = ROOT / "results"
START = "2026-07-01"
PER_BATCH = 15
SEED = 20260707
nes.LIM = nes.Limiter(100)
REL = {"corr 0.45-0.60": "moderate correlation", "corr>=0.60": "high correlation", "supplier": "supplier",
       "customer": "customer", "ecosystem": "ecosystem", "competitor": "competitor"}
log = nes.log


# ------------------------------------------------------------------ load
def load_all():
    so, sc, _ = aud.sessions()
    EV, TR = aud.orig_tables()
    EV = EV[EV["sess"] == "AH"].copy()
    EV["set"] = "original"
    EV["cl"] = EV["eid"]
    TR = TR[TR["sess"] == "AH"].copy()
    CE = pd.read_csv(QA / "clean_events_trig.csv.gz", parse_dates=["date"])
    CE = CE[CE["sess"] == "AH"].copy()
    CE["set"] = "added"
    CT = pd.read_csv(QA / "clean_trades.csv.gz", parse_dates=["date"])
    keep = ["eid", "leader", "date", "period", "T", "d", "lmove", "tny", "j", "acc", "dv20", "set"]
    EVa = pd.concat([EV[keep + ["ltot"]], CE[keep]], ignore_index=True)
    TRa = pd.concat([TR.assign(set="original"), CT.assign(set="added")], ignore_index=True)
    TRa = TRa[TRa["primary"].astype(bool)]
    return so, sc, EVa, TRa


def sanity(TRa):
    P = TRa[TRa["entry"].astype(bool) & TRa["g0930"].notna()]
    rows = []
    for s in ("original", "added"):
        for per in ("DISC", "CONF"):
            g = P[(P["set"] == s) & (P["period"] == per)]
            r = aud.st(g["g0930"], g["cluster"])
            rows.append(dict(set=s, period=per, n_peer_rows=r["n"], events=g["eid"].nunique(), dates=r["dates"], gross_bar_bps=r["mean"], t=r["t"]))
    return pd.DataFrame(rows), P


# ------------------------------------------------------------------ event-level table
def leader_stuff(e, so, sc, lcache):
    """-> (leader own signed return T+2m -> next 09:30 open [bps, SPY-abnormal], leader dollar volume 16:00..T)."""
    j = int(e.j)
    T = int(e.T)
    c0, o0 = int(sc[j - 1]), int(so[j])
    if e.set == "original":
        pw = aud.AD / "bars" / f"R_{e.eid}.csv.gz"
        pd_ = pw
    else:
        pw = QA / "cbars" / f"C_{-1 - e.eid}.csv.gz"
        pd_ = QA / "lbars" / f"D_{j}.csv.gz"
    ret, dvT = np.nan, np.nan
    if pw.exists():
        B = ahs.load_bars(pw)
        L, S = B.get(e.leader), B.get("SPY")
        if L is not None and S is not None and len(L.t):
            ke = int(np.searchsorted(L.t, T + 2 * MIN, "left"))
            xb = int(np.searchsorted(L.t, o0, "left"))
            if ke < len(L.t) and L.t[ke] <= T + 30 * MIN and L.t[ke] < o0 and xb < len(L.t) and L.t[xb] - o0 < 3 * MIN:
                se, sx = ahs.spy_open_at(S, int(L.t[ke])), ahs.spy_open_at(S, int(L.t[xb]))
                ret = e.d * ((L.o[xb] / L.o[ke] - 1) - (sx / se - 1)) * 1e4
    Bd = ahs.load_bars(pd_) if (pd_ != pw and pd_.exists()) else (ahs.load_bars(pw) if pw.exists() else {})
    L = Bd.get(e.leader)
    if L is not None and len(L.t):
        m = (L.t >= c0) & (L.t < T)
        dvT = float((L.c[m] * L.v[m]).sum())
    return ret, dvT


def event_table(so, sc, EVa, TRa):
    P = TRa[TRa["entry"].astype(bool) & TRa["g0930"].notna()]
    agg = P.groupby("eid").agg(peer_mean_gross_bps=("g0930", "mean"), n_peers=("g0930", "size"),
                               peer_move_T2m=("p_T+2m", "mean")).reset_index()
    npr = TRa.groupby("eid").size().rename("n_primary_all").reset_index()
    E = EVa.merge(agg, on="eid").merge(npr, on="eid", how="left")
    lr, dv = [], []
    for e in E.itertuples():
        a, b = leader_stuff(e, so, sc, None)
        lr.append(a)
        dv.append(b)
    E["leader_T2m_to_open_bps"] = lr
    E["lead_dv_16_T"] = dv
    E["abs_lmove"] = E["lmove"].abs()
    E["min_since_close"] = (E["T"].astype(np.int64) - sc[E["j"].astype(int).to_numpy() - 1]) / MIN
    E["t_pre_acc"] = (E["T"].astype(np.int64) < E["acc"].astype(np.int64)).astype(int)
    E["dv_ratio"] = E["lead_dv_16_T"] / E["dv20"]
    E["dir_up"] = (E["d"] > 0).astype(int)
    E["cluster"] = E["date"].dt.strftime("%Y-%m-%d")
    return E


# ------------------------------------------------------------------ part 1 stats
def diff_t(y, g, hi, lo):
    """Hi - Lo mean difference with event-date clustered t."""
    y, g, hi, lo = map(np.asarray, (y, g, hi, lo))
    yh, yl = y[hi], y[lo]
    if len(yh) < 3 or len(yl) < 3:
        return np.nan, np.nan
    mh, ml = yh.mean(), yl.mean()
    sc_ = pd.Series(np.where(hi, (y - mh) / len(yh), 0.0) - np.where(lo, (y - ml) / len(yl), 0.0), dtype=float)
    s = sc_[hi | lo].groupby(g[hi | lo]).sum()
    G = len(s)
    se = math.sqrt((s ** 2).sum() * G / max(G - 1, 1))
    return mh - ml, (mh - ml) / se if se > 0 else np.nan


FEATS = [("abs_lmove", "|leader move| at T", 3), ("min_since_close", "min since close", 3), ("t_pre_acc", "T before 8-K acceptance (1=yes)", 2),
         ("dv_ratio", "leader $vol close..T / dv20", 3), ("dir_up", "leader direction (1=up)", 2), ("n_peers", "# primary peers w/ entry", 3),
         ("peer_move_T2m", "mean peer move by T+2m (signed, bps)", 3)]


def tercile_tables(E, ycol):
    rows, flags = [], []
    for f, lab, k in FEATS:
        res = {}
        for per in ("DISC", "CONF"):
            d = E[(E["period"] == per) & E[f].notna() & E[ycol].notna()].copy()
            if k == 2:
                d["grp"] = d[f].astype(int)
            else:
                d["grp"] = pd.qcut(d[f].rank(method="first"), k, labels=False)
            top = d["grp"].max()
            for gv, g in d.groupby("grp"):
                s = aud.st(g[ycol], g["cluster"])
                rows.append(dict(feature=lab, period=per, group=f"{'T' if k == 3 else 'G'}{int(gv) + 1 if k == 3 else int(gv)}", f_lo=g[f].min(), f_hi=g[f].max(),
                                 events=len(g), mean_bps=s["mean"], t=s["t"], share_added=(g["set"] == "added").mean()))
            hi, lo = (d["grp"] == top).to_numpy(), (d["grp"] == d["grp"].min()).to_numpy()
            df, t = diff_t(d[ycol].to_numpy(float), d["cluster"].to_numpy(), hi, lo)
            res[per] = (df, t)
            # within-set diffs (set composition confound)
            for s_ in ("original", "added"):
                m = (d["set"] == s_).to_numpy()
                dd, tt = diff_t(d[ycol].to_numpy(float)[m], d["cluster"].to_numpy()[m], hi[m], lo[m])
                res[(per, s_)] = (dd, tt)
            rows.append(dict(feature=lab, period=per, group="HI-LO", events=len(d), mean_bps=df, t=t))
        both = all(np.isfinite(res[p][1]) and abs(res[p][1]) > 2 for p in ("DISC", "CONF")) and np.sign(res["DISC"][0]) == np.sign(res["CONF"][0])
        within = {s_: (res[("DISC", s_)], res[("CONF", s_)]) for s_ in ("original", "added")}
        flags.append(dict(feature=lab, DISC_diff=res["DISC"][0], DISC_t=res["DISC"][1], CONF_diff=res["CONF"][0], CONF_t=res["CONF"][1],
                          sep_both_same_sign_t2=both,
                          orig_DISC=f"{within['original'][0][0]:+.0f} (t {within['original'][0][1]:+.1f})",
                          orig_CONF=f"{within['original'][1][0]:+.0f} (t {within['original'][1][1]:+.1f})",
                          add_DISC=f"{within['added'][0][0]:+.0f} (t {within['added'][0][1]:+.1f})",
                          add_CONF=f"{within['added'][1][0]:+.0f} (t {within['added'][1][1]:+.1f})"))
    return pd.DataFrame(rows), pd.DataFrame(flags)


# ------------------------------------------------------------------ part 2
def ticker_info():
    info = {}
    for f in (ROOT / "data" / "edgar_pilot" / "sub").glob("*.json"):
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        for t in d.get("tickers") or []:
            info.setdefault(t, (d.get("name"), d.get("sicDescription")))
    return info


def rfc(ns):
    return pd.Timestamp(int(ns), tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_news(sym, T):
    """Alpaca news for sym with created_at in [T-24h, T]; raw pages cached.  Returns list of dicts (id, headline, created_at, source)."""
    path = CACHE / f"news_{sym}_{int(T)}.json"
    if path.exists():
        pages = json.loads(path.read_text())
    else:
        pages, token = [], None
        for _ in range(6):
            q = {"symbols": sym, "start": rfc(int(T) - 24 * 3600 * 10 ** 9), "end": rfc(T), "limit": 50, "include_content": "false", "sort": "asc"}
            if token:
                q["page_token"] = token
            d = nes.get_json("https://data.alpaca.markets/v1beta1/news?" + urllib.parse.urlencode(q))
            pages.append(d)
            token = d.get("next_page_token")
            if not token:
                break
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(pages))
        tmp.rename(path)
    out, seen = [], set()
    Tt = pd.Timestamp(int(T), tz="UTC")
    for d in pages:
        for n in d.get("news") or []:
            ts = pd.Timestamp(n["created_at"])
            if ts > Tt or n["id"] in seen:  # STRICT: nothing after T
                continue
            seen.add(n["id"])
            out.append(dict(id=n["id"], headline=(n.get("headline") or "").strip(), created_at=ts, source=n.get("source")))
    out.sort(key=lambda x: x["created_at"])
    return out


def part2(E, TRa, so, sc):
    info = ticker_info()
    S = E[(E["date"] >= START)].copy()
    rng = random.Random(SEED)
    order = list(range(len(S)))
    rng.shuffle(order)
    S = S.iloc[order].reset_index(drop=True)
    ids = set()
    tids = []
    for _ in range(len(S)):
        while True:
            t = "t" + "".join(rng.choice("0123456789abcdef") for _ in range(8))
            if t not in ids:
                ids.add(t)
                break
        tids.append(t)
    S["task_id"] = tids
    log(f"part2: {len(S)} events; fetching news")
    nh, tasks, ans, ansp = [], [], [], []
    for e in S.itertuples():
        news = fetch_news(e.leader, e.T)
        nh.append(len(news))
        j = int(e.j)
        T = int(e.T)
        nm, sec = info.get(e.leader, (None, None))
        pr = TRa[TRa["eid"] == e.eid].rename(columns={"p_T+2m": "p_T2"})
        peers = []
        for r in pr.itertuples():
            mv = r.p_T2
            peers.append(dict(symbol=r.psym, relation=REL.get(r.ptype, r.ptype), corr=None if pd.isna(r.corr) else round(float(r.corr), 3),
                              move_so_far_bps=None if pd.isna(mv) else round(float(mv), 1)))
            ansp.append(dict(task_id=e.task_id, set=e.set, eid=e.eid, leader=e.leader, date=e.date.date(), psym=r.psym, ptype=r.ptype,
                             corr=r.corr, entry=bool(r.entry), p_T2m_bps=mv, gross_0930_bps=r.g0930 if r.entry else np.nan))
        rng.shuffle(peers)
        tasks.append(dict(
            task_id=e.task_id, leader=e.leader, name=nm, sector=sec,
            trigger_time_ny=pd.Timestamp(T, tz="UTC").tz_convert(NY).strftime("%Y-%m-%d %H:%M"),
            minutes_after_close=round(float((T - int(sc[j - 1])) / MIN), 1),
            leader_direction="up" if e.d > 0 else "down",
            leader_abnormal_move_pct_at_T=round(float(abs(e.lmove) * e.d * 100), 2),
            note="abnormal = vs SPY; peers' move_so_far_bps is SPY-abnormal, signed so + means moved in the leader's direction, measured at T+2min",
            headlines=[dict(time_ny=x["created_at"].tz_convert(NY).strftime("%Y-%m-%d %H:%M"), headline=x["headline"], source=x["source"])
                       for x in news[-20:]],
            peers=peers))
        ans.append(dict(task_id=e.task_id, set=e.set, eid=e.eid, leader=e.leader, date=e.date.date(), peer_mean_gross_bps=e.peer_mean_gross_bps,
                        n_peers=e.n_peers, leader_T2m_to_open_bps=e.leader_T2m_to_open_bps, n_headlines=len(news)))
    (OUT / "tasks").mkdir(parents=True, exist_ok=True)
    for old in (OUT / "tasks").glob("batch_*.jsonl"):
        old.unlink()
    for b in range(0, len(tasks), PER_BATCH):
        (OUT / "tasks" / f"batch_{b // PER_BATCH:02d}.jsonl").write_text("\n".join(json.dumps(t) for t in tasks[b:b + PER_BATCH]) + "\n")
    A = pd.DataFrame(ans)
    A.drop(columns=["n_headlines"]).to_csv(OUT / "answers.csv", index=False)
    pd.DataFrame(ansp).to_csv(OUT / "answers_peers.csv", index=False)
    return S, A, tasks


# ------------------------------------------------------------------ part 2b (blind set B: 2024-2025 AH, no news, no network)
OUT_B = ROOT / "data" / "holdfade_b"
SEED_B = 20260708
N_PER_HALF = 60


def part2b(E, TRa, so, sc):
    info = ticker_info()
    S = E[(E["date"] >= "2024-01-01") & (E["date"] < "2026-01-01")].copy()  # load_all() already restricts to sess == "AH"
    S["half"] = S["date"].dt.year.astype(str) + "H" + np.where(S["date"].dt.month <= 6, "1", "2")
    rng = random.Random(SEED_B)
    parts = []
    for h in ("2024H1", "2024H2", "2025H1", "2025H2"):
        g = S[S["half"] == h].sort_values(["set", "eid"])
        idx = sorted(rng.sample(range(len(g)), N_PER_HALF))
        parts.append(g.iloc[idx])
    S = pd.concat(parts)
    order = list(range(len(S)))
    rng.shuffle(order)
    S = S.iloc[order].reset_index(drop=True)
    ids, tids = set(), []
    for _ in range(len(S)):
        while True:
            t = "t" + "".join(rng.choice("0123456789abcdef") for _ in range(8))
            if t not in ids:
                ids.add(t)
                break
        tids.append(t)
    S["task_id"] = tids
    tasks, ans, ansp = [], [], []
    for e in S.itertuples():
        j = int(e.j)
        T = int(e.T)
        nm, sec = info.get(e.leader, (None, None))
        pr = TRa[TRa["eid"] == e.eid].rename(columns={"p_T+2m": "p_T2"})
        peers = []
        for r in pr.itertuples():
            mv = r.p_T2
            peers.append(dict(symbol=r.psym, relation=REL.get(r.ptype, r.ptype), corr=None if pd.isna(r.corr) else round(float(r.corr), 3),
                              move_so_far_bps=None if pd.isna(mv) else round(float(mv), 1)))
            ansp.append(dict(task_id=e.task_id, set=e.set, eid=e.eid, leader=e.leader, date=e.date.date(), psym=r.psym, ptype=r.ptype,
                             corr=r.corr, entry=bool(r.entry), p_T2m_bps=mv, gross_0930_bps=r.g0930 if r.entry else np.nan))
        rng.shuffle(peers)
        tasks.append(dict(
            task_id=e.task_id, leader=e.leader, name=nm, sector=sec,
            trigger_time_ny=pd.Timestamp(T, tz="UTC").tz_convert(NY).strftime("%Y-%m-%d %H:%M"),
            minutes_after_close=round(float((T - int(sc[j - 1])) / MIN), 1),
            leader_direction="up" if e.d > 0 else "down",
            leader_abnormal_move_pct_at_T=round(float(abs(e.lmove) * e.d * 100), 2),
            note="abnormal = vs SPY; peers' move_so_far_bps is SPY-abnormal, signed so + means moved in the leader's direction, measured at T+2min",
            headlines=[],
            peers=peers))
        ans.append(dict(task_id=e.task_id, set=e.set, eid=e.eid, leader=e.leader, date=e.date.date(), peer_mean_gross_bps=e.peer_mean_gross_bps,
                        n_peers=e.n_peers, leader_T2m_to_open_bps=e.leader_T2m_to_open_bps))
    (OUT_B / "tasks").mkdir(parents=True, exist_ok=True)
    for old in (OUT_B / "tasks").glob("batch_*.jsonl"):
        old.unlink()
    for b in range(0, len(tasks), PER_BATCH):
        (OUT_B / "tasks" / f"batch_{b // PER_BATCH:02d}.jsonl").write_text("\n".join(json.dumps(t) for t in tasks[b:b + PER_BATCH]) + "\n")
    A = pd.DataFrame(ans)
    A.to_csv(OUT_B / "answers.csv", index=False)
    pd.DataFrame(ansp).to_csv(OUT_B / "answers_peers.csv", index=False)
    S.drop(columns=["half", "task_id"]).sort_values(["date", "eid"]).to_csv(OUT_B / "event_features.csv", index=False)
    return S, A, tasks


def main_b():
    so, sc, EVa, TRa = load_all()
    E = event_table(so, sc, EVa, TRa)
    S, A, tasks = part2b(E, TRa, so, sc)
    print(len(tasks), "tasks")
    print(S.groupby(["half", "set"]).size().unstack(fill_value=0))
    print(A.groupby("set")["peer_mean_gross_bps"].agg(["mean", "size"]))
    print("overall", A["peer_mean_gross_bps"].mean())


# ------------------------------------------------------------------ report
def md(df, nd=1):
    d = df.copy()
    for c in d.columns:
        if d[c].dtype.kind == "f":
            d[c] = d[c].map(lambda v: "" if pd.isna(v) else f"{v:.{nd}f}")
    return "| " + " | ".join(d.columns) + " |\n|" + "---|" * len(d.columns) + "\n" + "\n".join("| " + " | ".join(map(str, r)) + " |" for r in d.itertuples(index=False)) + "\n"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    RES.mkdir(exist_ok=True)
    so, sc, EVa, TRa = load_all()
    san, P = sanity(TRa)
    log("sanity\n" + san.to_string())
    E = event_table(so, sc, EVa, TRa)
    E.to_csv(OUT / "event_features.csv", index=False)
    log(f"events with outcome: {len(E)}")
    T1, F1 = tercile_tables(E, "peer_mean_gross_bps")
    T2, F2 = tercile_tables(E, "leader_T2m_to_open_bps")
    S, A, tasks = part2(E, TRa, so, sc)

    W = []
    W.append("# Hold-vs-fade pilot: preparation (EXPLORATORY)\n")
    W.append("Population: after-hours (AH) triggers, primary peers, clean set = original events + added events (leaders >= 4% SPY-abnormal at T after an 8-K "
             "that did not gap >= 5% at the next open). Generated by `scripts/holdfade_tasks.py`.\n")
    W.append("## Sanity reproduction (primary peers, entry, signed gross bar open T+2m..30m -> 09:30 open, SPY-abnormal; clustered t by event date)\n")
    W.append("Expected from the audit: original +38.5 (DISC) / +74.2 (CONF); added -14.1 / -38.6.\n")
    W.append(md(san))
    W.append("\n## Part 2 task set (events with date >= " + START + ")\n")
    cnt = S.assign(month=S["date"].dt.strftime("%Y-%m")).groupby(["month", "set"]).size().unstack(fill_value=0)
    cnt["total"] = cnt.sum(axis=1)
    cnt.loc["TOTAL"] = cnt.sum()
    W.append(md(cnt.reset_index()))
    nh = A["n_headlines"]
    W.append(f"\nTasks: {len(tasks)} in {math.ceil(len(tasks) / PER_BATCH)} batches of <= {PER_BATCH} (data/holdfade/tasks/). Share with >= 1 headline "
             f"(created in [T-24h, T], nothing after T): {(nh > 0).mean():.2f} overall; "
             + ", ".join(f"{s}: {(nh[A['set'] == s] > 0).mean():.2f}" for s in ("original", "added"))
             + f". Headlines per task: median {nh.median():.0f} (mean {nh.mean():.1f}, max {nh.max()}); median among those with any {nh[nh > 0].median():.0f}.\n")
    W.append("Answer-side means for these events (peer gross bps): " + ", ".join(
        f"{s}: {A.loc[A['set'] == s, 'peer_mean_gross_bps'].mean():+.1f} (n={int((A['set'] == s).sum())})" for s in ("original", "added")) + ".\n")
    W.append("\n## Part 1: mechanical baseline (EXPLORATORY: univariate terciles, no fitting, 14 feature/outcome tests x 2 periods -> expect a few |t|>2 by chance)\n")
    W.append(f"Events with a defined outcome (>= 1 primary peer entry): {len(E)} (DISC {int((E['period'] == 'DISC').sum())}, CONF {int((E['period'] == 'CONF').sum())}; "
             f"original {int((E['set'] == 'original').sum())}, added {int((E['set'] == 'added').sum())}). Terciles are cut within each period on the pooled "
             "original+added events; equal weight per event; t clustered by event date. share_added shows set composition inside each bucket "
             "(the set is, in effect, the hold/fade label).\n")
    for lab, T_, F_ in (("A. Outcome = mean signed peer gross bps (entry -> next 09:30)", T1, F1),
                        ("B. Outcome = leader's own signed return T+2m -> next 09:30 open (SPY-abnormal, bps)", T2, F2)):
        W.append(f"\n### {lab}\n")
        W.append("Hi-Lo summary (top minus bottom bucket; 'sep_both' = |t|>2 in both periods with same sign; last four columns = the Hi-Lo diff within each set only):\n")
        W.append(md(F_, 1))
        W.append("\nFull bucket tables:\n")
        W.append(md(T_, 2))
    sep1 = F1.loc[F1["sep_both_same_sign_t2"], "feature"].tolist()
    sep2 = F2.loc[F2["sep_both_same_sign_t2"], "feature"].tolist()
    W.append(f"\n**Features separating in BOTH periods with same sign (|t|>2): peer outcome: {sep1 or 'none'}; leader outcome: {sep2 or 'none'}.**\n")
    W.append("\n## Caveats\n")
    W.append("- Exploratory: many buckets, no multiplicity correction, no hold-out; the added set was constructed after seeing the original result.\n"
             "- Minutes since close is relative to the actual session close (sc), i.e. 13:00 on early-close days, not always 16:00.\n"
             "- The outcome sample is conditioned on >= 1 primary peer with a trade in [T+2m, T+30m] (post-T liquidity); the leader return needs a leader bar in the same window.\n"
             "- Leader return = open of first leader 1-min bar >= T+2m -> open bar at 09:30, SPY-abnormal with the same SPY convention as the peer gross bar; "
             "no costs. Leader dollar volume 16:00..T uses 1-min bar c*v of leader bars (SIP) vs 20-day dv20 from the event tables.\n"
             "- Original-set peers: those with an own 8-K to 09:30 are excluded and shared peers go to the largest-|gap| leader (small post-T selection, inherited).\n"
             "- Tasks: headlines are Alpaca news with created_at <= T (symbols=<leader>, 24h back, headline text only, last 20 kept); peers' move_so_far is as of T+2m "
             "and includes all primary peers (known at T), whereas answers average only peers with an entry. Leader name/sector from the EDGAR pilot submissions cache when available "
             "(else null). Trigger time is on the prior calendar day (after the close) of the event date.\n"
             "- Task ids are random; set/eid appear only in data/holdfade/answers*.csv. Order is shuffled with a fixed seed; header text of an 8-K headline may itself "
             "reveal the filing type but nothing after T.\n")
    (RES / "holdfade_prep.md").write_text("\n".join(W))
    log("done")
    print(san.to_string())
    print(F1.to_string())
    print(F2.to_string())
    print(len(tasks), (nh > 0).mean(), nh.median())


if __name__ == "__main__":
    if "--blind-b" in sys.argv:
        main_b()
    else:
        main()
