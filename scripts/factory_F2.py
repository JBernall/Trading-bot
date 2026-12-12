#!/usr/bin/env python
"""Factory F2 'volume and attention'. Design fixed in results/factory_F2_prereg.md (written before any return was computed).
Cache only (data/edgar_pilot). Lockbox (>= 2026-09-01) dropped at load."""
import glob
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA, RES, CACHE = ROOT / "data" / "edgar_pilot", ROOT / "results", ROOT / "data" / "factory_F2"
CACHE.mkdir(parents=True, exist_ok=True)
NY = "America/New_York"
LOCK = "2026-09-01"
SPLIT = "2024-01-01"
RT_BPS, SHORT_NIGHT = 8.0, 3.0
rng = np.random.default_rng(42)


def load():
    pq = CACHE / "panel.pkl"
    df = pd.concat([pd.read_csv(f) for f in glob.glob(str(DATA / "daily" / "b_*.csv.gz"))], ignore_index=True)
    df["d"] = df["t"].str[:10]
    df = df[df["d"] < LOCK].drop_duplicates(["sym", "d"])
    cal = np.array(sorted(df.loc[df.sym == "SPY", "d"].unique()))
    ci = {d: k for k, d in enumerate(cal)}
    df = df[df["d"].isin(ci)]
    syms = np.array(sorted(df["sym"].unique()))
    si = {s: k for k, s in enumerate(syms)}
    n, S = len(syms), len(cal)
    O, C, V = (np.full((n, S), np.nan) for _ in range(3))
    r, c = df["sym"].map(si).to_numpy(), df["d"].map(ci).to_numpy()
    O[r, c], C[r, c], V[r, c] = df["o"].to_numpy(), df["c"].to_numpy(), df["v"].to_numpy()
    return syms, si, cal, O, C, V


def load_filings(si, cal):
    f = pd.read_csv(DATA / "filings_8k.csv.gz", keep_default_na=False)
    f = f[f["sym"].isin(si)].copy()
    ts = pd.to_datetime(f["ts"].astype("int64"), unit="ns", utc=True).dt.tz_convert(NY)
    f["date"] = ts.dt.strftime("%Y-%m-%d")
    f["hm"] = ts.dt.hour * 60 + ts.dt.minute
    f = f[f["date"] < LOCK]
    idx = np.searchsorted(cal, f["date"].to_numpy(), "left")
    istrade = (idx < len(cal)) & (cal[np.clip(idx, 0, len(cal) - 1)] == f["date"].to_numpy())
    after = f["hm"].to_numpy() >= 16 * 60
    J = np.where(istrade & after, idx + 1, idx)
    f["J"] = J
    f["istrade"] = istrade
    f["i"] = f["sym"].map(si).to_numpy()
    f = f[f["J"] < len(cal)]
    f["is202"] = f["items"].str.contains("2.02", regex=False)
    f["only202"] = f["items"].apply(lambda s: set(x for x in s.replace(" ", "").split(",") if x) <= {"2.02", "7.01", "9.01"})
    return f


def roll(A, w, fn, minp):
    r = getattr(pd.DataFrame(A.T).rolling(w, min_periods=minp), fn)()
    return r.shift(1).to_numpy().T


def shift_right(A, k):
    B = np.full_like(A, np.nan)
    B[:, k:] = A[:, :-k]
    return B


