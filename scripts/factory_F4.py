#!/usr/bin/env python
"""F4 regime-conditional liquidity provision. Spec: results/factory_F4_prereg.md (written before any return statistic).
Run: .venv/bin/python scripts/factory_F4.py   (cache only, no network). Lockbox (>= 2026-09-01) dropped at load."""
import sys
from pathlib import Path
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edgar_event_study as ees  # noqa: E402

ROOT, DATA, RES, NY = ees.ROOT, ees.DATA, ees.RES, ees.NY
CACHE = ROOT / "data" / "factory_F4"
CACHE.mkdir(parents=True, exist_ok=True)
LOCK = pd.Timestamp("2026-09-01").date()
D0, SPLITD, C1 = pd.Timestamp("2019-01-01").date(), pd.Timestamp("2024-01-01").date(), pd.Timestamp("2026-08-31").date()
LEG, STRESS_MULT, NIGHT_SHORT = 4.0, 2.0, 3.0  # bps


def load():
    cp = CACHE / "panel.npz"
    cal = ees.Cal()
    keep = np.array([d < LOCK for d in cal.sdates])
    if cp.exists():
        z = np.load(cp, allow_pickle=True)
        return cal, z["syms"], z["O"], z["C"], z["V"]
    files = sorted((DATA / "daily").glob("b_*.csv.gz"))
    df = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
    df["d"] = pd.to_datetime(df["t"], utc=True).dt.tz_convert(NY).dt.date
    df = df[df["d"] < LOCK]
    df["j"] = df["d"].map(cal.dmap)
    df = df.dropna(subset=["j"]).drop_duplicates(["sym", "j"])
    syms = np.array(sorted(df["sym"].unique()))
    si = {s: k for k, s in enumerate(syms)}
    n, S = len(syms), cal.S
    O, C, V = (np.full((n, S), np.nan, np.float32) for _ in range(3))
    r, c = df["sym"].map(si).to_numpy(), df["j"].astype(int).to_numpy()
    O[r, c], C[r, c], V[r, c] = df["o"].to_numpy(), df["c"].to_numpy(), df["v"].to_numpy()
    np.savez_compressed(cp, syms=syms, O=O, C=C, V=V)
    return cal, syms, O, C, V


def news_flags(cal, syms):
    si = {s: k for k, s in enumerate(syms)}
    n, S = len(syms), cal.S
    f = pd.read_csv(DATA / "filings_8k.csv.gz", keep_default_na=False)
    f = f[f["sym"].isin(si)]
    t = f["ts"].to_numpy(np.int64)
    jr = np.searchsorted(cal.so, t, "right") - 1
    reg = (jr >= 0) & (t < cal.sc[np.clip(jr, 0, S - 1)])
    jn = np.searchsorted(cal.so, t, "right")
    ji = np.where(reg, jr, jn)
    i = f["sym"].map(si).to_numpy()
    ok = (ji >= 0) & (ji < S)
    i, ji, reg = i[ok], ji[ok], reg[ok]
    past = np.zeros((n, S), bool)  # info session in [j-3, j]
    for d in range(4):
        jj = ji + d
        m = jj < S
        past[i[m], jj[m]] = True
    pre = np.zeros((n, S), bool)  # accepted after close j / pre-open j+1 (known before a next-open entry)
    m = (~reg) & (ji >= 1)
    pre[i[m], ji[m] - 1] = True
    today = np.zeros((n, S), bool)  # info session == j
    today[i, ji] = True
    return past, pre, today


def regime(cal, syms, C):
    sp = int(np.where(syms == "SPY")[0][0])
    sC = pd.Series(C[sp].astype(float))
    r1 = sC.pct_change()
    rv = r1.rolling(10).std() * np.sqrt(252)
    dd = 1 - sC / sC.rolling(20).max()
    dates = pd.Series(cal.sdates)
    disc = ((dates >= D0) & (dates < SPLITD)).to_numpy()
    th = dict(drop=r1[disc].quantile(.10), up=r1[disc].quantile(.90), vol=rv[disc].quantile(2 / 3), dd=dd[disc].quantile(.80))
    flags = dict(DROP=(r1 <= th["drop"]).to_numpy(), UP=(r1 >= th["up"]).to_numpy(),
                 VOL=(rv >= th["vol"]).to_numpy(), DD=(dd >= th["dd"]).to_numpy())
    return sp, th, flags


