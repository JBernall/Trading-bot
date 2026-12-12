#!/usr/bin/env python
"""Economically-linked momentum study ("collateral damage, slow"; cf. Cohen & Frazzini customer momentum).

Run (cache only, no network):  .venv/bin/python scripts/link_momentum_study.py
Inputs: data/edgar_pilot/daily (daily bars), data/collateral/links_llm.csv, data/edgar_pilot/sub (SIC, sector table only).
Outputs: results/link_momentum.md, results/link_momentum_*.csv

PRE-SPECIFIED DESIGN
Signal: for linked stock P and date t, S(t;L) = mean over P's valid leaders (link since_year <= year(t), expected_sign != 0,
  strength >= 2, leader has data) of expected_sign x leader SPY-abnormal return over the L sessions ending at close t
  (compound stock return minus compound SPY return). L in {1, 5, 21}.
Portfolios: formed at close t, entered at next session's open, held H sessions (exit close t+H), overlapping tranches of 1/H.
  Combos (L,H): (1,1) (1,5) (5,5) (21,21). Each formation date: eligible = S finite, 20-day mean dollar volume >= 25M, close >= 5;
  needs >= 30 eligible. Long top quintile / short bottom quintile of S, equal weight, each side sums to 1 (spread = long - short).
  Large-shock variant: leg names must also have |S| >= own trailing-250-day (t-250..t-1, min 120) 90th percentile of |S|.
Returns: SPY-abnormal (beta 1), open-to-close on day 1 of a tranche, close-to-close afterwards (equals open(t+1)->close(t+H)).
Costs: round trip per name = 20 bps (25-100M) / 12 bps (>100M) [fallback from the task: results/gap_fade_spreads.csv holds gap-day
  stress spreads, not typical quoted spreads, so it is not used] + 5 bps open auction slippage + 2 bps fees; charged on |change in
  aggregate target weight| x RT/2 (H=1: gross, tranches never net); shorts 3 bps/session on short exposure.
Stats: DISCOVERY < 2024-01-01 <= CONFIRMATION. t = Newey-West (Bartlett, lags = H) on mean daily return. Sharpe t ~ mean t.
Primary rule (fixed): (L=5,H=5), strength >= 2, long-short. Bar: discovery net t > 2.5 AND confirmation net mean > 0 with t > 1.5.
Family: 4 combos x {long-short, long-only abnormal, large-shock long-short} = 12 cells, Benjamini-Hochberg 10% on discovery
  one-sided p of net mean.
Fama-MacBeth: daily cross-section of forward abnormal return (same entry/horizon) on S and own past abnormal return over the same
  L (all three winsorised at the cross-sectional 2nd/98th percentile); NW t with lags = H.
EXPLORATORY (not pre-specified): relation breakdown, sector table, strength>=1 not run.
"""
import sys
import json
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edgar_event_study as ees  # noqa: E402

ROOT, DATA, RES, NY = ees.ROOT, ees.DATA, ees.RES, ees.NY
SEED = 7
SPLIT = pd.Timestamp("2024-01-01")
START = pd.Timestamp("2019-01-02")
COMBOS = [(1, 1), (1, 5), (5, 5), (21, 21)]
MIN_DV, MIN_PX, MIN_N = 25e6, 5.0, 30
SLIP, FEES, BORROW = 5e-4, 2e-4, 3e-4
K_PLACEBO = 40