def build_trades(O, C, V, sp, F, h=5):
    n, S = O.shape
    with np.errstate(invalid="ignore", divide="ignore"):
        V20 = roll(V, 20, "median", 15)
        DV20 = roll(C * V, 20, "median", 15)
        RV = V / V20
        sC = C[sp]
        prevC = shift_right(C, 1)
        r = (C / prevC - 1) - (sC / np.r_[np.nan, sC[:-1]] - 1)[None, :]
        C20 = shift_right(C, 20)
        R20 = (C / C20 - 1) - (sC / np.r_[[np.nan] * 20, sC[:-20]] - 1)[None, :]
        liq = (DV20 >= 25e6) & (C >= 5) & np.isfinite(RV) & np.isfinite(r)
        liq[sp] = False
    N = np.zeros((n, S), bool)
    N[F["i"].to_numpy(), F["J"].to_numpy()] = True
    news = N.copy()
    news[:, :-1] |= N[:, 1:]  # J in {t, t+1}
    quiet = RV <= 0.6
    q3 = quiet & np.roll(quiet, 1, 1) & np.roll(quiet, 2, 1)
    with np.errstate(invalid="ignore"):
        masks = {
            "H1": (liq & (RV >= 3) & ~news, np.ones((n, S))),
            "H2": (liq & N & (np.abs(r) >= .03) & (RV >= 2), np.sign(r)),
            "H3": (liq & ~news & (np.abs(r) >= .03) & (RV <= 1.0), -np.sign(r)),
            "H4": (liq & (RV >= 2.5) & (np.abs(r) <= .005) & (np.abs(R20) >= .05), -np.sign(R20)),
            "H6": (liq & q3 & (np.abs(R20) >= .05), np.sign(R20)),
        }
    out = {}
    for k, (m, D) in masks.items():
        ii, tt = np.nonzero(m & np.isfinite(D) & (D != 0))
        ok = (tt + h < S)
        ii, tt = ii[ok], tt[ok]
        e, x = tt + 1, tt + h
        out[k] = pd.DataFrame({"i": ii, "e": e, "x": x, "kind": "o", "dir": D[ii, tt], "rank": RV[ii, tt]})
    # H5
    ev = F[F["is202"] & F["only202"] & F["istrade"] & (((F["hm"] >= 240) & (F["hm"] < 570)) | ((F["hm"] >= 960) & (F["hm"] < 1200)))]
    ev = ev.drop_duplicates(["i", "J"])
    rows = []
    for i, J in zip(ev["i"].to_numpy(), ev["J"].to_numpy()):
        if J < 63:
            continue
        v5 = V[i, J - 6:J - 1]
        v60 = V[i, J - 62:J - 2]
        dvw = (C[i, J - 21:J - 1] * V[i, J - 21:J - 1])
        if np.isfinite(v5).sum() < 4 or np.isfinite(v60).sum() < 40 or np.isfinite(dvw).sum() < 15:
            continue
        rv5 = np.nanmean(v5) / np.nanmedian(v60)
        if np.nanmedian(dvw) >= 25e6 and C[i, J - 2] >= 5 and rv5 >= 1.3:
            rows.append((i, J - 1, J, "c", 1.0, rv5))
    out["H5"] = pd.DataFrame(rows, columns=["i", "e", "x", "kind", "dir", "rank"])
    return out


def returns(T, O, C, sp, cal):
    i, e, x = T["i"].to_numpy(), T["e"].to_numpy(), T["x"].to_numpy()
    c = T["kind"].to_numpy() == "c"
    p0 = np.where(c, C[i, e], O[i, e])
    s0 = np.where(c, C[sp, e], O[sp, e])
    g = (C[i, x] / p0 - 1) - (C[sp, x] / s0 - 1)
    gross = T["dir"].to_numpy() * g * 1e4
    nights = x - e
    cost = RT_BPS + np.where(T["dir"].to_numpy() < 0, SHORT_NIGHT * nights, 0.0)
    T = T.copy()
    T["gross"], T["net"] = gross, gross - cost
    T["date"] = cal[e]
    T = T[np.isfinite(T["gross"])]
    return T


def nw_t(s, lags):
    s = np.asarray(s, float)
    m, n = s.mean(), len(s)
    if n < 30:
        return m, np.nan
    d = s - m
    v = d @ d / n
    for L in range(1, min(lags, n - 1) + 1):
        v += 2 * (1 - L / (lags + 1)) * (d[L:] @ d[:-L]) / n
    se = np.sqrt(max(v, 1e-18) / n)
    return m, m / se


