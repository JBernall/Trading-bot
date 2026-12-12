#!/usr/bin/env python
"""Build the BLIND gap-cause sample (cache only, no network).  Run: .venv/bin/python scripts/blind_gap_sample.py
Reuses gap_news_study panel/gap/arm definitions (FIXED v2 design: NO-NEWS = no 8-K information day in [j-3, j]; NEWS = 8-K
accepted in [previous session close, this session open)).  Outputs data/blind_gap/{tasks,answers}.csv, batches/batch_XX.csv.
answers.csv must be kept away from the LLM agents."""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gap_news_study as gns  # noqa: E402

ROOT = gns.ROOT
OUT = ROOT / "data" / "blind_gap"
SEED = 20261205
D0, D1 = pd.Timestamp("2026-07-01"), pd.Timestamp("2026-11-13")
QUOTA = {"NO-NEWS": 120, "NEWS": 30}  # per direction
MAXSYM = 3
BATCH = 30


def load_headlines():
    rows = []
    for f in sorted((ROOT / "data" / "news_pilot" / "news").glob("*.jsonl")):
        for line in f.read_text().splitlines():
            if not line.strip():
                continue
            d = json.loads(line)
            for s in d.get("symbols") or []:
                rows.append((s, pd.Timestamp(d["created_at"]).tz_convert("UTC"), d["headline"]))
    h = pd.DataFrame(rows, columns=["sym", "ts", "headline"])
    return {s: g.sort_values("ts") for s, g in h.groupby("sym")}


def pick(cands, quota, cnt, rng):
    """round-robin over months for even spread; symbol cap; cands: DataFrame with month."""
    lists = {m: list(g.sample(frac=1, random_state=int(rng.integers(1 << 31))).index) for m, g in cands.groupby("month")}
    chosen = []
    while len(chosen) < quota and any(lists.values()):
        for m in sorted(lists):
            while lists[m] and len(chosen) < quota:
                k = lists[m].pop()
                s = cands.at[k, "sym"]
                if cnt.get(s, 0) < MAXSYM:
                    cnt[s] = cnt.get(s, 0) + 1
                    chosen.append(k)
                    break
    return chosen


