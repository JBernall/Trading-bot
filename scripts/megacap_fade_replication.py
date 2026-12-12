#!/usr/bin/env python
"""Independent replication of a POST-HOC finding of results/collateral_audit.md (one of 204 sub-groups):
  "mega-cap leader (dv20 >= $3B) with pre-open 8-K gaps UP >= 5% abnormal -> its SIC3 peers (top 10 by dollar volume, no own 8-K)
   FADE from the 09:35 bar open to the 15:55 bar close: pooled -56 bps CONT, t -3.0, n 794."

Rule held fixed everywhere: trade AGAINST the leader's gap direction in the peer (short the peer after a leader up-gap, long after a
down-gap), 09:35 bar open -> close of the bar stamped 15:55, SPY-abnormal. Sign: positive = the fade/rebound trade made money.
Costs (bps round trip) = 1.5 x (0.5 x median 09:35 spread + 0.5 x median 15:55 spread) of results/gap_fade_spreads.csv (gap bucket 4-7%,
period DISC/CONF, peer liquidity bucket >100M / 25-100M / 5-25M) + 2 fees + 5 borrow if the trade is short.
Peer filter held fixed: peer dv20 >= $25M, prior close >= 5, no own pre-open 8-K.

Cache only, NO network (never calls stage_minute / fetch). Writes only results/megacap_fade_replication.md and _*.csv.
Run: .venv/bin/python scripts/megacap_fade_replication.py
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collateral_study as cs  # noqa: E402
import collateral_links_study as cls  # noqa: E402

RES = cs.RES
OUT = RES / "megacap_fade_replication"
MEGA = 3e9
L = []
W = L.append


# ------------------------------------------------------------------ stats
def _v1(e_by_row, g):
    """cluster variance contribution: sum over clusters of (sum of residuals)^2, small-sample factor G/(G-1)."""
    codes = pd.factorize(g)[0]
    e = np.bincount(codes, weights=e_by_row)
    G = len(e)
    return (e ** 2).sum() * G / max(G - 1, 1), G


def stats(x, day, lead):
    x = np.asarray(x, float)
    m = np.isfinite(x)
    x, day, lead = x[m], np.asarray(day)[m], np.asarray(lead)[m]
    n = len(x)
    if n < 3:
        return dict(n=n, days=0, leaders=0, mean=np.nan, se_day=np.nan, t_day=np.nan, se_2w=np.nan, t_2w=np.nan, hit=np.nan)
    mu = x.mean()
    r = x - mu
    vd, nd = _v1(r, day)
    vl, nl = _v1(r, lead)
    vi, _ = _v1(r, pd.Series(day).astype(str) + "|" + pd.Series(lead).astype(str))
    sd = np.sqrt(vd) / n
    v2 = vd + vl - vi
    s2 = np.sqrt(max(v2, vd, vl)) / n  # two-way (Cameron-Gelbach-Miller), floored at the larger one-way
    return dict(n=n, days=nd, leaders=nl, mean=mu, se_day=sd, t_day=mu / sd if sd > 0 else np.nan, se_2w=s2,
                t_2w=mu / s2 if s2 > 0 else np.nan, hit=float((x > 0).mean()))


def summarize(name, d, extra=None):
    g, n_ = d["gross"].to_numpy(), d["net"].to_numpy()
    sg, sn = stats(g, d["date"], d["leader"]), stats(n_, d["date"], d["leader"])
    rec = dict(sample=name, n=sg["n"], leader_days=d.loc[np.isfinite(d["gross"]), ["leader", "date"]].drop_duplicates().shape[0],
               days=sg["days"], leaders=sg["leaders"], gross=sg["mean"], t_gross_day=sg["t_day"], t_gross_2w=sg["t_2w"],
               net=sn["mean"], t_net_day=sn["t_day"], t_net_2w=sn["t_2w"], se_net_2w=sn["se_2w"], hit=sg["hit"],
               cost=np.nanmean(d["cost"]))
    if extra:
        rec.update(extra)
    return rec


# ------------------------------------------------------------------ shared pieces
SP = pd.read_csv(RES / "gap_fade_spreads.csv")
SP = SP[SP["gap"] == "4-7%"]
SPD = {(r.period, r.liq): (r.s0935, r.s1555) for r in SP.itertuples()}


def add_trade(d, sgn_col="lsgn"):
    """d needs: lsgn (+1 leader up / -1 down), r35_1555 (abnormal), liq, period. Fade = -lsgn * r."""
    s0 = np.array([SPD[(p, l)][0] for p, l in zip(d["period"], d["liq"])])
    s1 = np.array([SPD[(p, l)][1] for p, l in zip(d["period"], d["liq"])])
    short = d[sgn_col].to_numpy() > 0
    d["cost"] = 1.5 * (0.5 * s0 + 0.5 * s1) + cs.COMM + cs.BORROW * short
    d["gross"] = -d[sgn_col] * d["r35_1555"] * 1e4
    d["net"] = d["gross"] - d["cost"]
    return d


F = cls.load_all_feat()  # superset of collateral feat + links cache (same dedup rule: most bars per (j, sym))
SPYF = F.xs("SPY", level="sym")


def minute_cols(d, symcol):
    idx = pd.MultiIndex.from_arrays([d["j"].to_numpy(), d[symcol].to_numpy()])
    jj = d["j"].to_numpy()
    out = {}
    for c in ("o930", "e35", "x1030", "x1200", "x1555"):
        out[c] = F[c].reindex(idx).to_numpy()
        out["s" + c] = SPYF[c].reindex(jj).to_numpy()
    with np.errstate(all="ignore"):
        ab = lambda a, b: (out[b] / out[a] - 1) - (out["s" + b] / out["s" + a] - 1)  # noqa: E731
        d["r35_1555"] = ab("e35", "x1555")
        d["r35_1030"] = ab("e35", "x1030")
        d["r1030_1200"] = ab("x1030", "x1200")
        d["r1200_1555"] = ab("x1200", "x1555")
        d["r930_935"] = ab("o930", "e35")
    return d


# ------------------------------------------------------------------ original study rows
def original():
    E, A = cs.build_trades()
    ev = A[(A["kind"] == "event") & (~A["own_news"].astype(bool))].copy()
    Ee = E.set_index("eid")
    ev["leader"] = ev["eid"].map(Ee["sym"])
    ev["ldv"] = ev["eid"].map(Ee["dv20"])
    ev["lsgn"] = np.where(ev["G"] > 0, 1.0, -1.0)
    ev["agap"] = ev["G"].abs()
    ev["year"] = ev["date"].dt.year
    ev = minute_cols(ev, "sym")
    ev = add_trade(ev)
    # consistency with the study's own number (s_M1555 is CONT-signed)
    ev["chk"] = -ev["s_M1555"] - ev["gross"]
    return E, ev


def links():
    E, A = cls.build()
    a = A[(A["kind"] == "event") & (~A["own_news"])].copy()
    a["ldv"] = a["eid"].map(E.set_index("eid")["dv20"])
    a = a[(a["dv20_p"] >= cs.PEER_DV)]  # peer liquidity filter held fixed
    a["sym"] = a["linked"]
    a["lsgn"] = np.where(a["G"] > 0, 1.0, -1.0)
    a["liq"] = np.where(a["dv20_p"] >= 100e6, ">100M", "25-100M")
    a["year"] = a["date"].dt.year
    a = minute_cols(a, "sym")
    return add_trade(a)


def main():
    E, ev = original()
    tbl, rows = [], []

    def put(name, d, **kw):
        r = summarize(name, d, kw)
        tbl.append(r)
        return r

    up_mega = (ev["lsgn"] > 0) & (ev["ldv"] >= MEGA)
    orig = ev[(ev["pop"] == "PRIMARY") & (ev["def"] == "sic") & up_mega].copy()
    # ---------------- reproduction
    W("# Mega-cap leader up-gap -> SIC peers fade: independent replication\n")
    W("Generated by `scripts/megacap_fade_replication.py` (cache only, no network). Rule held fixed: trade against the leader's gap in the "
      "peer, 09:35 bar open -> 15:55 bar close, SPY-abnormal; positive = the fade (or, for down-gaps, the rebound) made money. "
      "Costs: 1.5 x median 09:35/15:55 quoted spread (results/gap_fade_spreads.csv, 4-7% bucket, peer liquidity bucket, period) + 2 fees "
      "+ 5 borrow when short. Peers: dv20 >= $25M, price >= 5, no own pre-open 8-K. t_day = SE clustered by event date; "
      "t_2w = two-way clustered by event date and leader.\n")
    W("## 1. Reproduction on the original sample\n")
    o = orig[np.isfinite(orig["s_M1555"])]
    for per in ("DISC", "CONF", None):
        q = o if per is None else o[o["period"] == per]
        n, mu, se = cs.gns.cl_mean(q["s_M1555"].to_numpy(), q["j"].to_numpy())
        W(f"- audit definition (PRIMARY, sic, leader dv20 >= $3B, up, CONT-signed s_M1555) {per or 'POOLED'}: n={n}, mean {mu:+.1f} bps, t {mu / se:+.2f}")
    W(f"- my recomputation from raw minute features vs study column: max |diff| = {np.nanmax(np.abs(o['chk'])):.2e} bps\n")

    # ---------------- (a)-(e)
    put("ORIGINAL: 8-K, SIC peers, ldv>=$3B, up>=5%", orig, group="orig")
    for per in ("DISC", "CONF"):
        put(f"  original {per}", orig[orig["period"] == per], group="orig")
    a_ = ev[(ev["pop"] == "NO8K") & (ev["def"] == "sic") & up_mega]
    put("(a) NO-8K leaders (seeded sample), SIC peers, ldv>=$3B, up>=5%", a_, group="a")
    # (b) links
    lk = links()
    origpairs = set(zip(orig["j"], orig["sym"]))
    b0 = lk[(lk["ldv"] >= MEGA) & (lk["lsgn"] > 0)]
    b_all = b0[b0["G"] >= 0.04]
    b_new = b_all[[(j, s) not in origpairs for j, s in zip(b_all["j"], b_all["sym"])]]
    put("(b) LINKS: ldv>=$3B, up>=4%, any relation (8K+NO8K)", b_all, group="b")
    put("(b) LINKS same, excluding (day,peer) pairs in the original sample", b_new, group="b")
    for pop in ("8K", "NO8K"):
        put(f"    links {pop}, excl. original pairs", b_new[b_new["pop"] == pop], group="b")
    put("    links expected_sign=+1 (sympathy names), excl. original", b_new[b_new["expected_sign"] > 0], group="b")
    put("    links expected_sign=-1 (inverse names), excl. original", b_new[b_new["expected_sign"] < 0], group="b")
    b45 = b0[(b0["G"] >= 0.04) & (b0["G"] < 0.05)]
    put("(b') LINKS gap 4-5% only (not in original), ldv>=$3B, up", b45, group="b")
    # (c) correlation peers
    c_ = ev[(ev["pop"] == "PRIMARY") & (ev["def"] == "corr") & up_mega]
    c_new = c_[[(j, s) not in origpairs for j, s in zip(c_["j"], c_["sym"])]]
    put("(c) CORR peers, same 8-K events", c_, group="c")
    put("(c) CORR peers excluding (day,peer) pairs that are also SIC peers", c_new, group="c")
    # (e) mirror
    dn_mega = (ev["lsgn"] < 0) & (ev["ldv"] >= MEGA)
    e_ = ev[(ev["pop"] == "PRIMARY") & (ev["def"] == "sic") & dn_mega]
    put("(e) MIRROR: 8-K, SIC peers, ldv>=$3B, DOWN<=-5% (long peer)", e_, group="e")
    put("(e) MIRROR in NO-8K sample", ev[(ev["pop"] == "NO8K") & (ev["def"] == "sic") & dn_mega], group="e")
    put("(e) MIRROR links ldv>=$3B down<=-4%", lk[(lk["ldv"] >= MEGA) & (lk["G"] <= -0.04)], group="e")
    T = pd.DataFrame(tbl)
    T.to_csv(str(OUT) + "_samples.csv", index=False)

    # ---------------- (d) dose response
    dd = []
    base = ev[(ev["pop"] == "PRIMARY") & (ev["def"] == "sic") & (ev["lsgn"] > 0)]
    tiers = [("$200M-1B", 2e8, 1e9), ("$1-3B", 1e9, 3e9), (">=$3B", 3e9, 1e15)]
    gaps = [("5-8%", 0.05, 0.08), (">8%", 0.08, 9), ("all >=5%", 0.05, 9)]
    for tn, lo, hi in tiers:
        for gn, glo, ghi in gaps:
            q = base[(base["ldv"] >= lo) & (base["ldv"] < hi) & (base["agap"] >= glo) & (base["agap"] < ghi)]
            dd.append(summarize(f"8K SIC up, ldv {tn}, gap {gn}", q, dict(ldv=tn, gap=gn, src="original")))
    lup = lk[(lk["lsgn"] > 0)]
    for tn, lo, hi in tiers:
        for gn, glo, ghi in [("4-5%", 0.04, 0.05), ("5-8%", 0.05, 0.08), (">8%", 0.08, 9)]:
            q = lup[(lup["ldv"] >= lo) & (lup["ldv"] < hi) & (lup["G"] >= glo) & (lup["G"] < ghi)]
            dd.append(summarize(f"links up, ldv {tn}, gap {gn}", q, dict(ldv=tn, gap=gn, src="links")))
    D = pd.DataFrame(dd)
    D.to_csv(str(OUT) + "_dose.csv", index=False)

    # ---------------- (f) timing
    tm = []
    for nm, q in (("original", orig), ("(a) NO8K", a_), ("(b) links excl. orig", b_new), ("(c) corr excl. sic", c_new)):
        q = q[np.isfinite(q["gross"])]
        rec = dict(sample=nm, n=len(q))
        for c in ("r930_935", "r35_1030", "r1030_1200", "r1200_1555", "r35_1555"):
            v = -q["lsgn"] * q[c] * 1e4
            s = stats(v, q["date"], q["leader"])
            rec[c + "_fade"] = s["mean"]
            rec[c + "_t"] = s["t_day"]
        rec["peer_gap_signed"] = (q["lsgn"] * q["g_p"] * 1e4).mean()
        rec["giveback_share"] = rec["r35_1555_fade"] / rec["peer_gap_signed"]
        tm.append(rec)
    TM = pd.DataFrame(tm)
    TM.to_csv(str(OUT) + "_timing.csv", index=False)

    # ---------------- (g) concentration (original)
    q = orig[np.isfinite(orig["gross"])].copy()
    ev_cnt = q[["leader", "date"]].drop_duplicates().groupby("leader").size().sort_values(ascending=False)
    top3 = list(ev_cnt.index[:3])
    conc = [summarize("original all", q), summarize(f"original excl. top-3 leaders {top3}", q[~q["leader"].isin(top3)])]
    pl3 = list(q.groupby("leader")["gross"].sum().sort_values(ascending=False).index[:3])
    conc.append(summarize(f"original excl. top-3 leaders by P&L {pl3}", q[~q["leader"].isin(pl3)]))
    for y, g in q.groupby("year"):
        conc.append(summarize(f"year {y}", g))
    for nm, qq in (("(a) NO8K", a_), ("(b) links excl. orig", b_new), ("(c) corr excl. sic", c_new)):
        qq = qq[np.isfinite(qq["gross"])]
        c3 = qq[["leader", "date"]].drop_duplicates().groupby("leader").size().sort_values(ascending=False).index[:3]
        conc.append(summarize(f"{nm} excl. its top-3 leaders {list(c3)}", qq[~qq["leader"].isin(c3)]))
    C = pd.DataFrame(conc)
    C.to_csv(str(OUT) + "_concentration.csv", index=False)
    gs = np.sort(q["gross"].to_numpy())[::-1]
    k = max(1, int(round(0.05 * len(gs))))
    top5share = gs[:k].sum() / gs.sum()
    # leader-day contribution
    ld = q.groupby(["leader", "date"])["gross"].sum().sort_values(ascending=False)
    top5ld = ld.iloc[:max(1, int(round(0.05 * len(ld))))].sum() / ld.sum()
    byleader = q.groupby("leader")["gross"].agg(["size", "sum"]).sort_values("sum", ascending=False)

    # ---------------- write report
    def f(x, d=1):
        return "nan" if pd.isna(x) else f"{x:+.{d}f}"

    W("## 2. Samples (a)-(e) (bps per peer-trade)\n")
    W("| sample | n | leader-days | dates | leaders | gross | t_day | t_2w | net | t_net_2w | hit | cost |\n|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in T.itertuples():
        W(f"| {r.sample} | {r.n} | {r.leader_days} | {r.days} | {r.leaders} | {f(r.gross)} | {f(r.t_gross_day, 2)} | {f(r.t_gross_2w, 2)} | "
          f"{f(r.net)} | {f(r.t_net_2w, 2)} | {r.hit:.2f} | {r.cost:.1f} |")
    W("\n## 3. Dose-response (leader up-gaps, gross fade bps, t two-way)\n")
    W("| source | leader dv20 | gap | n | leader-days | gross | t_2w | net |\n|---|---|---|---|---|---|---|---|")
    for r in D.itertuples():
        W(f"| {r.src} | {r.ldv} | {r.gap} | {r.n} | {r.leader_days} | {f(r.gross)} | {f(r.t_gross_2w, 2)} | {f(r.net)} |")
    W("\n## 4. Timing (fade-signed abnormal bps per segment; t clustered by date)\n")
    W("| sample | n | open->09:35 | 09:35->10:30 | 10:30->12:00 | 12:00->15:55 | 09:35->15:55 | peer gap (leader-signed) | give-back share |\n|---|---|---|---|---|---|---|---|---|")
    for r in TM.itertuples():
        W(f"| {r.sample} | {r.n} | {f(r.r930_935_fade)} ({f(r.r930_935_t, 2)}) | {f(r.r35_1030_fade)} ({f(r.r35_1030_t, 2)}) | "
          f"{f(r.r1030_1200_fade)} ({f(r.r1030_1200_t, 2)}) | {f(r.r1200_1555_fade)} ({f(r.r1200_1555_t, 2)}) | {f(r.r35_1555_fade)} | "
          f"{f(r.peer_gap_signed)} | {r.giveback_share:.2f} |")
    W("\n## 5. Concentration (original sample unless stated)\n")
    W(f"- distinct leader-days {q[['leader', 'date']].drop_duplicates().shape[0]}, distinct leaders {q['leader'].nunique()}, distinct dates {q['date'].nunique()}")
    W(f"- leader-days per leader (top 10): {ev_cnt.head(10).to_dict()}")
    W(f"- share of total gross P&L from top 5% of peer-trades: {top5share:.2f}; from top 5% of leader-days: {top5ld:.2f}")
    W(f"- P&L by leader (top 5 / bottom 3, sum of gross bps): {byleader.head(5)['sum'].round(0).to_dict()} / {byleader.tail(3)['sum'].round(0).to_dict()}\n")
    W("| subset | n | leader-days | gross | t_day | t_2w | net |\n|---|---|---|---|---|---|---|")
    for r in C.itertuples():
        W(f"| {r.sample} | {r.n} | {r.leader_days} | {f(r.gross)} | {f(r.t_gross_day, 2)} | {f(r.t_gross_2w, 2)} | {f(r.net)} |")
    W("\n## 6. Verdict: DOES NOT REPLICATE\n")
    W("- Independent samples, rule fixed: (a) NO-8K leaders same sign but t ~1.2; (b) economic-link names of the same mega-cap up-gaps "
      "(4x the n, 400+ leader-days) are flat (gross ~0, t ~0) overall, for 8-K and NO-8K leaders, for sympathy names and in the 4-5% gap band; "
      "(c) correlation peers same sign, t < 2, and they share the original's leader-days (not independent events). No independent sample reaches |t| > 2.")
    W("- Dose-response: the effect exists only in the >= $3B SIC cell; $200M-1B and $1-3B tiers are ~0 or mixed, and the link-based "
      ">= $3B tiers are ~0 at every gap size.")
    W("- Mirror (down-gaps -> rebound) is +20 bps, t < 1: no symmetric overshoot.")
    W("- The original is concentrated: top 5% of peer-trades carry most of the P&L, single years carry it, net of costs t < 2 even in-sample.")
    W("- No forward-test rule is pre-registered.")
    (RES / "megacap_fade_replication.md").write_text("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