def log(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------ data
def load(links):
    cal = ees.Cal()
    need = set(links.leader) | set(links.linked) | {"SPY"}
    parts = []
    for f in sorted((DATA / "daily").glob("b_*.csv.gz")):
        d = pd.read_csv(f)
        d = d[d["sym"].isin(need)]
        if len(d):
            parts.append(d)
    df = pd.concat(parts, ignore_index=True)
    df["j"] = pd.to_datetime(df["t"], utc=True).dt.tz_convert(NY).dt.date.map(cal.dmap)
    df = df.dropna(subset=["j"]).drop_duplicates(["sym", "j"])
    syms = sorted(df["sym"].unique())
    si = {s: k for k, s in enumerate(syms)}
    n, S = len(syms), cal.S
    O, C, V = (np.full((S, n), np.nan) for _ in range(3))
    r, c = df["j"].astype(int).to_numpy(), df["sym"].map(si).to_numpy()
    O[r, c], C[r, c], V[r, c] = df["o"].to_numpy(), df["c"].to_numpy(), df["v"].to_numpy()
    dates = pd.DatetimeIndex(pd.to_datetime(list(cal.sdates)))
    last = int(np.nanmax(np.where(np.isfinite(C[:, si["SPY"]]), np.arange(S), -1)))
    keep = slice(0, last + 1)
    return syms, si, O[keep], C[keep], V[keep], dates[keep]


def nw_t(x, lags):
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 30:
        return np.nan, np.nan, n
    mu = x.mean()
    e = x - mu
    v = e @ e / n
    for k in range(1, min(lags, n - 1) + 1):
        v += 2 * (1 - k / (lags + 1)) * (e[k:] @ e[:-k]) / n
    se = np.sqrt(max(v, 1e-30) / n)
    return mu, mu / se, n


def pnorm_one(t):
    from math import erf, sqrt
    return 0.5 * (1 - erf(t / sqrt(2))) if np.isfinite(t) else np.nan


# ------------------------------------------------------------------ signal
class Panel:
    def __init__(self, links, syms, si, O, C, V, dates):
        self.syms, self.si, self.O, self.C, self.V, self.dates = syms, si, O, C, V, dates
        self.S, self.n = C.shape
        spy = si["SPY"]
        self.spyO, self.spyC = O[:, spy], C[:, spy]
        self.year = dates.year.to_numpy()
        # daily abnormal returns
        self.Ro = (C / O - 1) - (self.spyC / self.spyO - 1)[:, None]
        pc = np.vstack([np.full((1, self.n), np.nan), C[:-1]])
        spc = np.concatenate([[np.nan], self.spyC[:-1]])
        self.Rc = (C / pc - 1) - (self.spyC / spc - 1)[:, None]
        self.Ro_raw = C / O - 1
        self.Rc_raw = C / pc - 1
        dv = C * V
        self.dv20 = pd.DataFrame(dv).rolling(20, min_periods=15).mean().to_numpy()
        self.elig_base = (self.dv20 >= MIN_DV) & (C >= MIN_PX)
        self.AR = {}
        for L in sorted({c[0] for c in COMBOS}):
            self.AR[L] = self.abn(L)

    def abn(self, L):
        out = np.full((self.S, self.n), np.nan)
        out[L:] = (self.C[L:] / self.C[:-L] - 1) - (self.spyC[L:] / self.spyC[:-L] - 1)[:, None]
        return out

    def signal(self, links, L):
        num = np.zeros((self.S, self.n))
        cnt = np.zeros((self.S, self.n))
        ar = self.AR[L]
        for lead, lk, sg, y in zip(links.leader, links.linked, links.expected_sign, links.since_year):
            if lead not in self.si or lk not in self.si or lead == lk:
                continue
            a = sg * ar[:, self.si[lead]]
            a = np.where(self.year >= y, a, np.nan)
            ok = np.isfinite(a)
            p = self.si[lk]
            num[:, p] += np.where(ok, a, 0.0)
            cnt[:, p] += ok
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(cnt > 0, num / cnt, np.nan)


def shock_flag(Sg):
    a = pd.DataFrame(np.abs(Sg))
    q = a.rolling(250, min_periods=120).quantile(0.9).shift(1).to_numpy()
    return np.abs(Sg) >= q


# ------------------------------------------------------------------ backtest
def select(P, Sg, shock=None, min_n=MIN_N, start=START):
    """Return long/short weight matrices (S x n), each row summing to 1 or 0."""
    Wl, Ws = np.zeros((P.S, P.n)), np.zeros((P.S, P.n))
    elig = P.elig_base & np.isfinite(Sg)
    ok_days = np.zeros(P.S, bool)
    nl = np.zeros(P.S)
    ns = np.zeros(P.S)
    for t in range(P.S - 1):
        if P.dates[t] < start:
            continue
        idx = np.where(elig[t])[0]
        if len(idx) < min_n:
            continue
        ok_days[t] = True
        q = max(1, int(round(len(idx) * 0.2)))
        o = idx[np.argsort(Sg[t, idx], kind="stable")]
        lo, hi = o[:q], o[-q:]
        if shock is not None:
            lo = lo[shock[t, lo]]
            hi = hi[shock[t, hi]]
        if len(lo):
            Ws[t, lo] = 1.0 / len(lo)
        if len(hi):
            Wl[t, hi] = 1.0 / len(hi)
        nl[t], ns[t] = len(hi), len(lo)
    return Wl, Ws, ok_days, nl, ns


def rw_ret(W, H, Ro, Rc):
    """daily return of overlapping-tranche portfolio; tranche formed on row t earns rows t+1..t+H."""
    S = W.shape[0]
    z = np.zeros((1, W.shape[1]))
    cs = np.vstack([z, np.cumsum(W, axis=0)])  # cs[k] = sum rows < k
    # exposure on day d from rows d-1 .. d-H ; first day weights row d-1
    a1 = np.vstack([z, W[:-1]])
    idx_hi = np.arange(S)  # rows <= d-2  -> cs[d-1]
    idx_lo = np.maximum(np.arange(S) - H, 0)  # rows >= d-H -> cs[d-H]
    late = cs[np.maximum(idx_hi - 1, 0)] - cs[idx_lo]
    r1 = np.nansum(a1 * np.nan_to_num(Ro), axis=1)
    r2 = np.nansum(late * np.nan_to_num(Rc), axis=1)
    return (r1 + r2) / H, (a1 + late)  # exposure (unscaled by 1/H)


def cost_series(W, H, P):
    """one-way-equivalent cost of trading W tranche schedule (sum|dAgg| x RT/2 per name)."""
    S = W.shape[0]
    dvl = np.vstack([np.full((1, P.n), np.nan), P.dv20[:-1]])
    rt = np.where(dvl >= 100e6, 12e-4, 20e-4) + SLIP + FEES
    new = np.vstack([np.zeros((1, P.n)), W[:-1]])  # enters open d
    old = np.vstack([np.zeros((1 + H, P.n)), W[:-1 - H]])[:S]  # tranche formed d-1-H leaves at close d-1
    delta = (new - old) / H
    if H == 1:
        c = (np.abs(new) * rt / 2) * 2  # in and out the same day (gross, round trip)
        turn = np.abs(new).sum(1) * 2
    else:
        c = np.abs(delta) * rt / 2
        turn = np.abs(delta).sum(1)
    return np.nansum(c, axis=1), turn


def run_ls(P, Sg, H, shock=None, min_n=MIN_N, longshort_both=True):
    Wl, Ws, ok, nl, ns = select(P, Sg, shock, min_n)
    if longshort_both and shock is not None:
        both = (Wl.sum(1) > 0) & (Ws.sum(1) > 0)
        Wl, Ws = Wl * both[:, None], Ws * both[:, None]
    lr, _ = rw_ret(Wl, H, P.Ro, P.Rc)
    sr, exps = rw_ret(Ws, H, P.Ro, P.Rc)
    lraw, _ = rw_ret(Wl, H, P.Ro_raw, P.Rc_raw)
    cl, tl = cost_series(Wl, H, P)
    cs_, ts = cost_series(Ws, H, P)
    bor = BORROW * exps.sum(1) / H
    f = pd.DataFrame(dict(long=lr, short=sr, long_raw=lraw, cl=cl, cs=cs_, bor=bor, tl=tl, ts=ts), index=P.dates)
    f["nl"], f["ns"] = (Wl > 0).sum(1), (Ws > 0).sum(1)
    f["form"] = ok & ((Wl.sum(1) > 0) | (Ws.sum(1) > 0))
    f["gross_ls"] = f["long"] - f["short"]
    f["net_ls"] = f["gross_ls"] - f["cl"] - f["cs"] - f["bor"]
    f["net_long"] = f["long"] - f["cl"]
    f["net_long_raw"] = f["long_raw"] - f["cl"]
    f["net_short"] = -f["short"] - f["cs"] - f["bor"]
    # trim to the span from first formation to last row
    first = np.argmax(f["form"].to_numpy())
    return f.iloc[first + 1:]


def period(f, which):
    d = f.index
    if which == "DISC":
        return f[d < SPLIT]
    if which == "CONF":
        return f[d >= SPLIT]
    return f


def stat(x, H):
    mu, t, n = nw_t(x, H)
    return mu, t, n


def cellrow(f, H, col_g, col_n, which):
    sub = period(f, which)
    mg, tg, n = stat(sub[col_g], H)
    mn, tn, _ = stat(sub[col_n], H)
    sd = sub[col_n].std()
    return dict(n_days=n, gross_ann=mg * 252, gross_t=tg, net_ann=mn * 252, net_t=tn,
                net_sharpe=(mn / sd * np.sqrt(252)) if sd > 0 else np.nan, gross_bps_day=mg * 1e4, net_bps_day=mn * 1e4)


# ------------------------------------------------------------------ Fama-MacBeth
def wins(x):
    lo, hi = np.nanpercentile(x, [2, 98])
    return np.clip(x, lo, hi)


def fama_macbeth(P, Sg, L, H):
    own = P.AR[L]
    rows = []
    for t in range(P.S - H - 1):
        if P.dates[t] < START:
            continue
        idx = np.where(P.elig_base[t] & np.isfinite(Sg[t]) & np.isfinite(own[t]))[0]
        if len(idx) < MIN_N:
            continue
        y = (P.C[t + H, idx] / P.O[t + 1, idx] - 1) - (P.spyC[t + H] / P.spyO[t + 1] - 1)
        ok = np.isfinite(y)
        idx, y = idx[ok], y[ok]
        if len(idx) < MIN_N:
            continue
        s, o = wins(Sg[t, idx]), wins(own[t, idx])
        y = wins(y)
        X2 = np.column_stack([np.ones(len(idx)), s, o])
        X1 = X2[:, :2]
        b2 = np.linalg.lstsq(X2, y, rcond=None)[0]
        b1 = np.linalg.lstsq(X1, y, rcond=None)[0]
        q = max(1, int(round(len(idx) * 0.2)))
        ss = np.sort(Sg[t, idx])
        rows.append((P.dates[t], b2[1], b2[2], b1[1], ss[-q:].mean() - ss[:q].mean(), len(idx)))
    return pd.DataFrame(rows, columns=["date", "bS_ctrl", "bOwn", "bS_alone", "Sspread", "n"]).set_index("date")


# ------------------------------------------------------------------ main
def pf_summary(x, nl=None, ns=None, turn=None):
    x = x.dropna()
    n = len(x)
    eq = (1 + x).cumprod()
    dd = (eq / eq.cummax() - 1).min()
    return dict(n_days=n, ann_arith=x.mean() * 252, ann_comp=eq.iloc[-1] ** (252 / n) - 1,
                sharpe=x.mean() / x.std() * np.sqrt(252), max_dd=dd, worst_day=x.min())


def md_table(df, fmt=None):
    cols = list(df.columns)
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            v = r[c]
            if isinstance(v, (float, np.floating)):
                cells.append("" if not np.isfinite(v) else f"{v:.3f}" if abs(v) < 10 else f"{v:.1f}")
            else:
                cells.append(str(v))
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


def main():
    links_all = pd.read_csv(DATA.parent / "collateral" / "links_llm.csv")
    syms, si, O, C, V, dates = load(links_all)
    log("symbols loaded", len(syms), "sessions", len(dates), "last", dates[-1].date())
    P = Panel(links_all, syms, si, O, C, V, dates)
    links = links_all[(links_all.expected_sign != 0) & (links_all.strength >= 2)].copy()
    links = links[links.leader.isin(si) & links.linked.isin(si)]
    uni = sorted(set(links.linked))
    missing_leaders = sorted(set(links_all.leader) - set(si))
    elig_names = P.elig_base[:, [si[s] for s in uni]]
    after = dates >= START
    avg_elig = float(np.nanmean(elig_names[after].sum(1)))
    log("links used", len(links), "linked names", len(uni), "avg eligible/day", avg_elig)

    SIG = {L: P.signal(links, L) for L in {c[0] for c in COMBOS}}
    SH = {L: shock_flag(SIG[L]) for L in SIG}

    # ---- family
    cells, store = [], {}
    for (L, H) in COMBOS:
        for var in ["long-short", "long-only abnormal", "large-shock long-short"]:
            f = run_ls(P, SIG[L], H, SH[L] if var.startswith("large") else None)
            store[(L, H, var)] = f
            gcol, ncol = {"long-short": ("gross_ls", "net_ls"), "long-only abnormal": ("long", "net_long"),
                          "large-shock long-short": ("gross_ls", "net_ls")}[var]
            for w in ["DISC", "CONF"]:
                r = cellrow(f, H, gcol, ncol, w)
                r.update(L=L, H=H, variant=var, period=w)
                if var == "long-only abnormal":
                    sub = period(f, w)
                    r["avg_names"] = sub["nl"][sub["nl"] > 0].mean()
                else:
                    sub = period(f, w)
                    r["avg_names"] = sub["nl"][sub["nl"] > 0].mean()
                cells.append(r)
    cdf = pd.DataFrame(cells)
    cdf = cdf[["L", "H", "variant", "period", "n_days", "avg_names", "gross_ann", "gross_t", "net_ann", "net_t", "net_sharpe",
               "gross_bps_day", "net_bps_day"]]
    cdf.to_csv(RES / "link_momentum_cells.csv", index=False)

    # BH on discovery one-sided p (net mean t)
    d = cdf[cdf.period == "DISC"].copy().reset_index(drop=True)
    cf = cdf[cdf.period == "CONF"].reset_index(drop=True)
    d["p_disc"] = d["net_t"].map(pnorm_one)
    order = d["p_disc"].rank(method="first").astype(int)
    m = len(d)
    d["bh_thresh"] = order * 0.10 / m
    srt = d.sort_values("p_disc")
    kmax = 0
    for k, (_, r) in enumerate(srt.iterrows(), start=1):
        if r.p_disc <= k * 0.10 / m:
            kmax = k
    d["bh_pass"] = d["p_disc"].rank(method="first") <= kmax
    d["conf_net_ann"], d["conf_net_t"] = cf["net_ann"], cf["net_t"]
    bh = d[["L", "H", "variant", "net_ann", "net_t", "p_disc", "bh_pass", "conf_net_ann", "conf_net_t"]].rename(
        columns={"net_ann": "disc_net_ann", "net_t": "disc_net_t"})
    bh.to_csv(RES / "link_momentum_bh.csv", index=False)

    # ---- Fama-MacBeth
    fm_rows = []
    for (L, H) in COMBOS:
        fm = fama_macbeth(P, SIG[L], L, H)
        for w in ["DISC", "CONF"]:
            sub = fm[fm.index < SPLIT] if w == "DISC" else fm[fm.index >= SPLIT]
            r = dict(L=L, H=H, period=w, n_days=len(sub))
            for c in ["bS_ctrl", "bOwn", "bS_alone"]:
                mu, t, _ = nw_t(sub[c], H)
                r[c], r[c + "_t"] = mu, t
            r["S_spread"] = sub["Sspread"].mean()
            r["ctrl_spread_bps"] = r["bS_ctrl"] * r["S_spread"] * 1e4
            fm_rows.append(r)
    fmdf = pd.DataFrame(fm_rows)
    fmdf.to_csv(RES / "link_momentum_fm.csv", index=False)

    # ---- primary
    L0, H0 = 5, 5
    prim = store[(L0, H0, "long-short")]
    prim_rows = []
    for w in ["DISC", "CONF", "ALL"]:
        r = cellrow(prim, H0, "gross_ls", "net_ls", w)
        r["period"] = w
        prim_rows.append(r)
    pd_ = pd.DataFrame(prim_rows)
    pr_d = cellrow(prim, H0, "gross_ls", "net_ls", "DISC")
    pr_c = cellrow(prim, H0, "gross_ls", "net_ls", "CONF")
    passed = bool(pr_d["net_t"] > 2.5 and pr_c["net_ann"] > 0 and pr_c["net_t"] > 1.5)

    # ---- placebo
    rng = np.random.default_rng(SEED)
    plc = []
    lead_arr = links.leader.to_numpy()
    link_arr = links.linked.to_numpy()
    for k in range(K_PLACEBO):
        perm = rng.permutation(len(lead_arr))
        for _ in range(200):
            bad = np.where(lead_arr[perm] == link_arr)[0]
            if not len(bad):
                break
            for b in bad:
                o = rng.integers(len(perm))
                perm[b], perm[o] = perm[o], perm[b]
        lk = links.copy()
        lk["leader"] = lead_arr[perm]
        Sg = P.signal(lk, L0)
        f = run_ls(P, Sg, H0)
        row = dict(k=k)
        for w in ["DISC", "CONF"]:
            r = cellrow(f, H0, "gross_ls", "net_ls", w)
            row[w + "_gross_ann"], row[w + "_gross_t"] = r["gross_ann"], r["gross_t"]
            row[w + "_net_ann"], row[w + "_net_t"] = r["net_ann"], r["net_t"]
        plc.append(row)
        if k % 10 == 0:
            log("placebo", k)
    pl = pd.DataFrame(plc)
    pl.to_csv(RES / "link_momentum_placebo.csv", index=False)

    # ---- look-ahead controls
    la = []
    f_a = run_ls(P, P.signal(links[links.since_year == 2018], L0), H0)
    for w in ["DISC", "CONF", "ALL"]:
        r = cellrow(f_a, H0, "gross_ls", "net_ls", w)
        r["control"], r["period"] = "(a) since_year==2018 links only", w
        la.append(r)
    fb = prim[prim.index >= pd.Timestamp("2026-07-01")]
    mg, tg, nb = nw_t(fb["gross_ls"], H0)
    mn, tn, _ = nw_t(fb["net_ls"], H0)
    la.append(dict(control="(b) dates >= 2026-07-01 (primary rule)", period="2026H2", n_days=nb, gross_ann=mg * 252, gross_t=tg,
                   net_ann=mn * 252, net_t=tn, gross_bps_day=mg * 1e4, net_bps_day=mn * 1e4))
    # reference: primary same links 2018 vs the rest, post-2026-07 for (a)
    fab = f_a[f_a.index >= pd.Timestamp("2026-07-01")]
    mg2, tg2, n2 = nw_t(fab["gross_ls"], H0)
    mn2, tn2, _ = nw_t(fab["net_ls"], H0)
    la.append(dict(control="(a)+(b) 2018 links, dates >= 2026-07-01", period="2026H2", n_days=n2, gross_ann=mg2 * 252, gross_t=tg2,
                   net_ann=mn2 * 252, net_t=tn2, gross_bps_day=mg2 * 1e4, net_bps_day=mn2 * 1e4))
    ladf = pd.DataFrame(la)
    ladf.to_csv(RES / "link_momentum_lookahead.csv", index=False)
    n_form_b = int(prim.loc[prim.index >= pd.Timestamp("2026-07-01"), "form"].sum())

    # ---- by relation (EXPLORATORY; min names relaxed to 15)
    rel = []
    for rname in ["supplier", "customer", "competitor", "ecosystem"]:
        lk = links[links.relation == rname]
        Sg = P.signal(lk, L0)
        f = run_ls(P, Sg, H0, min_n=15)
        for w in ["DISC", "CONF"]:
            r = cellrow(f, H0, "gross_ls", "net_ls", w)
            r.update(relation=rname, period=w, n_links=len(lk), n_linked=lk.linked.nunique(),
                     avg_names=period(f, w)["nl"][period(f, w)["nl"] > 0].mean())
            rel.append(r)
    reldf = pd.DataFrame(rel)
    reldf.to_csv(RES / "link_momentum_relation.csv", index=False)

    # ---- portfolio summary (primary, confirmation)
    pc_ = period(prim, "CONF")
    ps = []
    for name, col, leg in [("long-short net", "net_ls", "ls"), ("long-short gross", "gross_ls", "ls"),
                           ("long-only abnormal net", "net_long", "l"), ("long-only abnormal gross", "long", "l"),
                           ("long-only RAW net", "net_long_raw", "l"), ("short leg (as P&L) net", "net_short", "s")]:
        r = pf_summary(pc_[col])
        r["portfolio"] = name
        if leg == "ls":
            r["avg_names_per_side"] = f"{pc_['nl'][pc_['nl'] > 0].mean():.1f} L / {pc_['ns'][pc_['ns'] > 0].mean():.1f} S"
            r["annual_turnover_x"] = (pc_["tl"].mean() + pc_["ts"].mean()) * 252 / 2
        elif leg == "l":
            r["avg_names_per_side"] = f"{pc_['nl'][pc_['nl'] > 0].mean():.1f} L"
            r["annual_turnover_x"] = pc_["tl"].mean() * 252
        else:
            r["avg_names_per_side"] = f"{pc_['ns'][pc_['ns'] > 0].mean():.1f} S"
            r["annual_turnover_x"] = pc_["ts"].mean() * 252
        ps.append(r)
    psdf = pd.DataFrame(ps)[["portfolio", "n_days", "ann_arith", "ann_comp", "sharpe", "max_dd", "worst_day", "avg_names_per_side",
                              "annual_turnover_x"]]
    psdf.to_csv(RES / "link_momentum_portfolio.csv", index=False)

    # ---- latest portfolio (illustration only)
    t = len(dates) - 1
    Sg = SIG[L0]
    idx = np.where(P.elig_base[t] & np.isfinite(Sg[t]))[0]
    q = max(1, int(round(len(idx) * 0.2)))
    o = idx[np.argsort(Sg[t, idx], kind="stable")]
    lines = []
    for side, sel in [("LONG", o[::-1][:10]), ("SHORT", o[:10])]:
        for p in sel:
            why = []
            for _, rr in links[links.linked == syms[p]].iterrows():
                if rr.since_year <= dates[t].year:
                    a = P.AR[L0][t, si[rr.leader]]
                    if np.isfinite(a):
                        why.append(f"{rr.leader}({rr.relation[:4]},{int(rr.expected_sign):+d}){a * 100:+.1f}%")
            lines.append(dict(side=side, symbol=syms[p], S_pct=Sg[t, p] * 100, n_eligible=len(idx), quintile_size=q,
                              leader_moves_5d_abn=" ".join(why)))
    ldf = pd.DataFrame(lines)
    ldf.to_csv(RES / "link_momentum_latest.csv", index=False)

    # ---- sector concentration (SIC from SEC submissions cache)
    sic = {}
    for fp in (DATA / "sub").glob("CIK*.json"):
        try:
            j = json.loads(fp.read_text() or "{}")
        except Exception:
            continue
        for tk in j.get("tickers") or []:
            if tk in uni:
                sic[tk] = j.get("sicDescription") or "?"
    sec = pd.Series({u: sic.get(u, "unknown") for u in uni}).value_counts().rename("n_linked").reset_index()
    sec.columns = ["sic_description", "n_linked"]
    sec["share"] = sec["n_linked"] / len(uni)
    sec.to_csv(RES / "link_momentum_sector.csv", index=False)

    # ---------------- markdown
    fmt = lambda df: md_table(df)
    prim_fm = fmdf[(fmdf.L == 5) & (fmdf.H == 5)]
    head = cdf[cdf.variant == "long-short"][["L", "H", "period", "n_days", "avg_names", "gross_ann", "gross_t", "net_ann", "net_t",
                                             "net_sharpe"]]
    pl_s = {}
    for w in ["DISC", "CONF"]:
        pl_s[w] = (pl[w + "_gross_ann"].mean(), pl[w + "_gross_ann"].std(), pl[w + "_gross_t"].mean(), pl[w + "_gross_t"].std(),
                   pl[w + "_net_ann"].mean())
    real_g = {w: cellrow(prim, H0, "gross_ls", "net_ls", w) for w in ["DISC", "CONF"]}
    pl_p = {w: float((pl[w + "_gross_t"] >= real_g[w]["gross_t"]).mean()) for w in ["DISC", "CONF"]}
    top_sec = ", ".join(f"{r.sic_description} {r.n_linked}" for r in sec.head(6).itertuples())
    leader_cnt = links.groupby("linked").size()
    out = []
    out.append("# Economically linked momentum (\"collateral damage, slow\")\n")
    out.append("Generated by `scripts/link_momentum_study.py` (cache only). Design is pre-specified in that file's docstring.\n")
    out.append(f"## Universe\n\n- Links used (strength>=2, expected_sign!=0, leaders with data): {len(links)} of {len(links_all)}; "
               f"{links.leader.nunique()} leaders, {len(uni)} linked names; leaders missing from bars: {', '.join(missing_leaders) or 'none'}.\n"
               f"- Average eligible names/day (dv20>=25M, close>=5, S defined) after {START.date()}: {avg_elig:.0f}; "
               f"leaders per linked name median {leader_cnt.median():.0f}.\n"
               f"- Data through {dates[-1].date()}. Sector concentration of linked universe (SIC): {top_sec}.\n")
    out.append("## Verdict\n\n" + ("**PASS**" if passed else "**FAIL**") +
               f" on the fixed bar. Primary (L=5,H=5, long-short): discovery net {pr_d['net_ann'] * 100:.1f}%/yr t={pr_d['net_t']:.2f} "
               f"(need >2.5); confirmation net {pr_c['net_ann'] * 100:.1f}%/yr t={pr_c['net_t']:.2f} (need >0 and >1.5).\n")
    out.append("## Headline: long-short, SPY-abnormal (annualised, x252; t = Newey-West, lags=H)\n\n" + fmt(head) + "\n")
    out.append("## Full 12-cell family (all variants)\n\n" + fmt(cdf) + "\n")
    out.append("## Benjamini-Hochberg 10% on discovery net t (12 cells)\n\n" + fmt(bh) + "\n")
    out.append("## Fama-MacBeth (fwd abnormal return on S and own past abnormal return, same L)\n\n"
               "bS_ctrl = coefficient on S controlling own momentum/reversal; bS_alone without the control; ctrl_spread_bps = "
               "bS_ctrl x average top-minus-bottom-quintile S gap, in bps over the holding window.\n\n" + fmt(fmdf) + "\n")
    out.append(f"## Placebo ({K_PLACEBO} reshuffles of leader labels across links, primary rule, gross)\n\n"
               f"Discovery: real {real_g['DISC']['gross_ann'] * 100:.1f}%/yr t={real_g['DISC']['gross_t']:.2f}; placebo mean "
               f"{pl_s['DISC'][0] * 100:.1f}%/yr (sd {pl_s['DISC'][1] * 100:.1f}), mean t {pl_s['DISC'][2]:.2f} (sd {pl_s['DISC'][3]:.2f}); "
               f"share of placebos with t >= real {pl_p['DISC']:.2f}.\n\n"
               f"Confirmation: real {real_g['CONF']['gross_ann'] * 100:.1f}%/yr t={real_g['CONF']['gross_t']:.2f}; placebo mean "
               f"{pl_s['CONF'][0] * 100:.1f}%/yr (sd {pl_s['CONF'][1] * 100:.1f}), mean t {pl_s['CONF'][2]:.2f} (sd {pl_s['CONF'][3]:.2f}); "
               f"share of placebos with t >= real {pl_p['CONF']:.2f}.\n")
    out.append("## Look-ahead controls (primary rule)\n\n" + fmt(ladf) +
               f"\n\n(b): {int(ladf[ladf.period == '2026H2'].n_days.iloc[0])} return days since 2026-07-01 ({n_form_b} formation days). "
               "Far too short to test anything.\n")
    out.append("## By relation (EXPLORATORY; min names per day relaxed to 15)\n\n" + fmt(
        reldf[["relation", "period", "n_links", "n_linked", "avg_names", "n_days", "gross_ann", "gross_t", "net_ann", "net_t"]]) + "\n")
    out.append("## Primary rule, confirmation portfolio summary (net of costs)\n\n" + fmt(psdf) +
               "\n\nannual_turnover_x = one-way traded notional per year divided by capital per side.\n")
    out.append("## Latest portfolio under the primary rule (illustration only, NOT a recommendation)\n\n"
               f"Formed at close {dates[t].date()}; eligible {len(idx)}, quintile {q}. Top 10 each side shown. Leader moves = 5-day "
               "SPY-abnormal return (relation, expected sign).\n\n" + fmt(ldf) + "\n")
    out.append("## Primary rule, all periods\n\n" + fmt(pd_) + "\n")
    out.append("## Sector table (SIC, linked universe)\n\n" + fmt(sec.head(15)) + "\n")
    out.append("## Caveats\n\n"
               "1. Links were written by an LLM with present-day knowledge: hindsight about which links matter and since_year dates. "
               "Controls (a) and (b) only partly address this.\n"
               "2. Only 76 leaders, current tickers only (survivorship), linked universe tech/semis heavy, so effective independent bets are few "
               "and the quintile legs are highly correlated sector bets.\n"
               "3. The confirmation period (2024-) has been used in this project for other hypotheses (multiple looks). Costs use the 30/20/12 bps "
               "fallback (gap_fade spreads are gap-day stress values); the open-auction fill is assumed. Long-only abnormal assumes a costless SPY hedge.\n")
    (RES / "link_momentum.md").write_text("\n".join(out))
    log("PASS" if passed else "FAIL")
    log(head.to_string())
    log(fmdf.to_string())


if __name__ == "__main__":
    main()