HYP = {  # name: (regime, arm, side, entry, k, kind)
    "H1": ("DROP", "nonews_open", "bot", "open", 3, "long"),
    "H2": ("DROP", "nonews_close", "bot", "close", 3, "long"),
    "H3": ("VOL", "nonews_open", "bot", "open", 1, "long"),
    "H4": ("DD", "nonews_open", "bot", "open", 5, "long"),
    "H5": ("DROP", "nonews_open", "bot", "open", 3, "ls"),
    "H6": ("UP", "nonews_open", "top", "open", 3, "short"),
}


class Ctx:
    def __init__(self):
        self.cal, self.syms, self.O, self.C, self.V = load()
        self.n, self.S = self.O.shape
        self.past, self.pre, self.today = news_flags(self.cal, self.syms)
        self.sp, self.th, self.flags = regime(self.cal, self.syms, self.C)
        C = self.C.astype(float)
        self.dv20 = pd.DataFrame((C * self.V.astype(float)).T).rolling(20, min_periods=15).median().shift(1).to_numpy().T
        self.dates = np.array(self.cal.sdates)
        self.sO, self.sC = self.O[self.sp].astype(float), C[self.sp]


def picks(X, j, arm, side):
    """indices of selected names on signal day j, most extreme first, plus A for them."""
    C = X.C
    with np.errstate(invalid="ignore", divide="ignore"):
        if j < 1:
            return np.array([], int), np.array([])
        A = C[:, j].astype(float) / C[:, j - 1] - 1 - (X.sC[j] / X.sC[j - 1] - 1)
        el = (X.dv20[:, j] >= 25e6) & (C[:, j] >= 5) & np.isfinite(A)
    el[X.sp] = False
    if arm == "nonews_open":
        el &= ~X.past[:, j] & ~X.pre[:, j]
    elif arm == "nonews_close":
        el &= ~X.past[:, j]
    elif arm == "news":
        el &= (X.today[:, j] | X.pre[:, j])
    idx = np.where(el)[0]
    if len(idx) < (20 if arm != "news" else 2):
        return np.array([], int), np.array([])
    a = A[idx]
    k = max(1, int(np.floor(0.10 * len(idx))))
    o = np.argsort(a if side == "bot" else -a)[:k]
    return idx[o], a[o]


def legret(X, ii, j, entry, k):
    """raw and SPY return for names ii, entry open j+1 or close j, exit close j+k. NaN where prices missing."""
    if entry == "open":
        p0, s0 = X.O[ii, j + 1].astype(float), X.sO[j + 1]
    else:
        p0, s0 = X.C[ii, j].astype(float), X.sC[j]
    if j + k >= X.S:
        return np.full(len(ii), np.nan), np.nan
    p1, s1 = X.C[ii, j + k].astype(float), X.sC[j + k]
    with np.errstate(invalid="ignore", divide="ignore"):
        return p1 / p0 - 1, s1 / s0 - 1


def day_trade(X, j, h, stress=True):
    reg, arm, side, entry, k, kind = HYP[h]
    ii, a = picks(X, j, arm, side)
    if len(ii) == 0:
        return None
    r, s = legret(X, ii, j, entry, k)
    m = np.isfinite(r)
    if not m.any() or not np.isfinite(s):
        return None
    leg = LEG * (STRESS_MULT if stress else 1.0)
    nights = k - 1 if entry == "open" else k
    sh = (NIGHT_SHORT * nights)
    ra, rr = r[m], r[m] - s
    if kind == "long":
        gross, raw, cost = ra.mean() - s, ra.mean(), 2 * leg
        gabn, graw = (rr.mean(), ra.mean())
    elif kind == "short":
        gabn, graw, cost = -rr.mean(), -ra.mean(), 2 * leg + sh
    else:
        jj, aa = picks(X, j, "news", "bot")
        if len(jj) == 0:
            return None
        r2, s2 = legret(X, jj, j, entry, k)
        m2 = np.isfinite(r2)
        if not m2.any():
            return None
        gabn = 0.5 * (rr.mean() - (r2[m2] - s2).mean())
        graw = 0.5 * (ra.mean() - r2[m2].mean())
        cost = 0.5 * (2 * leg) + 0.5 * (2 * leg + sh)
    return dict(j=j, date=X.dates[j], n=int(m.sum()), gabn=gabn * 1e4, graw=graw * 1e4, cost=cost,
                nabn=gabn * 1e4 - cost, nraw=graw * 1e4 - cost)


