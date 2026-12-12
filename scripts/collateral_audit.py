#!/usr/bin/env python
"""Adversarial audit of two NULL studies (cache only, NO network, read-only on every existing file):
  A. scripts/collateral_study.py      (leader 8-K gap -> peers 09:35..15:55 / C1 / C5)
  B. scripts/earnings_transfer_study.py (early 2.02 reporters -> not-yet-reported SIC3 peers drift)
Prints all numbers used in results/collateral_audit.md.

Run: .venv/bin/python scripts/collateral_audit.py
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collateral_study as cs  # noqa: E402  (definitions only; no network unless stage_minute is called)
import earnings_transfer_study as ets  # noqa: E402

ROOT = cs.ROOT
NY = "America/New_York"
pd.set_option("display.width", 220)
pd.set_option("display.max_columns", 40)
pd.set_option("display.max_colwidth", 200)
NSUB = {"A": 0, "B": 0}


def cl(x, g):
    x = np.asarray(x, float)
    g = np.asarray(g)
    m = np.isfinite(x)
    n, mu, se = ets.cl_mean(x[m], g[m])
    return n, mu, se


def line(lbl, x, g, scale=1e4):
    n, mu, se = cl(x, g)
    print(f"  {lbl:<58s} n={n:6d} mean={mu * scale:+8.1f} se={se * scale:6.1f} t={mu / se if se else np.nan:+6.2f} "
          f"MDE(t=2.5)={2.5 * se * scale:6.1f}")
    return n, mu * scale, se * scale


def hdr(s):
    print("\n" + "=" * 110 + "\n" + s + "\n" + "=" * 110)


# ====================================================================================================== A
def load_raw_minute(date):
    fs = [f for d in cs.OLD_MIN for f in d.glob(f"{date}_*.csv.gz")]
    if not fs:
        return None
    df = pd.concat([pd.read_csv(f, usecols=["sym", "t", "o", "c", "v"]) for f in fs], ignore_index=True)
    df["ts"] = pd.to_datetime(df["t"], utc=True).dt.tz_convert(NY)
    df["hm"] = df["ts"].dt.strftime("%H:%M")
    return df.drop_duplicates(["sym", "t"])


def hand_px(df, sym):
    g = df[df["sym"] == sym].sort_values("ts")
    e = g[g["hm"] == "09:35"]
    x = g[(g["hm"] <= "15:55") & (g["hm"] >= "15:25")]
    if not len(e) or not len(x):
        return np.nan, np.nan
    return float(e["o"].iloc[0]), float(x["c"].iloc[-1])


def audit_A():
    hdr("A. COLLATERAL STUDY")
    P = cs.load_panel_arrays()
    E, A = cs.build_trades()
    F = cs.load_feat()
    cal, syms, O, C, G, R, sp = P["cal"], P["syms"], P["O"], P["C"], P["G"], P["R"], P["sp"]
    ev = A[(A["kind"] == "event") & (A["pop"] == "PRIMARY") & (~A["own_news"].astype(bool))].copy()
    pl = A[(A["kind"] == "placebo") & (~A["own_news"].astype(bool))].copy()
    Ep = E[E["pop"] == "PRIMARY"].copy()

    # ---------- 1. sign conventions: hand reconstruction from raw daily + raw minute bars
    hdr("A1. Hand reconstruction (raw daily bars for gaps, raw 1-min bars for 09:35->15:55)")
    reused = pd.read_csv(cs.CD / "feat" / "reused.csv.gz")
    have = set(zip(reused["j"], reused["sym"]))
    cand = ev[ev["def"] == "corr"].copy()
    cand["ok"] = [(j, s) in have and (j, "SPY") in have for j, s in zip(cand["j"], cand["sym"])]
    cand = cand[cand["ok"] & np.isfinite(cand["s_M1555"])]
    # 5 events: mix of up/down leaders, distinct days
    picks = []
    for d in ("down", "up", "down", "up", "down"):
        c = cand[(cand["dir"] == d) & (~cand["eid"].isin([p[0] for p in picks]))]
        c = c[~c["j"].isin([p[1] for p in picks])]
        r = c.sample(1, random_state=len(picks)).iloc[0]
        picks.append((r["eid"], r["j"], r["sym"]))
    rows = []
    for eid, j, psym in picks:
        e = E[E["eid"] == eid].iloc[0]
        li, pi = int(e["i"]), int(cs.np.nonzero(syms == psym)[0][0])
        lg = (O[li, j] / C[li, j - 1] - 1) - (O[sp, j] / C[sp, j - 1] - 1)
        pg = (O[pi, j] / C[pi, j - 1] - 1) - (O[sp, j] / C[sp, j - 1] - 1)
        df = load_raw_minute(cal.sdates[j])
        pe, px = hand_px(df, psym)
        se_, sx = hand_px(df, "SPY")
        r1555 = (px / pe - 1) - (sx / se_ - 1)
        sgn = 1 if lg > 0 else -1
        a = A[(A["eid"] == eid) & (A["sym"] == psym) & (A["kind"] == "event") & (A["def"] == "corr")].iloc[0]
        rows.append(dict(date=str(cal.sdates[j]), leader=e["sym"], lead_gap_hand=f"{lg * 100:+.2f}%", lead_gap_script=f"{e['G'] * 100:+.2f}%",
                         peer=psym, peer_gap_hand=f"{pg * 100:+.2f}%", peer_gap_script=f"{a['g_p'] * 100:+.2f}%",
                         cont_bps_hand=f"{sgn * r1555 * 1e4:+.1f}", cont_bps_script=f"{a['s_M1555']:+.1f}",
                         CONT_net_script=f"{a['s_M1555'] - a['cost_CONT_M1555']:+.1f}",
                         side=("short peer" if sgn < 0 else "long peer")))
    print(pd.DataFrame(rows).to_string(index=False))

    # ---------- 2a. correlation window
    hdr("A2a. Correlation window: recompute corr for a leader-peer pair over windows ending t-2 / t-1 / t")
    for eid, j, psym in picks[:3]:
        e = E[E["eid"] == eid].iloc[0]
        li, pi = int(e["i"]), int(np.nonzero(syms == psym)[0][0])
        a = A[(A["eid"] == eid) & (A["sym"] == psym) & (A["kind"] == "event") & (A["def"] == "corr")].iloc[0]
        out = []
        for end in (j - 2, j - 1, j):
            x, y = R[li, end - 249:end + 1], R[pi, end - 249:end + 1]
            m = np.isfinite(x) & np.isfinite(y)
            out.append(f"end={cal.sdates[end]}: corr={np.corrcoef(x[m], y[m])[0, 1]:.4f} beta={np.polyfit(x[m], y[m], 1)[0]:.3f}")
        print(f"  {e['sym']} {cal.sdates[j]} peer {psym}: script corr={a['corr']:.4f} beta={a['beta']:.3f} | " + " | ".join(out))
    lead_as_peer = (A["pi"] == A["li"]).sum()
    print(f"  rows where peer == leader: {lead_as_peer}")

    # ---------- 2b. peers of well-known leaders
    hdr("A2b. Peers of well-known leader events (PRIMARY, corr def; before own-news exclusion)")
    allev = A[(A["kind"] == "event") & (A["pop"] == "PRIMARY")]
    for s in ("NVDA", "AAPL", "META", "TSLA", "NFLX", "AMD", "INTC", "JPM"):
        es = Ep[Ep["sym"] == s].sort_values("date")
        if not len(es):
            continue
        e = es.iloc[len(es) // 2]
        pp = allev[(allev["eid"] == e["eid"]) & (allev["def"] == "corr")].sort_values("rank")
        ps = allev[(allev["eid"] == e["eid"]) & (allev["def"] == "sic")].sort_values("rank")
        print(f"  {s} {e['date'].date()} gap {e['G'] * 100:+.1f}%  corr peers: "
              + ", ".join(f"{r.sym}({r.corr:.2f},b={r.beta:.2f},gap{r.g_p * 100:+.1f}%)" for r in pp.itertuples()))
        print(f"      sic peers: " + ", ".join(f"{r.sym}" for r in ps.itertuples()))

    # ---------- 2c. collateral at the open
    hdr("A2c. Collateral at the open: peer abnormal overnight gap signed by leader direction (peers excl. own news)")
    for dname in ("corr", "sic"):
        d = ev[ev["def"] == dname]
        sg = d["sgn"] * d["g_p"]
        line(f"PRIMARY {dname}: signed peer gap (bps)", sg, d["j"])
        line(f"PRIMARY {dname}: signed EXPECTED gap beta*G (bps)", d["sgn"] * d["exp_g"], d["j"])
        print(f"    mean |leader gap| {d['G'].abs().mean() * 1e4:.0f} bps; median beta {d['beta'].median():.2f}; "
              f"ratio signed peer gap / |leader gap| = {sg.mean() / d['G'].abs().mean():.3f}; "
              f"ratio realised / expected = {sg.mean() / (d['sgn'] * d['exp_g']).mean():.2f}")
        X = d["G"].to_numpy()
        Y = d["g_p"].to_numpy()
        m = np.isfinite(X) & np.isfinite(Y)
        print(f"    OLS slope of peer gap on leader gap (pass-through): {np.polyfit(X[m], Y[m], 1)[0]:.3f}; "
              f"share peers gapping in leader's direction: {(sg > 0).mean():.3f}")
        for ld in ("down", "up"):
            dd = d[d["dir"] == ld]
            line(f"   {dname} leader {ld}: signed peer gap", dd["sgn"] * dd["g_p"], dd["j"])
    line("PLACEBO corr: signed peer gap (quiet leader day)", pl["sgn"] * pl["g_p"], pl["j"])
    plr = pl.copy()
    g, x = plr["g_p"].to_numpy(), plr["exp_g"].to_numpy()
    plr["resp2"] = np.where(~np.isfinite(x) | ~np.isfinite(g), "NA",
                            np.where((np.sign(g) != np.sign(x)) | (np.abs(g) < 0.5 * np.abs(x)), "UNDER",
                                     np.where(np.abs(g) > 1.5 * np.abs(x), "OVER", "IN-LINE")))
    ec = ev[ev["def"] == "corr"]
    print(f"  UNDER share: real events {(ec['resp'] == 'UNDER').mean():.3f} vs PLACEBO days with the same expected gap "
          f"{(plr['resp2'] == 'UNDER').mean():.3f}  -> UNDER is what pure noise produces")
    print(f"  IN-LINE+OVER share: real {(ec['resp'] != 'UNDER').mean():.3f}, placebo {(plr['resp2'] != 'UNDER').mean():.3f}")
    # by corr level
    for lo, hi in ((0.3, 0.45), (0.45, 0.6), (0.6, 1.01)):
        d = ec[(ec["corr"] >= lo) & (ec["corr"] < hi)]
        print(f"  corr {lo:.2f}-{hi:.2f}: n={len(d)} signed peer gap {(d['sgn'] * d['g_p']).mean() * 1e4:+.1f} bps, "
              f"slope {np.polyfit(d['G'], d['g_p'].fillna(0), 1)[0]:.3f}, beta med {d['beta'].median():.2f}")

    # where does the D0 drift go? open -> 09:35 vs 09:35 -> 15:55
    hdr("A2d. Intraday split: open print -> 09:35 vs 09:35 -> 15:55 (CONT-signed, gross bps; corr peers, PRIMARY)")
    sj, jj = ev["sym"].to_numpy(), ev["j"].to_numpy()
    idx = pd.MultiIndex.from_arrays([jj, sj])
    o930, e35 = F["o930"].reindex(idx).to_numpy(), F["e35"].reindex(idx).to_numpy()
    spf = F.xs("SPY", level="sym")
    so930, se35 = spf["o930"].reindex(jj).to_numpy(), spf["e35"].reindex(jj).to_numpy()
    with np.errstate(all="ignore"):
        ev["r_first5"] = (e35 / o930 - 1) - (se35 / so930 - 1)
    ev["s_first5"] = ev["sgn"] * ev["r_first5"] * 1e4
    for dname in ("corr", "sic"):
        d = ev[ev["def"] == dname]
        for per in ("DISC", "CONF", "ALL"):
            dd = d if per == "ALL" else d[d["period"] == per]
            print(f"  {dname} {per}: D0 open->close {dd['s_D0'].mean():+.1f} | open->09:35 {dd['s_first5'].mean():+.1f} | "
                  f"09:35->15:55 {dd['s_M1555'].mean():+.1f} | C1 {dd['s_C1'].mean():+.1f} | C5 {dd['s_C5'].mean():+.1f}  (n={len(dd)})")

    # ---------- 4. power
    hdr("A4. Power: SE and MDE (t=2.5) of gross CONT, 09:35->15:55, peers excl. own news")
    for dname in ("corr", "sic"):
        d = ev[ev["def"] == dname]
        for ld in ("down", "up"):
            for per in ("DISC", "CONF"):
                dd = d[(d["dir"] == ld) & (d["period"] == per)]
                line(f"{dname} {ld} {per} M1555", dd["s_M1555"] / 1e4, dd["j"])
        line(f"{dname} POOLED (both dirs, both periods) M1555", d["s_M1555"] / 1e4, d["j"])
        line(f"{dname} POOLED C1", d["s_C1"] / 1e4, d["j"])
        line(f"{dname} POOLED C5", d["s_C5"] / 1e4, d["j"])
    # per-event average (peers averaged within event): the right unit if peers are correlated
    d = ev[ev["def"] == "corr"].groupby(["eid", "j"])["s_M1555"].mean().reset_index()
    line("corr POOLED, event-average of peers (unit = event) M1555", d["s_M1555"] / 1e4, d["j"])
    nb = ev[ev["def"] == "corr"]
    print(f"  95% CI pooled corr M1555: see mean +- 1.96 se above; costs (CONT) median "
          f"{np.nanmedian(np.where(nb['G'] < 0, nb['cost_CONT_M1555'], nb['cost_CONT_M1555'])):.1f} bps")

    # ---------- 5. post-hoc sub-populations
    hdr("A5. POST-HOC sub-populations (PRIMARY, excl. own news, CONT gross bps, both periods shown)")
    d = ev.copy()
    d["agap"] = d["G"].abs()
    ldv = Ep.set_index("eid")["dv20"]
    d["ldv"] = d["eid"].map(ldv)
    lf = Ep.set_index("eid")
    lj, ls = lf["j"].to_numpy(), lf["sym"].to_numpy()
    li_ = pd.MultiIndex.from_arrays([lj, ls])
    with np.errstate(all="ignore"):
        lfirst = (F["e35"].reindex(li_).to_numpy() / F["o930"].reindex(li_).to_numpy() - 1) - \
                 (spf["e35"].reindex(lj).to_numpy() / spf["o930"].reindex(lj).to_numpy() - 1)
    lf = lf.assign(lfirst=np.where(lf["G"] > 0, 1, -1) * lfirst)
    d["lead_first5_cont"] = d["eid"].map(lf["lfirst"])
    subs = {
        "|gap| 5-7%": d["agap"] < 0.07, "|gap| 7-10%": (d["agap"] >= 0.07) & (d["agap"] < 0.10),
        "|gap| 10-15%": (d["agap"] >= 0.10) & (d["agap"] < 0.15), "|gap| >=15%": d["agap"] >= 0.15,
        "leader dv20 >= $1B": d["ldv"] >= 1e9, "leader dv20 >= $3B": d["ldv"] >= 3e9,
        "corr >= 0.5": d["corr"] >= 0.5, "corr >= 0.6": d["corr"] >= 0.6, "corr >= 0.7": d["corr"] >= 0.7,
        "peer rank 0-2": d["rank"] <= 2, "peer liq >= $100M": d["dv20"] >= 100e6,
        "peer gapped WITH leader >= 1%": d["sgn"] * d["g_p"] >= 0.01,
        "peer gapped AGAINST leader": d["sgn"] * d["g_p"] < 0,
        "peer UNDER": d["resp"] == "UNDER",
        "leader continued open->09:35": d["lead_first5_cont"] > 0,
        "leader reversed open->09:35": d["lead_first5_cont"] < 0,
        "mega: leader dv20>=$1B & |gap|>=7% & corr>=0.5": (d["ldv"] >= 1e9) & (d["agap"] >= 0.07) & (d["corr"] >= 0.5),
    }
    res = []
    for nm, m in subs.items():
        for dname in ("corr", "sic"):
            for ld in ("down", "up", "both"):
                dd = d[m & (d["def"] == dname) & ((d["dir"] == ld) if ld != "both" else True)]
                for h in ("M1555", "C5"):
                    NSUB["A"] += 1
                    rr = dict(sub=nm, peers=dname, leader=ld, h=h)
                    for per in ("DISC", "CONF"):
                        q = dd[dd["period"] == per]
                        n, mu, se = cl(q["s_" + h], q["j"])
                        rr.update({f"n_{per}": n, f"g_{per}": mu, f"t_{per}": mu / se if se else np.nan})
                    n, mu, se = cl(dd["s_" + h], dd["j"])
                    rr.update(n=n, g=mu, t=mu / se if se else np.nan)
                    res.append(rr)
    S = pd.DataFrame(res)
    big = S[((S["h"] == "M1555") & (S["g"].abs() > 40)) | ((S["h"] == "C5") & (S["g"].abs() > 150))]
    print(f"  sub-populations examined: {NSUB['A']} (17 filters x 2 peer defs x 3 dir x 2 horizons)")
    print("  passing size bar (|gross| > 40 intraday / > 150 C5), any sign:")
    print(big.round(2).to_string(index=False))
    cons = S[(np.sign(S["g_DISC"]) == np.sign(S["g_CONF"])) & (S["t"].abs() > 3)]
    print("  same sign in DISC and CONF and pooled |t| > 3:")
    print(cons.round(2).sort_values("t").to_string(index=False))
    return dict(ev=ev, S=S)


# ====================================================================================================== B
def audit_B():
    hdr("B. EARNINGS TRANSFER STUDY")
    cal = ets.Cal()
    syms, si, O, C, V = ets.load_panel(cal)
    spyi = si["SPY"]
    fl = pd.read_csv(ets.DATA / "filings_8k.csv.gz", keep_default_na=False, usecols=["sym", "cik"]).drop_duplicates("sym")
    SIC = ets.load_sic(fl)
    EV, DV, _ = ets.build_events(cal, syms, si, C, V, SIC)
    T = pd.read_csv(ets.RES / "earnings_transfer_signals.csv", keep_default_na=False, na_values=[""])
    T3 = T[T["thr"] == 0.03].copy()
    SO, SC = O[spyi], C[spyi]
    f = pd.read_csv(ets.DATA / "filings_8k.csv.gz", keep_default_na=False)
    f = f[f["items"].str.contains("2.02", regex=False)]

    # ---------- 1. hand reconstruction
    hdr("B1. Hand reconstruction of 5 primary (3%) trades from raw daily bars and raw 8-K timestamps")
    rng = np.random.default_rng(7)
    pick = T3[T3["npeers"].between(1, 4)].iloc[rng.choice(int(T3["npeers"].between(1, 4).sum()), 5, replace=False)]
    for r in pick.itertuples():
        p = r.sym
        fp = f[f["sym"] == p].copy()
        fp["ny"] = pd.to_datetime(fp["ts"], unit="ns", utc=True).dt.tz_convert(NY)
        tday = pd.Timestamp(cal.sdates[r.trig])
        nxt = fp[fp["ny"].dt.tz_localize(None) > tday].sort_values("ny").iloc[0]
        # first session whose close is after acceptance
        e_hand = int(np.searchsorted(cal.sc, int(nxt["ts"]), "right"))
        print(f"\n  P={p} trigger {cal.sdates[r.trig]} S={r.S * 100:+.2f}% dir={r.dir:+d}; P's next 2.02 accepted {nxt['ny']} "
              f"-> e(hand)={cal.sdates[e_hand]} e(script)={cal.sdates[r.e]}; entry {cal.sdates[r.entry]} (open) exit {cal.sdates[r.exit]} (close)")
        tot = []
        for tok in r.peers.split(";"):
            s, pct = tok.split(":")
            s = s.replace("...", "")
            fs = f[f["sym"] == s].copy()
            fs["d0"] = np.searchsorted(cal.sc, fs["ts"].to_numpy(np.int64), "right")
            fs = fs[(fs["d0"] <= r.trig) & (fs["d0"] >= r.trig - 40)].sort_values("d0")
            d0 = int(fs["d0"].iloc[-1])
            k = si[s]
            Rh = (C[k, d0] / C[k, d0 - 1] - 1) - (SC[d0] / SC[d0 - 1] - 1)
            acc = pd.Timestamp(int(fs["ts"].iloc[-1]), tz="UTC").tz_convert(NY)
            tot.append(Rh)
            print(f"    early peer {s}: 8-K {acc:%Y-%m-%d %H:%M} -> d0 {cal.sdates[d0]}, R hand {Rh * 100:+.2f}% (script {pct})")
        pi = si[p]
        ab = (C[pi, r.exit] / O[pi, r.entry] - 1) - (SC[r.exit] / SO[r.entry] - 1)
        print(f"    S hand {np.mean(tot) * 100:+.2f}%  |  abnormal entry->exit hand {ab * 1e4:+.1f} bps, script ab_0 {r.ab_0 * 1e4:+.1f}; "
              f"signed hand {r.dir * ab * 1e4:+.1f}, script gross_0 {r.gross_0 * 1e4:+.1f}, net_0 {r.net_0 * 1e4:+.1f}")

    # ---------- 3. timing
    hdr("B3. Timing: P's signed abnormal return around the trigger (same-day transfer vs later drift), primary 3% trades")
    pi = T3["sym"].map(si).to_numpy()
    t = T3["trig"].to_numpy()
    dr = T3["dir"].to_numpy()

    def ab_cc(a, b):  # close a -> close b
        return (C[pi, b] / C[pi, a] - 1) - (SC[b] / SC[a] - 1)

    with np.errstate(all="ignore"):
        pre = dr * ab_cc(t - 6, t - 1)
        same = dr * ab_cc(t - 1, t)
        ovn = dr * ((O[pi, t + 1] / C[pi, t] - 1) - (SO[t + 1] / SC[t] - 1))
        d1 = dr * ((C[pi, t + 1] / O[pi, t + 1] - 1) - (SC[t + 1] / SO[t + 1] - 1))
    g = T3["entry"].to_numpy()
    for per in ("disc", "conf", "all"):
        m = np.ones(len(T3), bool) if per == "all" else (T3["period"] == per).to_numpy()
        print(f"  [{per}]")
        line("P signed abn, close t-6 -> close t-1 (pre)", pre[m], g[m])
        line("P signed abn, close t-1 -> close t (SAME DAY as early reaction)", same[m], g[m])
        line("P signed abn, close t -> open t+1 (overnight, missed)", ovn[m], g[m])
        line("P signed abn, open t+1 -> close t+1 (first traded day)", d1[m], g[m])
        line("P signed abn, full hold (script gross_0)", T3["gross_0"].to_numpy()[m], g[m])
        print(f"    mean |S| at trigger {np.abs(T3['S'].to_numpy()[m]).mean() * 1e4:.0f} bps -> same-day pass-through "
              f"{np.nanmean(same[m]) / np.abs(T3['S'].to_numpy()[m]).mean():.3f}")
    # with larger signal & more peers
    m = (np.abs(T3["S"]) >= 0.05).to_numpy() & (T3["npeers"] >= 2).to_numpy()
    line("POST-HOC |S|>=5% & >=2 peers: same-day signed", same[m], g[m])

    # announcer-level same-day co-movement, all SIC3 pairs (not only first triggers)
    hdr("B3b. Same-day co-movement of ALL not-yet-reported SIC3 peers on each announcer's d0 (announcers |R| >= 3%)")
    A = EV[EV["ann"] & (EV["sic3"] != "") & (EV["R"].abs() >= 0.03)]
    byI = {i: np.sort(g["e"].to_numpy()) for i, g in EV.groupby("i")}
    grp = {k: g for k, g in EV[EV["sic3"] != ""].groupby("sic3")}
    xs, gs, ys2 = [], [], []
    for r in A.sample(min(len(A), 6000), random_state=1).itertuples():
        mem = grp[r.sic3]
        for q in mem["i"].unique():
            if q == r.i:
                continue
            ea = byI[q]
            k = np.searchsorted(ea, r.e + 2, "left")  # next own earnings >= d0+2 and within 45 days
            if k >= len(ea) or (cal.sd64[ea[k]] - cal.sd64[r.e]).astype(int) > 45:
                continue
            if k > 0 and ea[k - 1] >= r.e - 1:
                continue
            if not (np.isfinite(DV[q, r.e - 1]) and DV[q, r.e - 1] >= 10e6):
                continue
            y = (C[q, r.e] / C[q, r.e - 1] - 1) - (SC[r.e] / SC[r.e - 1] - 1)
            y2 = (C[q, min(r.e + 5, cal.S - 1)] / C[q, r.e] - 1) - (SC[min(r.e + 5, cal.S - 1)] / SC[r.e] - 1)
            if np.isfinite(y):
                xs.append(np.sign(r.R) * y)
                ys2.append(np.sign(r.R) * y2)
                gs.append(r.e)
    xs, gs, ys2 = np.array(xs), np.array(gs), np.array(ys2)
    line("peer signed abn on announcer d0 (close d0-1 -> close d0)", xs, gs)
    line("peer signed abn close d0 -> close d0+5", ys2, gs)

    # 8-K lag check: |R| around d0 for announcers
    hdr("B3c. Is d0 the reaction day? mean |abnormal close-close| of reporters at d0-2..d0+2 (8-K lag would show at d0-1)")
    Ae = EV[EV["ann"]]
    ii, ee = Ae["i"].to_numpy(), Ae["e"].to_numpy()
    for k in (-2, -1, 0, 1, 2):
        e2 = np.clip(ee + k, 1, cal.S - 1)
        with np.errstate(all="ignore"):
            x = np.abs((C[ii, e2] / C[ii, e2 - 1] - 1) - (SC[e2] / SC[e2 - 1] - 1))
        print(f"  d0{k:+d}: mean |abn| {np.nanmean(x) * 1e4:6.0f} bps, share > 5% {np.nanmean(x > 0.05):.3f}")
    # P side: last held day (exit = e-1) vs own reaction
    pe = T3["e"].to_numpy()
    with np.errstate(all="ignore"):
        lastd = np.abs((C[pi, pe - 1] / C[pi, pe - 2] - 1) - (SC[pe - 1] / SC[pe - 2] - 1))
        ownd = np.abs((C[pi, pe] / C[pi, pe - 1] - 1) - (SC[pe] / SC[pe - 1] - 1))
        early = np.abs((C[pi, pe - 4] / C[pi, pe - 5] - 1) - (SC[pe - 4] / SC[pe - 5] - 1))
    print(f"  P |abn| on e-4 {np.nanmean(early) * 1e4:.0f} bps, on e-1 (last day held) {np.nanmean(lastd) * 1e4:.0f} bps, "
          f"on e (own report) {np.nanmean(ownd) * 1e4:.0f} bps; share of trades with |abn|>8% on last held day {np.nanmean(lastd > 0.08):.3f} "
          f"(vs e-4 {np.nanmean(early > 0.08):.3f})")

    # ---------- 4. power
    hdr("B4. Power: SE / MDE of gross (SPY-abnormal), primary 3% SIC3")
    for per in ("disc", "conf"):
        q = T3[T3["period"] == per]
        line(f"{per} pooled full hold", q["gross_0"], q["day"])
        line(f"{per} pooled first 1 session", q["gross_1"], q["day"])
    line("ALL periods pooled full hold (day clusters)", T3["gross_0"], T3["day"])
    line("ALL periods pooled full hold (industry-quarter clusters)", T3["gross_0"], T3["iq"])
    line("ALL periods pooled first 1 session", T3["gross_1"], T3["day"])
    line("ALL periods pooled first 5 sessions", T3["gross_5"], T3["day"])
    # per-session normalised
    line("ALL full hold per session held (gross_0/k)", T3["gross_0"] / T3["k"], T3["day"])
    print(f"  cost: median {T3['cost_0'].median() * 1e4:.1f} bps (long {T3[T3.dir > 0]['cost_0'].median() * 1e4:.1f}, "
          f"short {T3[T3.dir < 0]['cost_0'].median() * 1e4:.1f}); liq mix {T3['liq'].value_counts(normalize=True).round(2).to_dict()}")

    # ---------- 5. post-hoc
    hdr("B5. POST-HOC sub-populations (primary 3% SIC3 trades, gross bps, signed)")
    Rm = EV.set_index("id")
    maxdv = []
    for r in T3.itertuples():
        best = 0.0
        for tok in r.peers.replace("...", "").split(";"):
            s = tok.split(":")[0]
            k = si.get(s)
            if k is not None and np.isfinite(DV[k, r.trig - 1]):
                best = max(best, DV[k, r.trig - 1])
        maxdv.append(best)
    T3["maxdv"] = maxdv
    T3["same"] = same
    subs = {"|S|>=5%": T3["S"].abs() >= 0.05, "|S|>=8%": T3["S"].abs() >= 0.08, "npeers>=2": T3["npeers"] >= 2,
            "npeers>=3": T3["npeers"] >= 3, "P liq >$100M": T3["liq"] == ">100M", "P liq 10-25M": T3["liq"] == "10-25M",
            "largest early reporter dv >= $500M": T3["maxdv"] >= 5e8, "hold >= 10 sessions": T3["k"] >= 10,
            "P did NOT move same day (|same|<0.5%)": T3["same"].abs() < 0.005,
            "P moved against signal same day": T3["same"] < -0.01,
            "|S|>=5% & npeers>=2 & P liq>$25M": (T3["S"].abs() >= 0.05) & (T3["npeers"] >= 2) & (T3["liq"] != "10-25M")}
    res = []
    for nm, m in subs.items():
        for sd in ("long", "short", "both"):
            q = T3[m & ((T3["side"] == sd) if sd != "both" else True)]
            for h in (0, 1, 5):
                NSUB["B"] += 1
                rr = dict(sub=nm, side=sd, h={0: "full", 1: "first1", 5: "first5"}[h])
                for per in ("disc", "conf"):
                    qq = q[q["period"] == per]
                    n, mu, se = cl(qq[f"gross_{h}"], qq["day"])
                    rr.update({f"n_{per}": n, f"g_{per}": mu * 1e4, f"t_{per}": mu / se if se else np.nan})
                n, mu, se = cl(q[f"gross_{h}"], q["day"])
                rr.update(n=n, g=mu * 1e4, t=mu / se if se else np.nan)
                res.append(rr)
    S = pd.DataFrame(res)
    print(f"  sub-populations examined: {NSUB['B']}")
    print(S.round(2).to_string(index=False))
    return dict(T3=T3)


if __name__ == "__main__":
    audit_A()
    audit_B()
