#!/usr/bin/env python
"""Factory F1 "auction-to-auction" (MOO/MOC) study. Cache only, no network.
Usage: factory_F1.py --counts   (population sizes only, NO returns)   |   factory_F1.py  (full analysis)
Design: results/factory_F1_prereg.md (written before any return was computed).
Data: daily OHLCV (o, c, v only; no high/low) of data/edgar_pilot/daily, 8-K times, data/collateral/peers.csv.gz.
LOCKBOX (>= 2026-09-01) is dropped at load time. DISC < 2024-01-01 <= CONF."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edgar_event_study as ees  # noqa: E402
import gap_news_study as gns  # noqa: E402

ROOT = ees.ROOT
RES = ROOT / "results"
CACHE = ROOT / "data" / "factory_F1"
LOCK = np.datetime64("2026-09-01")
SPLIT = np.datetime64("2024-01-01")
SEED = 11
LEG_BPS = 3 + 1  # slippage + fees per auction leg
SHORT_NIGHT_BPS = 3
MIN_DV, MIN_PX = 25e6, 5.0
HYP = {
    "H1": "News-gap leaders: overnight continuation (long up-gap / short down-gap), MOC d0 -> MOO d1",
    "H2": "No-news gappers: overnight reversal (short up-gap / long down-gap), MOC d0 -> MOO d1",
    "H3": "Big intraday movers (|open->close|>=5%): overnight continuation, MOC d0 -> MOO d1",
    "H4": "Volume-spike up days (vol>=4x, close-close>=+3%): long overnight, MOC d0 -> MOO d1",
    "H5": "Correlation peers of news-gap leaders: overnight in leader's gap direction, MOC d0 -> MOO d1",
    "H6": "Big volume-backed intraday movers (|o->c|>=5%, vol>=3x): reverse on d1 intraday, MOO d1 -> MOC d1",
}


def load():
    cal = ees.Cal()
    keep = np.array([np.datetime64(d) < LOCK for d in cal.sdates])
    S = int(keep.sum())  # sessions are chronological, so keep is a prefix
    syms, si, O, C, V = gns.load_panel(cal)
    O, C, V = O[:, :S], C[:, :S], V[:, :S]
    dates = np.array([np.datetime64(d) for d in cal.sdates[:S]])
    return cal, syms, si, O, C, V, dates, S


def build(cal, syms, si, O, C, V, dates, S):
    n = len(syms)
    sp = si["SPY"]
    sO, sC = O[sp], C[sp]
    nxt = lambda A, k: np.concatenate([A[:, k:], np.full((A.shape[0], k), np.nan)], 1)
    prv = lambda A, k=1: np.concatenate([np.full((A.shape[0], k), np.nan), A[:, :-k]], 1)
    dv = C * V
    dv20 = pd.DataFrame(dv.T).rolling(20, min_periods=15).median().shift(1).to_numpy().T
    v20 = pd.DataFrame(V.T).rolling(20, min_periods=15).median().shift(1).to_numpy().T
    prevC = prv(C)
    with np.errstate(invalid="ignore", divide="ignore"):
        spg = sO / np.r_[np.nan, sC[:-1]] - 1
        spi = sC / sO - 1
        spt = sC / np.r_[np.nan, sC[:-1]] - 1
        G = (O / prevC - 1) - spg[None]
        I = (C / O - 1) - spi[None]
        T = (C / prevC - 1) - spt[None]
        VR = V / v20
        # windows (abnormal): overnight d0 close -> d1 open ; d1 open -> d1 close
        on = (nxt(O, 1) / C - 1) - (np.r_[sO[1:], np.nan] / sC - 1)[None]
        id1 = (nxt(C, 1) / nxt(O, 1) - 1) - (np.r_[sC[1:], np.nan] / np.r_[sO[1:], np.nan] - 1)[None]
    base = (dv20 >= MIN_DV) & (C >= MIN_PX) & (prevC >= MIN_PX) & np.isfinite(G) & np.isfinite(I) & np.isfinite(T)
    base[sp] = False
    # 8-K: pre-open news day, and past-only "near" (information day in [j-3, j])
    F = gns.load_filings(cal, si)
    F = F[(F["jinfo"] < S)]
    Fn = F[(F["jnews"] >= 0) & (F["jnews"] < S)]
    news = np.zeros((n, S), bool)
    news[Fn["i"].to_numpy(), Fn["jnews"].to_numpy()] = True
    near = np.zeros((n, S), bool)
    for d in range(0, 4):
        jj = F["jinfo"].to_numpy() + d
        ok = (jj >= 0) & (jj < S)
        near[F["i"].to_numpy()[ok], jj[ok]] = True
    years = np.array([int(str(d)[:4]) for d in dates])
    return dict(sp=sp, dv20=dv20, G=G, I=I, T=T, VR=VR, on=on, id1=id1, base=base, news=news, near=near, years=years,
                dates=dates, C=C)


def events(P, si, S):
    b, G, I, T, VR, news, near = P["base"], P["G"], P["I"], P["T"], P["VR"], P["news"], P["near"]
    out = {}
    ok_n = np.isfinite(P["on"])
    ok_i = np.isfinite(P["id1"])
    sel = {
        "H1": (b & news & (np.abs(G) >= 0.03) & ok_n, np.sign(G), "on"),
        "H2": (b & ~near & (np.abs(G) >= 0.03) & ok_n, -np.sign(G), "on"),
        "H3": (b & (np.abs(I) >= 0.05) & ok_n, np.sign(I), "on"),
        "H4": (b & (VR >= 4) & (T >= 0.03) & ok_n, np.ones_like(T), "on"),
        "H6": (b & (np.abs(I) >= 0.05) & (VR >= 3) & ok_i, -np.sign(I), "id1"),
    }
    for h, (m, d, w) in sel.items():
        i, j = np.nonzero(m)
        out[h] = pd.DataFrame(dict(i=i, j=j, dir=d[i, j], ret=P[w][i, j]))
    # H5: collateral correlation peers of PRIMARY leader events (cache); own news excluded
    p = pd.read_csv(ROOT / "data" / "collateral" / "peers.csv.gz")
    p = p[(p["def"] == "corr") & (p["pop"] == "PRIMARY") & (~p["own_news"])].copy()
    p["dir"] = np.where(p["G"] > 0, 1.0, -1.0)
    dmap = {str(d): k for k, d in enumerate(P["dates"])}
    p["j"] = p["date"].map(dmap)
    p["i"] = p["sym"].map(si)
    p = p.dropna(subset=["i", "j"]).drop_duplicates(["i", "j"])
    p["i"], p["j"] = p["i"].astype(int), p["j"].astype(int)
    keep = b[p["i"], p["j"]] & ok_n[p["i"], p["j"]]
    p = p[np.asarray(keep)]
    out["H5"] = pd.DataFrame(dict(i=p["i"].to_numpy(), j=p["j"].to_numpy(), dir=p["dir"].to_numpy(),
                                  ret=P["on"][p["i"], p["j"]]))
    for h in list(out):
        out[h] = out[h][P["dates"][out[h]["j"].to_numpy()] >= np.datetime64("2019-01-01")].copy()
    for h, e in out.items():
        e["date"] = P["dates"][e["j"].to_numpy()]
        e["year"] = P["years"][e["j"].to_numpy()]
        e["period"] = np.where(e["date"] < SPLIT, "DISC", "CONF")
    return out


def cost(e):
    """bps round trip: 2 legs + 3 bps per session held for shorts (>=1)."""
    return 2 * LEG_BPS + np.where(e["dir"] < 0, SHORT_NIGHT_BPS, 0.0)


def add_pnl(e):
    e = e.copy()
    e["gross"] = e["dir"] * e["ret"] * 1e4
    e["net"] = e["gross"] - cost(e)
    return e


def cl(x, g):
    x = np.asarray(x, float)
    n = len(x)
    if n < 3:
        return n, np.nan, np.nan, np.nan
    mu = x.mean()
    s = np.bincount(pd.factorize(g)[0], weights=x - mu)
    se = np.sqrt((s ** 2).sum()) / n
    return n, mu, se, (mu / se if se > 0 else np.nan)


def evaluate(E):
    rows = []
    for h, e in E.items():
        r = dict(h=h)
        for per in ("DISC", "CONF"):
            q = e[e["period"] == per]
            n, g, _, tg = cl(q["gross"], q["date"])
            _, nm, _, tn = cl(q["net"], q["date"])
            r.update({f"n_{per}": n, f"gross_{per}": g, f"net_{per}": nm, f"t_{per}": tn, f"tg_{per}": tg})
        ys = []
        for y in range(2019, 2026):
            q = e[e["year"] == y]
            ys.append(len(q) >= 30 and q["net"].mean() > 0)
        r["yrs_pos"] = int(sum(ys))
        r["PASS"] = bool(r["t_DISC"] > 3.0 and r["net_CONF"] > 0 and r["t_CONF"] > 2.0 and r["yrs_pos"] >= 5)
        rows.append(r)
    return pd.DataFrame(rows)


def sim(e, maxpos=10, seed=SEED):
    rng = np.random.default_rng(seed)
    q = e[e["period"] == "CONF"].copy()
    q["u"] = rng.random(len(q))
    q = q.sort_values(["date", "u"]).groupby("date").head(maxpos)
    day = q.groupby("date")["net"].sum() / maxpos / 1e4
    alld = np.unique(q["date"])
    return day, len(alld)


def stats_sim(day, ndays_total):
    r = np.r_[day.to_numpy(), np.zeros(max(0, ndays_total - len(day)))]
    ar = r.mean() * 252
    comp = np.prod(1 + r) ** (252 / len(r)) - 1
    sh = r.mean() / r.std() * np.sqrt(252) if r.std() > 0 else np.nan
    eq = np.cumprod(1 + r)
    dd = (eq / np.maximum.accumulate(eq) - 1).min()
    return dict(arith=ar, comp=comp, sharpe=sh, maxdd=dd, worst=r.min(), active=len(day), total=len(r))


def placebo(P, e, seed=SEED):
    """same rule on randomly shifted event dates: each event moved to a random other base-eligible day of the same
    symbol in the same year; direction kept."""
    rng = np.random.default_rng(seed)
    w = "id1" if e is not None and getattr(e, "attrs", {}).get("win") == "id1" else "on"
    base, R, yrs = P["base"], P[w], P["years"]
    out = []
    for i, g in e.groupby("i"):
        okd = np.nonzero(base[i] & np.isfinite(R[i]))[0]
        for y, gg in g.groupby("year"):
            cand = okd[yrs[okd] == y]
            cand = cand[~np.isin(cand, gg["j"].to_numpy())]
            if len(cand) == 0:
                continue
            jj = rng.choice(cand, len(gg))
            q = gg.copy()
            q["j"] = jj
            q["ret"] = R[i, jj]
            q["date"] = P["dates"][jj]
            q["period"] = np.where(q["date"] < SPLIT, "DISC", "CONF")
            out.append(q)
    return add_pnl(pd.concat(out))


def f(x, d=1):
    return "nan" if x is None or not np.isfinite(x) else f"{x:.{d}f}"


def main():
    counts = "--counts" in sys.argv
    cal, syms, si, O, C, V, dates, S = load()
    P = build(cal, syms, si, O, C, V, dates, S)
    E = events(P, si, S)
    if counts:
        for h, e in E.items():
            print(h, len(e), e.groupby("period").size().to_dict(), e.groupby("year").size().to_dict())
        return
    E = {h: add_pnl(e) for h, e in E.items()}
    T = evaluate(E)
    CACHE.mkdir(parents=True, exist_ok=True)
    T.to_csv(RES / "factory_F1_table.csv", index=False)
    pd.concat([e.assign(h=h) for h, e in E.items()]).drop(columns=["i"]).to_csv(CACHE / "events.csv.gz", index=False)
    yr = pd.concat([e.assign(h=h) for h, e in E.items()]).groupby(["h", "year"])[["gross", "net"]].agg(["mean", "size"])
    yr.to_csv(RES / "factory_F1_years.csv")
    L = ["# Factory F1: auction-to-auction (MOO/MOC) study", "",
         "Script `scripts/factory_F1.py` (cache only). Pre-registration: `results/factory_F1_prereg.md`. bps per trade, "
         "SPY-abnormal, net = gross - 8 bps (2 legs x 4) - 3 bps for shorts; t clustered by entry date. LOCKBOX untouched.", "",
         "## Results (all hypotheses)", "",
         "| H | n disc | gross disc | net disc | t disc | n conf | gross conf | net conf | t conf | yrs net>0 (of 7) | verdict |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for _, r in T.iterrows():
        L.append(f"| {r.h} | {r.n_DISC} | {f(r.gross_DISC)} | {f(r.net_DISC)} | {f(r.t_DISC,2)} | {r.n_CONF} | "
                 f"{f(r.gross_CONF)} | {f(r.net_CONF)} | {f(r.t_CONF,2)} | {r.yrs_pos} | {'PASS' if r.PASS else 'FAIL'} |")
    L += ["", "Gross t-stats: " + ", ".join(f"{r.h} disc {f(r.tg_DISC,2)} / conf {f(r.tg_CONF,2)}" for _, r in T.iterrows()), "",
          "Hypotheses:", ""] + [f"- {h}: {t}" for h, t in HYP.items()]
    for _, r in T[T.PASS].iterrows():
        h = r.h
        e = E[h]
        e.attrs["win"] = "id1" if h == "H6" else "on"
        day, _ = sim(e)
        ndays = int(((P["dates"] >= SPLIT) & P["base"].any(0)).sum())
        s = stats_sim(day, ndays)
        pl = placebo(P, e)
        pls = pl[pl["period"] == "CONF"]
        L += ["", f"## Portfolio {h} (CONF, max 10/day, 1/10 capital each, net)", "", str(s), "",
              f"Placebo (shifted dates) CONF: n {len(pls)}, gross {f(pls['gross'].mean())}, net {f(pls['net'].mean())}"]
    if not T.PASS.any():
        L += ["", "No hypothesis passed; no portfolio simulation or placebo is run."]
    L += ["", "## Deviations", "", "None. (The 2019-01-01 start filter was in the pre-registration but coded after the count run; no returns had been computed.)",
          "", "## Caveats", "",
          "- Survivorship: only currently listed tickers, so delisted losers are absent (biases long overnight/continuation results up, shorts down).",
          "- Daily o/c are Alpaca SIP consolidated daily bars; the audit in gap_news.md found the daily open equals the 09:30 minute open in 92% of cases, so I believe they are close to the primary-exchange opening/closing prints but may be the first/last eligible consolidated trade. If so, a real MOO/MOC fill is the auction print only if the account routes to the primary auction; the 4 bps/leg assumption may be optimistic for $25-100M names on spike days (H4, H6).",
          "- Daily bars have no high/low, so the planned close-near-high/low signal was replaced by open->close direction (H3).",
          "- 8-K news flag misses wire/analyst news; a short side needs locates; MOC/MOO cutoffs (15:50 / 09:28) mean the d0 signal must be computed before 15:50, not at the 16:00 close (H3, H4, H6 use the full-day I, T, VR: small look-ahead of the last 10 minutes).",
          "- Peers file begins 2019-10 (H5 has no 2019 sample before October)."]
    (RES / "factory_F1.md").write_text("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