def run_hyp(X, h, days=None, stress=True):
    reg = HYP[h][0]
    fl = X.flags[reg]
    rows = []
    days = np.where(fl)[0] if days is None else days
    for j in days:
        d = X.dates[j]
        if d < D0 or d > C1:
            continue
        t = day_trade(X, int(j), h, stress)
        if t:
            rows.append(t)
    df = pd.DataFrame(rows)
    if len(df):
        df["period"] = np.where(df["date"] < SPLITD, "DISC", "CONF")
        df["year"] = [d.year for d in df["date"]]
        df["wk"] = [pd.Timestamp(d).strftime("%G-%V") for d in df["date"]]
    return df


def tstat(x, g=None):
    x = np.asarray(x, float)
    n = len(x)
    if n < 3:
        return np.nan
    if g is None:
        return x.mean() / (x.std(ddof=1) / np.sqrt(n))
    e = pd.Series(x - x.mean()).groupby(np.asarray(g)).sum().to_numpy()
    G = len(e)
    se = np.sqrt((e ** 2).sum() * G / (G - 1)) / n if G > 1 else np.nan
    return x.mean() / se


def cell(df, col="nabn"):
    if len(df) == 0:
        return dict(nd=0, mean=np.nan, t=np.nan, t_wk=np.nan)
    return dict(nd=len(df), mean=df[col].mean(), t=tstat(df[col]), t_wk=tstat(df[col], df["wk"]))


def verdict(df):
    d, c = df[df.period == "DISC"], df[df.period == "CONF"]
    cd, cc = cell(d), cell(c)
    yrs = {y: (g["nabn"].mean() if len(g) else np.nan) for y in range(2019, 2026) for g in [df[df.year == y]]}
    ev = {y: v for y, v in yrs.items() if np.isfinite(v)}
    pos = sum(v > 0 for v in ev.values())
    ok = (cd["t"] > 3 and cc["mean"] > 0 and cc["t"] > 2 and cd["nd"] >= 30 and cc["nd"] >= 30 and len(ev) >= 5 and pos >= 5)
    return ok, cd, cc, yrs, pos, len(ev)


