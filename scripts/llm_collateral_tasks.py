#!/usr/bin/env python
"""Build a blind evaluation set for LLM 'collateral damage' prediction. No network. Writes data/llm_collateral/tasks/*.jsonl
(shown to the LLM) and data/llm_collateral/answers.csv (never shown).  Run: .venv/bin/python scripts/llm_collateral_tasks.py"""
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collateral_study as cs  # noqa: E402
import edgar_event_study as ees  # noqa: E402
import gap_news_study as gns  # noqa: E402

ROOT = ees.ROOT
OUT = ROOT / "data" / "llm_collateral"
START, POST = pd.Timestamp("2026-04-29"), pd.Timestamp("2026-07-01")
MAXEV, NCAND, BATCH, SEED = 300, 30, 20, 42
NY = "America/New_York"
LEAD_DV, LEAD_PX, LEAD_GAP, POOL_DV = 200e6, 10.0, 0.05, 50e6


def seed_of(*a):
    return int(hashlib.md5("|".join(map(str, a)).encode()).hexdigest()[:8], 16)


def load_news():
    rows = []
    for f in sorted((ROOT / "data" / "news_pilot" / "news").glob("*.jsonl")):
        for ln in f.read_text().splitlines():
            if ln.strip():
                rows.append(json.loads(ln))
    seen, out = set(), []
    for r in rows:
        if r.get("id") in seen:
            continue
        seen.add(r.get("id"))
        out.append((pd.Timestamp(r["created_at"]).tz_convert("UTC"), r.get("headline", ""), r.get("summary") or "", r.get("symbols") or []))
    by = {}
    for t, h, s, syms in out:
        for x in syms:
            by.setdefault(x, []).append((t, h, s))
    for x in by:
        by[x].sort(key=lambda z: z[0])
    return by


def window_news(by, sym, d_prev, d0):
    lo = pd.Timestamp(f"{d_prev} 16:00", tz=NY).tz_convert("UTC")
    hi = pd.Timestamp(f"{d0} 09:25", tz=NY).tz_convert("UTC")
    return [z for z in by.get(sym, []) if lo < z[0] <= hi]