def main():
    cal = gns.ees.Cal()
    P = gns.build(cal)
    S = cal.S
    G, O, C, prevC, dv20 = P["G"], P["O"], P["C"], P["prevC"], P["dv20"]
    days = pd.to_datetime(pd.Series(cal.sdates))
    inwin = ((days >= D0) & (days <= D1)).to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        raw = O / prevC - 1
        base = (np.abs(G) >= 0.05) & (dv20 >= 1e7) & (prevC >= 5) & np.isfinite(O) & inwin[None, :]
        mkt = np.nanmedian(np.where((dv20 >= 1e6) & (prevC >= 2), raw, np.nan), axis=0)
    base[P["si"]["SPY"]] = False
    arms = {"NO-NEWS": base & ~P["near_past"], "NEWS": base & P["news"]}
    F = P["F"]
    cik = F.drop_duplicates("sym").set_index("sym")["cik"].to_dict()

    def cname(s):
        c = cik.get(s)
        p = ROOT / "data" / "edgar_pilot" / "sub" / f"CIK{int(c):010d}.json" if c is not None else None
        try:
            return json.loads(p.read_text()).get("name", "") if p and p.exists() else ""
        except Exception:
            return ""

    news_items = F[F["jnews"] >= 0].groupby(["i", "jnews"])["items"].agg(lambda s: ",".join(s))
    rng = np.random.default_rng(SEED)
    cnt, sel = {}, []
    for arm, M in arms.items():
        i, j = np.nonzero(M)
        df = pd.DataFrame({"i": i, "j": j, "arm": arm})
        df["sym"] = P["syms"][i]
        df["G"] = G[i, j]
        df["dir"] = np.where(df["G"] > 0, "up", "down")
        df["month"] = [str(cal.sdates[x])[:7] for x in j]
        print(arm, "available", len(df), df.groupby("dir").size().to_dict())
        for d in ("down", "up"):
            sub = df[df["dir"] == d].reset_index(drop=True)
            ch = pick(sub, QUOTA[arm], cnt, rng)
            if len(ch) < QUOTA[arm]:
                print(f"WARNING: {arm} {d} only {len(ch)} of {QUOTA[arm]}")
            sel.append(sub.loc[ch])
    S_ = pd.concat(sel, ignore_index=True)
    i, j = S_["i"].to_numpy(), S_["j"].to_numpy()
    oc = gns.outcomes(P, i, j, S, extra=False)
    sg = np.sign(S_["G"].to_numpy())
    S_["task_id"] = ["t" + "".join(rng.choice(list("0123456789abcdefghjkmnpqrstvwxyz"), 8)) for _ in range(len(S_))]
    assert S_["task_id"].is_unique
    S_["gap_date"] = [str(cal.sdates[x]) for x in j]
    S_["prev_close_time_utc"] = [pd.Timestamp(int(cal.sc[x - 1]), tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ") for x in j]
    S_["open_time_utc"] = [pd.Timestamp(int(cal.so[x]), tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ") for x in j]
    S_["gap_pct"] = (raw[i, j] * 100).round(1)
    S_["company_name"] = S_["sym"].map(cname)
    hl = load_headlines()
    hc, hs = [], []
    for s, x in zip(S_["sym"], j):
        a, b = pd.Timestamp(int(cal.sc[x - 1]), tz="UTC"), pd.Timestamp(int(cal.so[x]), tz="UTC")
        g = hl.get(s)
        g = g[(g.ts >= a) & (g.ts < b)] if g is not None else pd.DataFrame(columns=["ts", "headline"])
        hc.append(len(g))
        hs.append(" || ".join(f"{t.strftime('%Y-%m-%dT%H:%M:%SZ')} {h}" for t, h in zip(g.ts[:5], g.headline[:5])))
    A = pd.DataFrame({
        "task_id": S_["task_id"], "symbol": S_["sym"], "gap_date": S_["gap_date"], "arm": S_["arm"],
        "items_8k": [news_items.get((a, b), "") if arm == "NEWS" else "" for a, b, arm in zip(i, j, S_["arm"])],
        "abnormal_gap_G": S_["G"].round(5), "raw_gap_pct": raw[i, j] * 100,
        "market_gap_flag": (np.abs(mkt[j]) > 0.01).astype(int), "market_median_gap_pct": (mkt[j] * 100).round(3),
        "rev_o0_abn": -sg * oc["o0"], "rev_o0_raw": -sg * (C[i, j] / O[i, j] - 1),
        "rev_o1_abn": -sg * oc["o1"],
        "dollar_vol_20d": dv20[i, j].round(0), "n_headlines_pre_open": hc, "headlines_pre_open": hs})
    OUTT = S_.sample(frac=1, random_state=SEED).reset_index(drop=True)
    cols = ["task_id", "symbol", "company_name", "gap_date", "prev_close_time_utc", "open_time_utc", "gap_pct", "direction"]
    T = OUTT.assign(symbol=OUTT["sym"], direction=OUTT["dir"])[cols]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "batches").mkdir(exist_ok=True)
    for f in (OUT / "batches").glob("batch_*.csv"):
        f.unlink()
    T.to_csv(OUT / "tasks.csv", index=False)
    A.to_csv(OUT / "answers.csv", index=False)
    nb = (len(T) + BATCH - 1) // BATCH
    for b in range(nb):
        T.iloc[b * BATCH:(b + 1) * BATCH].to_csv(OUT / "batches" / f"batch_{b + 1:02d}.csv", index=False)
    print("counts arm x direction x month")
    print(S_.groupby(["arm", "dir", "month"]).size().unstack("month", fill_value=0))
    print("batches", nb, "rows", len(T), "max symbol count", S_["sym"].value_counts().max())
    print("mean reversion bps by arm (o0 abn, o0 raw, o1 abn):")
    print((A.groupby("arm")[["rev_o0_abn", "rev_o0_raw", "rev_o1_abn"]].mean() * 1e4).round(1))
    print("N headlines>0 by arm:", A.assign(h=A.n_headlines_pre_open > 0).groupby("arm")["h"].mean().round(2).to_dict())


if __name__ == "__main__":
    main()