# ------------------------------------------------------------------ portfolio simulation
def simulate(X, h, days, stress, maxpos=10, seed=1):
    reg, arm, side, entry, k, kind = HYP[h]
    S = X.S
    leg = LEG * (STRESS_MULT if stress else 1.0)
    pnl_raw, pnl_abn = np.zeros(S), np.zeros(S)
    active = np.zeros(S, bool)
    # slots: list of exit indices per leg
    slots = {"L": [], "S": []}
    cap = {"L": maxpos if kind != "ls" else maxpos // 2, "S": maxpos // 2}
    for j in sorted(days):
        if X.dates[j] < SPLITD or X.dates[j] > C1:
            continue
        legs = []
        if kind == "long":
            legs = [("L", +1, picks(X, j, arm, side))]
        elif kind == "short":
            legs = [("S", -1, picks(X, j, arm, side))]
        else:
            legs = [("L", +1, picks(X, j, arm, side)), ("S", -1, picks(X, j, "news", "bot"))]
        for name, sg, (ii, a) in legs:
            e0 = j + 1 if entry == "open" else j  # first index where position earns return
            slots[name] = [x for x in slots[name] if x >= e0 + 0 and x > j + (0 if entry == "open" else -1) and x >= (j + 1 if entry == "open" else j)]
            free = cap[name] - len(slots[name])
            for q in ii[:max(free, 0)]:
                if j + k >= S:
                    continue
                path = [X.O[q, j + 1] if entry == "open" else X.C[q, j]]
                idxs = list(range(j + 1, j + k + 1)) if entry == "open" else list(range(j + 1, j + k + 1))
                prev = float(path[0]); sprev = X.sO[j + 1] if entry == "open" else X.sC[j]
                pr, sr = [], []
                valid = True
                first = j + 1
                for t in idxs:
                    c_, sc_ = float(X.C[q, t]), X.sC[t]
                    if not np.isfinite(c_) or not np.isfinite(prev):
                        valid = False
                        break
                    pr.append(c_ / prev - 1); sr.append(sc_ / sprev - 1)
                    prev, sprev = c_, sc_
                if not valid:
                    continue
                w = 1.0 / maxpos
                for t, a_, b_ in zip(idxs, pr, sr):
                    pnl_raw[t] += sg * w * a_
                    pnl_abn[t] += sg * w * (a_ - b_)
                    active[t] = True
                ent = idxs[0]
                c_in, c_out = leg * 1e-4, leg * 1e-4
                if entry == "close":
                    pnl_raw[j] -= w * c_in; pnl_abn[j] -= w * c_in; active[j] = True
                else:
                    pnl_raw[ent] -= w * c_in; pnl_abn[ent] -= w * c_in
                pnl_raw[idxs[-1]] -= w * c_out; pnl_abn[idxs[-1]] -= w * c_out
                if sg < 0:
                    nn = (k - 1 if entry == "open" else k) * NIGHT_SHORT * 1e-4 * w
                    pnl_raw[idxs[-1]] -= nn; pnl_abn[idxs[-1]] -= nn
                slots[name].append(j + k)
    sel = np.array([(SPLITD <= d <= C1) for d in X.dates])
    out = {}
    for lab, p in (("raw", pnl_raw), ("abn", pnl_abn)):
        x = p[sel]
        eq = np.cumprod(1 + x)
        dd = (eq / np.maximum.accumulate(eq) - 1).min()
        top5 = np.sort(x)[-5:].sum() / x.sum() if x.sum() > 0 else np.nan
        out[lab] = dict(arith=x.mean() * 252, comp=eq[-1] ** (252 / len(x)) - 1, sharpe=x.mean() / x.std() * np.sqrt(252),
                        maxdd=dd, worst=x.min(), active=int(active[sel].sum()), sessions=int(len(x)), top5_share=top5)
    return out


def main():
    X = Ctx()
    th = X.th
    lines = []
    W = lines.append
    W("# F4 regime-conditional liquidity provision: results\n")
    W("Script `scripts/factory_F4.py`; spec `results/factory_F4_prereg.md` (written before any return was computed). Cache only, lockbox (>= 2026-09-01) dropped at load. All numbers bps per trade-day unless noted; net = after costs (4 bps/leg, doubled on stress days, +3 bps/night on shorts).\n")
    W(f"Regime thresholds (DISCOVERY only): DROP r1 <= {th['drop']:.4f}; UP r1 >= {th['up']:.4f}; VOL rv10 >= {th['vol']:.4f}; DD dd20 >= {th['dd']:.4f}.\n")
    tab, yrrows, portrows, plrows = [], [], [], []
    allr = {}
    for h, (reg, arm, side, entry, k, kind) in HYP.items():
        df = run_hyp(X, h)
        allr[h] = df
        df.to_csv(RES / f"factory_F4_{h}_days.csv", index=False)
        ok, cd, cc, yrs, pos, nev = verdict(df)
        # beta share, ex-2020, placebo (non-stress days, normal costs)
        d_ = df[df.period == "DISC"]
        ex20 = d_[d_.year != 2020]
        nonst = np.where(~X.flags[reg])[0]
        rng = np.random.default_rng(1)
        pl = {}
        for per, lo, hi in (("DISC", D0, SPLITD), ("CONF", SPLITD, C1)):
            cand = [j for j in nonst if lo <= X.dates[j] <= hi and (per == "CONF" or X.dates[j] < SPLITD)]
            cand = [j for j in cand if (X.dates[j] >= SPLITD) == (per == "CONF")]
            nrg = len(df[df.period == per])
            sel = rng.choice(cand, size=min(nrg, len(cand)), replace=False) if nrg else []
            pdf = run_hyp(X, h, days=np.array(sel, int), stress=False) if len(sel) else pd.DataFrame()
            pl[per] = (len(pdf), pdf["nabn"].mean() if len(pdf) else np.nan, tstat(pdf["nabn"]) if len(pdf) else np.nan)
        plrows.append(dict(h=h, **{f"{p}_{x}": v for p in pl for x, v in zip(("nd", "mean", "t"), pl[p])}))
        tab.append(dict(h=h, regime=reg, kind=kind, entry=entry, k=k,
                        disc_nd=cd["nd"], disc_gross=d_["gabn"].mean(), disc_net=cd["mean"], disc_t=cd["t"], disc_tw=cd["t_wk"],
                        disc_raw_net=d_["nraw"].mean(), disc_ex2020_net=ex20["nabn"].mean(), disc_ex2020_t=tstat(ex20["nabn"]),
                        conf_nd=cc["nd"], conf_gross=df[df.period == "CONF"]["gabn"].mean(), conf_net=cc["mean"], conf_t=cc["t"], conf_tw=cc["t_wk"],
                        conf_raw_net=df[df.period == "CONF"]["nraw"].mean(), yrs_pos=pos, yrs_eval=nev, PASS=ok))
        for y, v in yrs.items():
            yrrows.append(dict(h=h, year=y, nd=int((df.year == y).sum()), net_abn=v))
    T = pd.DataFrame(tab)
    T.to_csv(RES / "factory_F4_summary.csv", index=False)
    pd.DataFrame(yrrows).to_csv(RES / "factory_F4_years.csv", index=False)
    PL = pd.DataFrame(plrows)
    PL.to_csv(RES / "factory_F4_placebo.csv", index=False)
    f = lambda v: "" if v is None or (isinstance(v, float) and not np.isfinite(v)) else (f"{v:.1f}" if isinstance(v, (float, np.floating)) else str(v))
    W("## Results table (net abnormal = primary; per entry date, equal-weight within day)\n")
    W("| H | regime | dir | entry/exit | DISC dates | DISC gross | DISC net | t | t (wk) | DISC raw net | DISC net ex-2020 (t) | CONF dates | CONF gross | CONF net | t | t (wk) | CONF raw net | yrs >0 / evaluable | PASS |")
    W("|" + "---|" * 19)
    for r in tab:
        W(f"| {r['h']} | {r['regime']} | {r['kind']} | {r['entry']}->c+{r['k']} | {r['disc_nd']} | {f(r['disc_gross'])} | {f(r['disc_net'])} | {f(r['disc_t'])} | {f(r['disc_tw'])} | {f(r['disc_raw_net'])} | {f(r['disc_ex2020_net'])} ({f(r['disc_ex2020_t'])}) | {r['conf_nd']} | {f(r['conf_gross'])} | {f(r['conf_net'])} | {f(r['conf_t'])} | {f(r['conf_tw'])} | {f(r['conf_raw_net'])} | {r['yrs_pos']}/{r['yrs_eval']} | {'PASS' if r['PASS'] else 'fail'} |")
    W("\nBeta share of a long-only raw result = raw net minus abnormal net (SPY move over the holding window, costless hedge).\n")
    W("## Per-year net abnormal (bps, distinct entry dates in brackets)\n")
    Y = pd.DataFrame(yrrows)
    W("| H | " + " | ".join(str(y) for y in range(2019, 2026)) + " | 2026 (conf, info) |")
    W("|" + "---|" * 9)
    for h in HYP:
        sub = Y[Y.h == h]
        cells = [f"{f(r.net_abn)} ({r.nd})" if r.nd else "-" for r in sub.itertuples()]
        d26 = allr[h][allr[h].year == 2026]
        cells.append(f"{f(d26['nabn'].mean())} ({len(d26)})" if len(d26) else "-")
        W(f"| {h} | " + " | ".join(cells) + " |")
    W("\n## Placebo: same selection on non-stress days (same number of dates, normal costs), net abnormal\n")
    W("| H | DISC dates | DISC net | t | CONF dates | CONF net | t |")
    W("|---|---|---|---|---|---|---|")
    for r in plrows:
        W(f"| {r['h']} | {r['DISC_nd']} | {f(r['DISC_mean'])} | {f(r['DISC_t'])} | {r['CONF_nd']} | {f(r['CONF_mean'])} | {f(r['CONF_t'])} |")
    passed = [r["h"] for r in tab if r["PASS"]]
    W(f"\n## PASS list: {passed if passed else 'none'}\n")
    if passed:
        W("## Portfolio simulation on CONFIRMATION (max 10 positions, 1/10 capital each, net)\n")
        W("| H | series | arith %/yr | compound %/yr | Sharpe | maxDD % | worst day % | days active / sessions | top-5 days share of P&L | placebo arith %/yr (non-stress) | placebo Sharpe |")
        W("|" + "---|" * 11)
        for h in passed:
            reg = HYP[h][0]
            days = np.where(X.flags[reg])[0]
            res = simulate(X, h, days, True)
            rng = np.random.default_rng(1)
            nonst = np.array([j for j in np.where(~X.flags[reg])[0] if SPLITD <= X.dates[j] <= C1])
            pj = rng.choice(nonst, size=min(len(days[[SPLITD <= X.dates[j] <= C1 for j in days]]), len(nonst)), replace=False)
            pres = simulate(X, h, pj, False)
            for lab in ("raw", "abn"):
                r, p = res[lab], pres[lab]
                W(f"| {h} | {lab} | {r['arith']*100:.1f} | {r['comp']*100:.1f} | {r['sharpe']:.2f} | {r['maxdd']*100:.1f} | {r['worst']*100:.2f} | {r['active']}/{r['sessions']} | {f(r['top5_share'])} | {p['arith']*100:.1f} | {p['sharpe']:.2f} |")
    W("\n<!-- narrative below is hand-written, kept out of generated section -->")
    (RES / "factory_F4_generated_tables.md").write_text("\n".join(lines))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