def stats(T, h):
    if len(T) == 0:
        return dict(n=0, gross=np.nan, net=np.nan, t=np.nan)
    g = T.groupby("date")[["gross", "net"]].mean().sort_index()
    return dict(n=len(T), gross=T["gross"].mean(), net=T["net"].mean(), t=nw_t(g["net"], h)[1], tg=nw_t(g["gross"], h)[1])


def portfolio(T, O, C, sp, cal, lo, hi, slots=10):
    """Daily MTM net portfolio on entry days in [lo,hi). Returns daily series indexed by calendar idx."""
    S = O.shape[1]
    T = T.sort_values(["e", "rank"], ascending=[True, False])
    busy_until = {}   # sym -> exit idx
    active = []       # exit idxs of active positions
    daily = np.zeros(S)
    act = np.zeros(S, bool)
    for r in T.itertuples():
        if not (lo <= r.e < hi):
            continue
        active = [a for a in active if a >= r.e]
        if len(active) >= slots or busy_until.get(r.i, -1) >= r.e:
            continue
        active.append(r.x)
        busy_until[r.i] = r.x
        d0 = r.e if r.kind == "c" else r.e
        pr = []
        if r.kind == "o":
            pr.append((r.e, C[r.i, r.e] / O[r.i, r.e] - 1 - (C[sp, r.e] / O[sp, r.e] - 1)))
        for d in range(r.e + 1, r.x + 1):
            pr.append((d, C[r.i, d] / C[r.i, d - 1] - 1 - (C[sp, d] / C[sp, d - 1] - 1)))
        if not all(np.isfinite(v) for _, v in pr):
            continue
        for d, v in pr:
            daily[d] += r.dir * v / slots
            act[d] = True
            if r.dir < 0 and d > r.e:
                daily[d] -= SHORT_NIGHT * 1e-4 / slots
        daily[r.e] -= RT_BPS / 2 * 1e-4 / slots
        daily[r.x] -= RT_BPS / 2 * 1e-4 / slots
    return daily, act


def port_stats(daily, act, lo, hi):
    d = daily[lo:hi]
    ec = np.cumprod(1 + d)
    dd = (ec / np.maximum.accumulate(ec) - 1).min()
    yrs = len(d) / 252
    return dict(ann_arith=d.mean() * 252, ann_comp=ec[-1] ** (1 / yrs) - 1, sharpe=d.mean() / d.std() * np.sqrt(252) if d.std() > 0 else np.nan,
                maxdd=dd, worst_day=d.min(), days_active=int(act[lo:hi].sum()), days=len(d))


def placebo(T, O, C, sp, cal, S, draws=50):
    res = []
    n = len(T)
    i, e, x = T["i"].to_numpy(), T["e"].to_numpy(), T["x"].to_numpy()
    dirn = T["dir"].to_numpy()
    c = T["kind"].to_numpy() == "c"
    cost = RT_BPS + np.where(dirn < 0, SHORT_NIGHT * (x - e), 0.0)
    for _ in range(draws):
        k = rng.integers(20, 251, n) * rng.choice([-1, 1], n)
        e2, x2 = e + k, x + k
        ok = (e2 >= 1) & (x2 < S)
        p0 = np.where(c, C[i, np.clip(e2, 0, S - 1)], O[i, np.clip(e2, 0, S - 1)])
        s0 = np.where(c, C[sp, np.clip(e2, 0, S - 1)], O[sp, np.clip(e2, 0, S - 1)])
        g = (C[i, np.clip(x2, 0, S - 1)] / p0 - 1) - (C[sp, np.clip(x2, 0, S - 1)] / s0 - 1)
        net = dirn * g * 1e4 - cost
        net = net[ok & np.isfinite(net)]
        res.append(net.mean())
    return np.mean(res), np.std(res)


