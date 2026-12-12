"""Blind evaluation set for an AI 'analyst' choosing which collateral peers still have room to move.
Tasks (data/ai_analyst/tasks/batch_NN.jsonl) contain only information stamped <= D = T+2min.
Outcomes live in data/ai_analyst/answers.csv (never shown to the AI).
Run: .venv/bin/python scripts/ai_analyst_tasks.py"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import afterhours_collateral_study as acs  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
AD = ROOT / "data" / "afterhours"
OUT = ROOT / "data" / "ai_analyst"
NY = "America/New_York"
MIN = acs.MIN
SEED = 7
START = "2026-07-01"
PER_BATCH = 15
REL = {"corr 0.45-0.60": "moderate correlation", "corr>=0.60": "high correlation", "supplier": "supplier",
       "customer": "customer", "ecosystem": "ecosystem", "competitor": "competitor"}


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


def load_news():
    rows = []
    for f in sorted((ROOT / "data" / "news_pilot" / "news").glob("*.jsonl")):
        for line in f.read_text().splitlines():
            if line.strip():
                rows.append(json.loads(line))
    by = {}
    for n in rows:
        ts = pd.Timestamp(n["created_at"]).value
        for s in n.get("symbols") or []:
            by.setdefault(s, []).append((ts, n["headline"]))
    return {s: sorted(v) for s, v in by.items()}


def hl(news, sym, lo, hi):
    return [(t, h) for t, h in news.get(sym, []) if lo < t <= hi]


def nyt(ns, fmt="%H:%M"):
    return pd.Timestamp(ns, tz="UTC").tz_convert(NY).strftime(fmt)


def r4(x):
    return None if x is None or not np.isfinite(x) else round(float(x), 4)


def main():
    rng = np.random.default_rng(SEED)
    ent = pd.read_csv(ROOT / "results" / "afterhours_collateral_entries.csv.gz")
    ent = ent[(ent["date"] >= START) & (ent["kind"] == "real")]
    tg = pd.read_csv(AD / "events_trig.csv.gz").set_index("eid")
    ev = pd.read_csv(AD / "events.csv.gz").set_index("eid")
    ses = pd.read_csv(AD / "sessions.csv.gz").set_index("j")
    info, news = ticker_info(), load_news()
    eids = [e for e, g in ent.groupby("eid") if g["entry"].sum() >= 2 and e in tg.index]
    order = [eids[i] for i in rng.permutation(len(eids))]
    ids = rng.permutation(10**6)[:len(order)]
    tasks, ans = [], []
    for eid, tid in zip(order, ids):
        tid = f"t{tid:06d}"
        g, g_ev = tg.loc[eid], ev.loc[eid]
        lead, T, d = g["leader"], int(g["T"]), g["d"]
        D = T + 2 * MIN
        j = int(ent.loc[ent.eid == eid, "j"].iloc[0])
        c0, o0 = int(ses.loc[j - 1, "sc"]), int(ses.loc[j, "so"])
        B = acs.load_bars(AD / "bars" / f"R_{eid}.csv.gz")
        S, L = B["SPY"], B.get(lead)
        refS, refL = acs.ref_close(S, c0), acs.ref_close(L, c0)
        tmin = c0 + MIN
        lmove = (acs.px_at(L, T, refL, tmin) / refL - 1) * 100
        smove = (acs.px_at(S, T, refS, tmin) / refS - 1) * 100
        lh = hl(news, lead, c0, D)[-8:]
        cands = []
        for r in ent[ent.eid == eid].itertuples():
            a = B.get(r.psym)
            ref = acs.ref_close(a, c0) if a is not None else np.nan
            mv, since = None, None
            if a is not None and np.isfinite(ref):
                k = int(np.searchsorted(a.t, D, "left")) - 1  # last bar starting before D
                if k >= 0 and a.t[k] >= tmin:
                    mv, since = (a.c[k] / ref - 1) * 100, int((D - (a.t[k] + MIN)) // MIN)
            nm, sec = info.get(r.psym, (None, None))
            cands.append(dict(symbol=r.psym, name=nm, sector=sec, relation=REL[r.ptype], corr_250d=r4(r.corr),
                              move_pct=r4(mv), minutes_since_last_trade=since, dollar_volume_20d=round(float(r.dv20_p)),
                              n_headlines=len(hl(news, r.psym, c0, D))))
            if r.entry:
                ke = int(np.searchsorted(a.t, D, "left"))
                xb = int(np.searchsorted(a.t, o0, "left"))
                raw = (a.o[xb] / a.o[ke] - 1) * 1e4
                spy = (acs.spy_open_at(S, a.t[xb]) / acs.spy_open_at(S, a.t[ke]) - 1) * 1e4
                ans.append(dict(task_id=tid, leader=lead, date=r.date, session=g["sess"], T=nyt(T), candidate=r.psym,
                                relation=REL[r.ptype], corr=r.corr, cand_move_at_D_pct=mv, entry_time=nyt(a.t[ke]),
                                gross_signed_bps=r.g0930, raw_bps=raw, spy_bps=spy, total_c2o_signed_bps=r.tot,
                                total_c2o_raw_bps=(a.o[xb] / ref - 1) * 1e4, dollar_volume_20d=r.dv20_p,
                                leader_dir=int(d)))
        cands = [cands[i] for i in rng.permutation(len(cands))]
        nm, sec = info.get(lead, (None, None))
        tasks.append(dict(task_id=tid, leader=lead, name=nm, sector=sec,
                          session="after-hours" if g["sess"] == "AH" else "pre-market", T_new_york=nyt(T),
                          leader_move_pct=r4(lmove), spy_move_pct=r4(smove), has_headlines=bool(lh),
                          leader_headlines=[dict(time_ny=nyt(t, "%m-%d %H:%M"), headline=h) for t, h in lh],
                          candidates=cands))
    for old in (OUT / "tasks").glob("batch_*.jsonl"):
        old.unlink()
    files = []
    for b in range(0, len(tasks), PER_BATCH):
        p = OUT / "tasks" / f"batch_{b // PER_BATCH:02d}.jsonl"
        p.write_text("".join(json.dumps(t) + "\n" for t in tasks[b:b + PER_BATCH]))
        files.append(p.name)
    A = pd.DataFrame(ans)
    A.to_csv(OUT / "answers.csv", index=False)
    sess = {t["task_id"]: t["session"] for t in tasks}
    hh = {t["task_id"]: t["has_headlines"] for t in tasks}
    print("events", len(tasks), "AH", sum(v == "after-hours" for v in sess.values()), "PM", sum(v == "pre-market" for v in sess.values()),
          "with headlines", sum(hh.values()), "without", len(hh) - sum(hh.values()))
    print("candidates/event median", np.median([len(t["candidates"]) for t in tasks]),
          "entries/event median", A.groupby("task_id").size().median())
    print("batches", len(files), files[0], "...", files[-1])
    chk = (A.leader_dir * (A.raw_bps - A.spy_bps) - A.gross_signed_bps).abs().max()
    print("max |signed - dir*(raw-spy)|", chk)
    for nm, x in [("all", A)] + [(s, A[A.session == s]) for s in ("AH", "PM")]:
        v, cl = x.gross_signed_bps.to_numpy(), x.date.to_numpy()
        m = v.mean()
        se = np.sqrt(sum((v[cl == c] - m).sum() ** 2 for c in np.unique(cl))) / len(v)
        print(f"{nm}: n={len(v)} clusters={len(np.unique(cl))} mean signed gross={m:.1f} bps t={m / se:.2f}")
    print(json.dumps({**{k: v for k, v in tasks[0].items() if k != "candidates"}, "candidates": tasks[0]["candidates"][:2]}, indent=1))


if __name__ == "__main__":
    main()