def main():
    cal = ees.Cal()
    syms, si, O, C, V = gns.load_panel(cal)
    sp = si["SPY"]
    dv20 = pd.DataFrame((C * V).T).rolling(20, min_periods=15).median().shift(1).to_numpy().T
    prevC = np.full_like(C, np.nan)
    prevC[:, 1:] = C[:, :-1]
    sprev = np.r_[np.nan, C[sp][:-1]]
    with np.errstate(invalid="ignore", divide="ignore"):
        G = (O / prevC - 1) - (O[sp] / sprev - 1)[None, :]
        R = (C / prevC - 1) - (C[sp] / sprev - 1)[None, :]
    R[~np.isfinite(R)] = np.nan
    R[np.abs(R) > 1.5] = np.nan
    days = pd.to_datetime(pd.Series(cal.sdates))
    inwin = ((days >= ees.EV_START.tz_localize(None)) & (days < ees.EV_END.tz_localize(None))).to_numpy()
    P = dict(R=R, dv20=dv20, prevC=prevC, O=O, G=G, inwin=inwin, sp=sp)
    PR = cs.Peers(P)
    sic3 = cs.load_sic(syms)  # 3-digit
    # names / sector descriptions
    f = pd.read_csv(ees.DATA / "filings_8k.csv.gz", keep_default_na=False, usecols=["sym", "cik"]).drop_duplicates("sym")
    cik = dict(zip(f["sym"], f["cik"]))
    name, sector = {}, {}
    for k, s in enumerate(syms):
        c = cik.get(s)
        p = ees.SUBS / f"CIK{int(c):010d}.json" if c not in (None, "") else None
        if p is None or not p.exists():
            continue
        try:
            d = json.loads(p.read_text() or "{}")
        except Exception:
            continue
        if d.get("name"):
            name[k] = d["name"].title() if d["name"].isupper() else d["name"]
            sector[k] = d.get("sicDescription") or "n/a"
    links = pd.read_csv(ROOT / "data" / "collateral" / "links_llm.csv")
    by = load_news()

    # ---- leader events
    jmin = int(np.nonzero(pd.to_datetime(pd.Series(cal.sdates)) >= START)[0][0])
    ok = np.isfinite(O) & np.isfinite(G) & (dv20 >= LEAD_DV) & (prevC >= LEAD_PX) & (np.abs(G) >= LEAD_GAP)
    ok[sp] = False
    cand_ev = []
    for i, j in zip(*np.nonzero(ok)):
        if j < jmin or i not in name or not np.isfinite(O[sp, j]):
            continue
        nw = window_news(by, syms[i], cal.sdates[j - 1], cal.sdates[j])
        if nw:
            cand_ev.append((int(i), int(j), nw))
    post = [e for e in cand_ev if pd.Timestamp(cal.sdates[e[1]]) >= POST]
    pre = [e for e in cand_ev if pd.Timestamp(cal.sdates[e[1]]) < POST]
    rng = np.random.default_rng(SEED)
    if len(cand_ev) > MAXEV:
        if len(post) >= MAXEV:
            sel = [post[k] for k in sorted(rng.choice(len(post), MAXEV, replace=False))]
        else:
            sel = post + [pre[k] for k in sorted(rng.choice(len(pre), MAXEV - len(post), replace=False))]
    else:
        sel = cand_ev
    order = rng.permutation(len(sel))
    sel = [sel[k] for k in order]
    print(f"candidate events {len(cand_ev)} (post {len(post)}, pre {len(pre)}); selected {len(sel)}")

    spO, spC = O[sp], C[sp]
    tasks, ans = [], []
    for n, (i, j, nw) in enumerate(sel):
        tid = f"E{n + 1:03d}"
        lead, d0 = syms[i], str(cal.sdates[j])
        rs = np.random.default_rng(seed_of(lead, d0, SEED))
        sgn = 1.0 if G[i, j] > 0 else -1.0
        valid = np.isfinite(O[:, j]) & np.isfinite(G[:, j]) & (prevC[:, j] >= 1)
        valid[sp] = False
        valid[i] = False
        has = np.array([k in name for k in range(len(syms))])
        valid &= has
        chosen, meta = {}, {}
        # corr
        for p, rho, _, _ in PR.corr_peers(i, j):
            if valid[p] and len(chosen) < 10:
                chosen[int(p)] = "corr"
                meta[int(p)] = float(rho)
        # links
        lk = links[links["leader"] == lead]
        linkinfo = {}
        for r in lk.itertuples():
            if r.linked in si:
                linkinfo[si[r.linked]] = (r.relation, int(r.expected_sign), int(r.strength))
        lcand = [p for p in linkinfo if valid[p] and p not in chosen]
        lcand.sort(key=lambda p: (-linkinfo[p][2], -np.nan_to_num(dv20[p, j])))
        for p in lcand[:6]:
            chosen[p] = "link"
        # sic3
        if i in sic3:
            sc = [p for p in np.nonzero(valid & (dv20[:, j] >= POOL_DV))[0] if sic3.get(p) == sic3[i] and p not in chosen]
            sc.sort(key=lambda p: -dv20[p, j])
            for p in sc[:4]:
                chosen[int(p)] = "sic"
        # random distractors, other 2-digit SIC
        l2 = sic3[i] // 10 if i in sic3 else None
        pool = [int(p) for p in np.nonzero(valid & (dv20[:, j] >= POOL_DV))[0]
                if p in sic3 and sic3[p] // 10 != l2 and p not in chosen]
        need = NCAND - len(chosen)
        if len(pool) < need:
            print("WARN pool short", tid, lead, d0)
            need = len(pool)
        for p in rs.choice(pool, need, replace=False):
            chosen[int(p)] = "random"
        ps = list(chosen)
        rs.shuffle(ps)
        # headlines
        nwl = sorted(nw, key=lambda z: z[0], reverse=True)[:8]
        heads = []
        for t, h, s in nwl:
            e = {"time_ny": t.tz_convert(NY).strftime("%Y-%m-%d %H:%M"), "headline": h}
            if s:
                e["summary"] = s[:300]
            heads.append(e)
        tasks.append(dict(
            task_id=tid, leader=lead, leader_name=name[i], leader_sector=sector[i], date=d0,
            leader_gap_direction="up" if sgn > 0 else "down",
            leader_gap_raw_pct=round(float((O[i, j] / prevC[i, j] - 1) * 100), 2),
            leader_gap_abnormal_pct=round(float(G[i, j] * 100), 2),
            headlines=heads,
            candidates=[dict(symbol=syms[p], name=name[p], sector=sector[p]) for p in ps]))
        for p in ps:
            c_nw = len(window_news(by, syms[p], cal.sdates[j - 1], cal.sdates[j]))
            li = linkinfo.get(p)
            with np.errstate(invalid="ignore", divide="ignore"):
                d0r = (C[p, j] / O[p, j] - 1) - (spC[j] / spO[j] - 1)
                c1 = (C[p, j + 1] / C[p, j] - 1) - (spC[j + 1] / spC[j] - 1) if j + 1 < cal.S else np.nan
            ans.append(dict(
                task_id=tid, leader=lead, date=d0, post_cutoff=bool(pd.Timestamp(d0) >= POST), candidate=syms[p],
                source=chosen[p], corr=meta.get(p, np.nan), link_relation=li[0] if li else "", expected_sign=li[1] if li else np.nan,
                own_headlines=c_nw, gap_signed_bps=sgn * G[p, j] * 1e4, d0_oc_signed_bps=sgn * d0r * 1e4,
                cc_signed_bps=sgn * R[p, j] * 1e4, c1_signed_bps=sgn * c1 * 1e4, dv20=dv20[p, j]))
    # write
    for f in (OUT / "tasks").glob("batch_*.jsonl"):
        f.unlink()
    nb = (len(tasks) + BATCH - 1) // BATCH
    for b in range(nb):
        with open(OUT / "tasks" / f"batch_{b + 1:02d}.jsonl", "w") as fh:
            for t in tasks[b * BATCH:(b + 1) * BATCH]:
                fh.write(json.dumps(t, ensure_ascii=False) + "\n")
    A = pd.DataFrame(ans)
    A.to_csv(OUT / "answers.csv", index=False)
    ev = A.drop_duplicates("task_id")
    print(f"events {len(ev)} pre {int((~ev.post_cutoff).sum())} post {int(ev.post_cutoff.sum())}; batches {nb}")
    print(A.groupby("source").agg(n=("candidate", "size"), gap=("gap_signed_bps", "mean"), d0=("d0_oc_signed_bps", "mean"),
                                  cc=("cc_signed_bps", "mean"), c1=("c1_signed_bps", "mean")).round(1))
    print("cands per task:", A.groupby("task_id").size().value_counts().to_dict())


if __name__ == "__main__":
    main()