NOTES = """

## Notes
- No deviations from the pre-registration. Lockbox (>= 2026-09-01) dropped at load; last panel date 2026-08-31.
- H3: positive trade-weighted discovery net but negative t, because t uses entry-date means (NW) and crash days with many trades (2020) dominate the trade-weighted mean.
- Survivorship: only currently listed tickers. Trade lists: results/factory_F2_trades_H*.csv.gz.
"""


def md(df, floatfmt=".2f", index=False):
    if index:
        df = df.reset_index()
    cols = list(df.columns)
    L = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        L.append("| " + " | ".join(f"{v:{floatfmt}}" if isinstance(v, (float, np.floating)) else str(v) for v in r) + " |")
    return "\n".join(L)


def main():
    syms, si, cal, O, C, V = load()
    sp = si["SPY"]
    S = len(cal)
    print("panel", O.shape, cal[0], cal[-1], flush=True)
    F = load_filings(si, cal)
    trades = build_trades(O, C, V, sp, F)
    split_i = int(np.searchsorted(cal, SPLIT))
    yrs = pd.to_datetime(pd.Series(cal)).dt.year.to_numpy()
    H = {"H1": 5, "H2": 5, "H3": 5, "H4": 5, "H5": 1, "H6": 5}
    rows, yrrows, ports = [], [], []
    out = []
    for k in ["H1", "H2", "H3", "H4", "H5", "H6"]:
        T = returns(trades[k], O, C, sp, cal)
        T.to_csv(RES / f"factory_F2_trades_{k}.csv.gz", index=False)
        D, Cf = T[T["e"] < split_i], T[T["e"] >= split_i]
        sd, sc = stats(D, H[k]), stats(Cf, H[k])
        T["year"] = yrs[T["e"].to_numpy()]
        ys = T[(T["year"] >= 2019) & (T["year"] <= 2025)].groupby("year")["net"].agg(["mean", "count"])
        pos = int((ys["mean"] > 0).sum())
        for y, r in ys.iterrows():
            yrrows.append(dict(h=k, year=y, net_mean=r["mean"], n=r["count"]))
        ok = (sd["t"] > 3.0) and (sc["net"] > 0) and (sc["t"] > 2.0) and pos >= 5
        rows.append(dict(hyp=k, n_disc=sd["n"], gross_disc=sd["gross"], net_disc=sd["net"], t_disc=sd["t"],
                         n_conf=sc["n"], gross_conf=sc["gross"], net_conf=sc["net"], t_conf=sc["t"], years_pos=f"{pos}/7",
                         verdict="PASS" if ok else "FAIL"))
        if ok:
            d, a = portfolio(T, O, C, sp, cal, split_i, S)
            ps = port_stats(d, a, split_i, S)
            pm, pstd = placebo(Cf, O, C, sp, cal, S)
            ps.update(hyp=k, placebo_net_mean=pm, placebo_net_sd=pstd)
            ports.append(ps)
    tab = pd.DataFrame(rows)
    tab.to_csv(RES / "factory_F2_table.csv", index=False)
    pd.DataFrame(yrrows).to_csv(RES / "factory_F2_years.csv", index=False)
    pd.DataFrame(ports).to_csv(RES / "factory_F2_portfolio.csv", index=False)
    w = ["# Factory F2 results (volume and attention)\n", "Design: results/factory_F2_prereg.md. Units bps per trade, SPY-abnormal; t = Newey-West on entry-date means.\n",
         md(tab), "\n", "## Calendar-year net means (bps)\n",
         md(pd.DataFrame(yrrows).pivot(index="h", columns="year", values="net_mean"), ".1f", True), "\n"]
    w.append("## Portfolio (confirmation) for PASS\n" + (md(pd.DataFrame(ports), ".4f") if ports else "No hypothesis passed."))
    (RES / "factory_F2.md").write_text("\n".join(w) + NOTES)
    print(tab.to_string())
    print(pd.DataFrame(ports).to_string() if ports else "no pass")


if __name__ == "__main__":
    main()
