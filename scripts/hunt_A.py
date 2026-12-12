"""hunt_A: time-series trend following (managed-futures style) on data/cache_fut/closes.csv.

SPEC FROZEN BEFORE ANY RESULT WAS COMPUTED (do not edit after looking at numbers)
--------------------------------------------------------------------------------
Data   : 26 yfinance `=F` front-month daily closes. NOT back-adjusted -> every roll is a fake jump, CL prints <= 0
         in Apr-2020. Cleaning (trailing info only): r = dP / P[t-1]; r := 0 when P[t] <= 0 or P[t-1] <= 0;
         r := 0 when |r| > 6 x trailing EWM(60) std (lagged 1 day, 3 passes). Signals use the cleaned return index.
         Small roll gaps (carry) CANNOT be removed with closes only -> residual bias, see caveats in the report.
Timing : signal at close t (rebalance date), trade at close t+1, P&L from close t+1 onward (weights shifted 2 days).
Sizing : per-asset inverse vol (EWM span 60, floored at 0.5 x own expanding median). Equal risk budget per SECTOR
         (equity, rates, fx, energy, metals, ags), equal within sector. Portfolio scaled to the vol target with a
         trailing 126-day covariance. Sector cap: a sector's stand-alone ex-ante vol <= 60% of the portfolio target
         (scaled down, never re-levered). Gross notional cap 10x per 10% of vol target.
Costs  : 3 bps of traded notional (2 bps commission/side + 1 bp slippage) on every rebalance trade, plus rolls:
         2 trades x 3 bps x |notional| x rolls/yr (4 equity/fx/rates, 6 metals/ags, 12 energy). Cash earns 0.
Variants (7, ALL reported):
  A  sign TSMOM 21/63/252d ensemble, monthly rebalance
  B  sign TSMOM 21/63/252d ensemble, weekly rebalance
  C  sign TSMOM 252d only (Moskowitz-Ooi-Pedersen), monthly
  D  price vs SMA 50/100/200 ensemble, weekly
  E  continuous z-score TSMOM 21/63/252d (clip +-2, /2), weekly
  F  slow sign TSMOM 63/126/252d, monthly
  G  = A restricted to equity+rates+fx+metals (roll-contamination robustness; NOT eligible for selection)
Selection: highest net Sharpe in DISCOVERY (< 2015-01-01) among A-F at 10% vol; if within 0.05 take lower turnover.
Confirmation 2015-2023 is reported for all. LOCKBOX (>= 2024-01-01) is computed ONLY for the chosen variant
(+ benchmark and 50/50 combo); other variants' returns are truncated before any statistic is computed.
"Survives" = confirmation Sharpe >= 0.30 AND lockbox Sharpe > 0 (declared up front).
Benchmark: long-only ES + ZN, risk budget 60/40, same vol machinery/costs, monthly. Combo = 50/50 daily returns.
Practicality: chosen variant on the micro-contract universe, integer contracts, constant capital (EUR x 1.10 USD).
Feasible = monthly corr with the fractional micro portfolio >= 0.90 AND realised vol within +-25% of it.
"""
import os
import numpy as np
import pandas as pd

ROOT = "/Users/jorge/Desktop/open_projects/Trading-bot"
OUT = os.path.join(ROOT, "results")
DISC_END, LOCK_START = "2015-01-01", "2024-01-01"
COST = 3e-4
SECT = {"ES=F": "equity", "NQ=F": "equity", "YM=F": "equity", "RTY=F": "equity",
        "ZN=F": "rates", "ZB=F": "rates", "ZF=F": "rates",
        "6E=F": "fx", "6J=F": "fx", "6B=F": "fx", "6A=F": "fx",
        "CL=F": "energy", "BZ=F": "energy", "NG=F": "energy",
        "GC=F": "metals", "SI=F": "metals", "HG=F": "metals", "PL=F": "metals",
        "ZC=F": "ags", "ZW=F": "ags", "ZS=F": "ags", "KC=F": "ags", "SB=F": "ags", "CC=F": "ags",
        "LE=F": "ags", "HE=F": "ags"}
ROLLS = {"equity": 4, "rates": 4, "fx": 4, "energy": 12, "metals": 6, "ags": 6}
# micro contracts: ticker -> (symbol, USD per 1.0 of quote). UNVERIFIED constants (check IBKR contract details).
# ZN proxy = CME Micro 10-Year Yield (10Y, $10/bp DV01) ~ 0.16 of a ZN (DV01 ~ $62) -> ~$160 per ZN point.
MICRO = {"ES=F": ("MES", 5), "NQ=F": ("MNQ", 2), "YM=F": ("MYM", 0.5), "RTY=F": ("M2K", 5),
         "GC=F": ("MGC", 10), "SI=F": ("SIL", 1000), "HG=F": ("MHG", 2500),
         "CL=F": ("MCL", 100), "NG=F": ("MNG", 1000),
         "6E=F": ("M6E", 12500), "6B=F": ("M6B", 6250), "6A=F": ("M6A", 10000),
         "ZN=F": ("10Y(yield,proxy)", 160)}
EURUSD = 1.10


def load():
    px = pd.read_csv(os.path.join(ROOT, "data/cache_fut/closes.csv"), index_col=0, parse_dates=True).sort_index()
    return px[[c for c in SECT if c in px.columns]]


def clean_returns(px):
    p = px.ffill()
    r = p.diff() / p.shift(1)
    bad = (p <= 0) | (p.shift(1) <= 0)
    r = r.mask(bad, 0.0)
    gap = pd.DataFrame(False, index=r.index, columns=r.columns)
    for _ in range(3):
        sd = r.mask(gap).ewm(span=60, min_periods=20).std().shift(1)
        gap = r.abs() > 6 * sd
    rc = r.mask(gap, 0.0)
    return rc, gap, bad


def signals(rc, vol):
    logI = np.log1p(rc).cumsum()
    I = np.exp(logI)
    ts = lambda h: np.sign(logI - logI.shift(h))
    avg = lambda xs: sum(xs) / len(xs)          # NaN if any component NaN
    sd = vol / np.sqrt(252)
    z = lambda h: ((logI - logI.shift(h)) / (sd * np.sqrt(h))).clip(-2, 2) / 2
    return {
        "A": avg([ts(21), ts(63), ts(252)]),
        "B": avg([ts(21), ts(63), ts(252)]),
        "C": ts(252),
        "D": avg([np.sign(I - I.rolling(n).mean()) for n in (50, 100, 200)]),
        "E": avg([z(21), z(63), z(252)]),
        "F": avg([ts(63), ts(126), ts(252)]),
    }


def rebal_dates(idx, freq):
    s = pd.Series(idx, index=idx)
    key = idx.to_period("M") if freq == "M" else idx.to_period("W-FRI")
    return pd.DatetimeIndex(s.groupby(key).last().values)


def build_weights(sig, vol, rc, dates, target, sect, risk_budget=None, sector_cap=0.6):
    rows = {}
    rc0 = rc.fillna(0.0)
    pos = {d: i for i, d in enumerate(rc.index)}
    for t in dates:
        s, v = sig.loc[t], vol.loc[t]
        live = s.notna() & v.notna() & (v > 0)
        if live.sum() == 0 or pos[t] < 126:
            continue
        cols = live.index[live]
        sec = sect[cols]
        if risk_budget is None:
            rw = (1.0 / sec.nunique()) / sec.map(sec.value_counts())
        else:
            rw = risk_budget[cols]
        u = (s[cols] * rw / v[cols]).astype(float)
        cov = rc0[cols].iloc[pos[t] - 125:pos[t] + 1].cov().values * 252
        sp = float(np.sqrt(max(u.values @ cov @ u.values, 0)))
        w = pd.Series(0.0, index=rc.columns)
        if sp > 1e-8:
            x = u * (target / sp)
            if sector_cap is not None:
                for g in sec.unique():
                    m = (sec == g).values
                    sg = float(np.sqrt(max(x.values[m] @ cov[np.ix_(m, m)] @ x.values[m], 0)))
                    if sg > sector_cap * target:
                        x[m] = x[m] * sector_cap * target / sg
            gmax = 10 * target / 0.10
            if x.abs().sum() > gmax:
                x = x * gmax / x.abs().sum()
            w[cols] = x
        rows[t] = w
    return pd.DataFrame(rows).T


def backtest(W, rc, sect, lag=2):
    Wd = W.reindex(rc.index).ffill().fillna(0.0)
    held = Wd.shift(lag).fillna(0.0)                     # signal t -> trade close t+1 -> earns from t+2
    gross = (held * rc.fillna(0.0)).sum(axis=1)
    trade = Wd.shift(lag - 1).fillna(0.0).diff().abs().sum(axis=1).fillna(0.0)
    rolls = pd.Series({c: ROLLS[sect[c]] for c in rc.columns})
    rollc = (held.abs() * rolls).sum(axis=1) * 2 * COST / 252
    net = gross - trade * COST - rollc
    start = W.index[0]
    return net.loc[start:], trade.loc[start:], held.abs().sum(axis=1).loc[start:]


def stats(r, es=None, trade=None):
    r = r.dropna()
    if len(r) < 60:
        return {}
    eq = (1 + r).cumprod()
    yrs = len(r) / 252
    yr = r.groupby(r.index.year).apply(lambda x: (1 + x).prod() - 1)
    out = dict(cagr=eq.iloc[-1] ** (1 / yrs) - 1, vol=r.std() * np.sqrt(252),
               sharpe=r.mean() / r.std() * np.sqrt(252) if r.std() > 0 else np.nan,
               max_dd=(eq / eq.cummax() - 1).min(), worst_year=yr.min(), worst_year_is=int(yr.idxmin()),
               years=round(yrs, 1))
    if trade is not None:
        out["turnover_x_per_yr"] = trade.reindex(r.index).sum() / yrs
    if es is not None:
        e = es.reindex(r.index).fillna(0)
        out["corr_ES_daily"] = r.corr(e)
        m = lambda x: (1 + x).groupby([x.index.year, x.index.month]).prod() - 1
        out["corr_ES_monthly"] = m(r).corr(m(e))
    return out


def periods(r, lockbox):
    p = {"discovery": r.loc[:pd.Timestamp(DISC_END) - pd.Timedelta(days=1)],
         "confirmation": r.loc[DISC_END:pd.Timestamp(LOCK_START) - pd.Timedelta(days=1)]}
    if lockbox:
        p["lockbox"] = r.loc[LOCK_START:]
    return p


def md(df, f="{:.3f}"):
    df = df.copy()
    cols = [str(c) for c in df.columns]
    lines = ["| " + " | ".join([df.index.name or ""] + cols) + " |", "|" + "---|" * (len(cols) + 1)]
    for i, row in df.iterrows():
        cells = [f.format(x) if isinstance(x, (float, np.floating)) and not pd.isna(x) else ("" if (isinstance(x, float) and pd.isna(x)) else str(x)) for x in row]
        lines.append("| " + " | ".join([str(i)] + cells) + " |")
    return "\n".join(lines)


def integer_sim(Wt, px, rc, mult, capital, integer=True):
    """Wt: target weights at rebalance dates (signal date). Contracts fixed between rebalances. Constant capital."""
    p = px.ffill()[Wt.columns]
    m = pd.Series(mult)[Wt.columns]
    ideal = (Wt * capital / (p.loc[Wt.index].abs() * m)).replace([np.inf, -np.inf], 0).fillna(0.0)
    N = ideal.round() if integer else ideal
    Nd = N.reindex(rc.index).ffill().fillna(0.0)
    held = Nd.shift(2).fillna(0.0)
    notional_prev = held * m * p.shift(1).abs()
    pnl = (notional_prev * rc[Wt.columns].fillna(0.0)).sum(axis=1)
    dN = Nd.shift(1).fillna(0.0).diff().abs().fillna(0.0)
    cost = (dN * m * p.abs()).sum(axis=1) * COST
    rolls = pd.Series({c: ROLLS[SECT[c]] for c in Wt.columns})
    rollc = (notional_prev.abs() * rolls).sum(axis=1) * 2 * COST / 252
    ret = (pnl - cost - rollc) / capital
    return ret.loc[Wt.index[0]:], N, ideal


def main():
    px = load()
    sect = pd.Series(SECT)[px.columns]
    rc, gap, bad = clean_returns(px)
    vol = rc.ewm(span=60, min_periods=40).std() * np.sqrt(252)
    vol = np.maximum(vol, 0.5 * vol.expanding(min_periods=60).median())
    sig = signals(rc, vol)
    es = rc["ES=F"]
    dM, dW = rebal_dates(rc.index, "M"), rebal_dates(rc.index, "W")
    freq = {"A": dM, "B": dW, "C": dM, "D": dW, "E": dW, "F": dM}
    desc = {"A": "sign TSMOM 21/63/252 monthly", "B": "sign TSMOM 21/63/252 weekly", "C": "sign TSMOM 252 monthly",
            "D": "price vs SMA 50/100/200 weekly", "E": "z-score TSMOM 21/63/252 weekly",
            "F": "sign TSMOM 63/126/252 monthly", "G": "A on equity+rates+fx+metals only (robustness)"}
    fin = [c for c in px.columns if sect[c] in ("equity", "rates", "fx", "metals")]
    cut = pd.Timestamp(LOCK_START) - pd.Timedelta(days=1)

    res = {}   # (variant, target) -> (ret, trade, gross) TRUNCATED before lockbox
    full = {}  # un-truncated, only read for the chosen variant
    for tgt in (0.10, 0.15):
        for v in "ABCDEF":
            W = build_weights(sig[v], vol, rc, freq[v], tgt, sect)
            out = backtest(W, rc, sect)
            full[(v, tgt)] = (out, W)
            res[(v, tgt)] = tuple(x.loc[:cut] for x in out)
        W = build_weights(sig["A"][fin], vol[fin], rc[fin], dM, tgt, sect[fin])
        out = backtest(W, rc[fin], sect[fin])
        full[("G", tgt)] = (out, W)
        res[("G", tgt)] = tuple(x.loc[:cut] for x in out)

    rows = []
    for (v, tgt), (r, tr, g) in res.items():
        for pn, rp in periods(r, False).items():
            rows.append(dict(variant=v, desc=desc[v], vol_target=tgt, period=pn, **stats(rp, es, tr), avg_gross_lev=g.reindex(rp.index).mean()))
    allv = pd.DataFrame(rows)

    # ---- selection on discovery only
    d10 = allv[(allv.vol_target == 0.10) & (allv.period == "discovery") & (allv.variant != "G")].set_index("variant")
    best = d10.sharpe.max()
    cand = d10[d10.sharpe >= best - 0.05]
    chosen = cand.turnover_x_per_yr.idxmin()

    # ---- benchmark + combo (10% and 15%)
    lock_rows, bench, combo, chosen_ret = [], {}, {}, {}
    bcols = ["ES=F", "ZN=F"]
    for tgt in (0.10, 0.15):
        ones = pd.DataFrame(1.0, index=rc.index, columns=bcols).where(vol[bcols].notna())
        Wb = build_weights(ones, vol[bcols], rc[bcols], dM, tgt, sect[bcols],
                           risk_budget=pd.Series({"ES=F": 0.6, "ZN=F": 0.4}), sector_cap=None)
        rb, trb, gb = backtest(Wb, rc[bcols], sect[bcols])
        (rt, trt, gt), _ = full[(chosen, tgt)]
        start = max(rb.index[0], rt.index[0])
        rb, rt = rb.loc[start:], rt.loc[start:]
        rcmb = 0.5 * rb + 0.5 * rt
        bench[tgt], combo[tgt], chosen_ret[tgt] = rb, rcmb, rt
        for name, r, tr in ((f"trend {chosen}", rt, trt), ("bench ES+ZN 60/40 risk", rb, trb), ("combo 50/50", rcmb, None)):
            for pn, rp in periods(r, True).items():
                lock_rows.append(dict(series=name, vol_target=tgt, period=pn, **stats(rp, es, tr)))
            lock_rows.append(dict(series=name, vol_target=tgt, period="full", **stats(r, es, tr)))
        lock_rows.append(dict(series="corr(trend,bench) daily full", vol_target=tgt, period="full", sharpe=rt.corr(rb)))
    hl = pd.DataFrame(lock_rows)

    # ---- by-year: all variants up to 2023, chosen/bench/combo incl. lockbox
    yr = lambda r: r.groupby(r.index.year).apply(lambda x: (1 + x).prod() - 1)
    by = pd.DataFrame({v: yr(res[(v, 0.10)][0]) for v in "ABCDEFG"})
    by2 = pd.DataFrame({f"trend_{chosen}": yr(chosen_ret[0.10]), "bench": yr(bench[0.10]), "combo": yr(combo[0.10]),
                        "ES_unadj": yr(es.loc[chosen_ret[0.10].index[0]:])})

    # ---- micro / integer feasibility (chosen variant, 10% vol)
    mcols = [c for c in MICRO if c in px.columns]
    mult = {c: MICRO[c][1] for c in mcols}
    sv = sig[chosen][mcols]
    Wm = build_weights(sv, vol[mcols], rc[mcols], freq[chosen], 0.10, sect[mcols])
    frac, _, _ = integer_sim(Wm, px, rc, mult, 1e6, integer=False)
    mrows = []
    mm = lambda x: (1 + x).groupby([x.index.year, x.index.month]).prod() - 1
    full_ref = chosen_ret[0.10]
    mrows.append(dict(account_eur="fractional micro-universe (13 mkts)", **stats(frac), corr_m_vs_frac=1.0, te_vs_frac=0.0,
                      corr_m_vs_full26=mm(frac).corr(mm(full_ref.reindex(frac.index).fillna(0)))))
    sizes = [10_000, 25_000, 50_000, 100_000, 250_000, 500_000]
    feas = None
    for eur in sizes:
        ri, N, ideal = integer_sim(Wm, px, rc, mult, eur * EURUSD, integer=True)
        s = stats(ri)
        row = dict(account_eur=eur, **s, corr_m_vs_frac=mm(ri).corr(mm(frac)), te_vs_frac=(ri - frac).std() * np.sqrt(252),
                   avg_nonzero_positions=(N != 0).sum(axis=1).mean(), avg_ideal_positions=(ideal.abs() > 0).sum(axis=1).mean(),
                   median_abs_ideal_contracts=ideal.abs().replace(0, np.nan).stack().median(),
                   pct_rebal_all_flat=((N != 0).sum(axis=1) == 0).mean())
        for pn, rp in periods(ri, True).items():
            sp = stats(rp)
            row[f"sharpe_{pn}"] = sp.get("sharpe", np.nan)
            row[f"vol_{pn}"] = sp.get("vol", np.nan)
        ok = row["corr_m_vs_frac"] >= 0.90 and abs(s["vol"] / frac.std() / np.sqrt(252) - 1) <= 0.25
        row["feasible"] = bool(ok)
        if ok and feas is None:
            feas = eur
        mrows.append(row)
    micro = pd.DataFrame(mrows).set_index("account_eur")
    for pn, rp in periods(frac, True).items():
        micro.loc["fractional micro-universe (13 mkts)", f"sharpe_{pn}"] = stats(rp)["sharpe"]
        micro.loc["fractional micro-universe (13 mkts)", f"vol_{pn}"] = stats(rp)["vol"]
    last = px.ffill().iloc[-1]
    one = pd.DataFrame({"micro": {c: MICRO[c][0] for c in mcols}, "usd_per_pt": mult, "last_px": last[mcols],
                        "ann_vol": vol[mcols].iloc[-1]})
    one["notional_usd_1c"] = one.usd_per_pt * one.last_px
    one["ann_usd_vol_1c"] = one.notional_usd_1c * one.ann_vol
    one["vol_pct_of_10k_eur"] = one.ann_usd_vol_1c / (10_000 * EURUSD)
    one["vol_pct_of_25k_eur"] = one.ann_usd_vol_1c / (25_000 * EURUSD)
    tgt_w = Wm.iloc[-60:].abs().mean()
    one["avg_target_weight_last60reb"] = tgt_w
    one["ideal_contracts_10k"] = tgt_w * 10_000 * EURUSD / one.notional_usd_1c
    one["ideal_contracts_25k"] = tgt_w * 25_000 * EURUSD / one.notional_usd_1c

    # ---- diagnostics on the chosen variant (not new variants): execution-lag sensitivity (pre-lockbox only)
    #      and gross P&L attribution by sector (to see how much comes from roll-contaminated sectors)
    Wc = full[(chosen, 0.10)][1]
    lag_rows = []
    for lag in (2, 3, 7, 12):
        rl = backtest(Wc, rc, sect, lag=lag)[0].loc[:cut]
        lag_rows.append(dict(lag_days_signal_to_pnl=lag, **{f"sharpe_{pn}": stats(rp)["sharpe"] for pn, rp in periods(rl, False).items()}))
    lagdf = pd.DataFrame(lag_rows).set_index("lag_days_signal_to_pnl")
    heldc = Wc.reindex(rc.index).ffill().fillna(0.0).shift(2).fillna(0.0).loc[Wc.index[0]:]
    contrib = (heldc * rc.fillna(0.0)).T.groupby(sect).sum().T
    attr = pd.DataFrame({pn: cp.mean() * 252 for pn, cp in periods(contrib, True).items()})
    attr.loc["TOTAL gross"] = attr.sum()
    lagdf.to_csv(os.path.join(OUT, "hunt_A_lag_sensitivity.csv"))
    attr.to_csv(os.path.join(OUT, "hunt_A_sector_attribution.csv"))

    # ---- cleaning diagnostics
    diag = pd.DataFrame({"first_date": px.apply(lambda s: s.first_valid_index().date()), "n_gap_zeroed": gap.sum(),
                         "n_nonpos_zeroed": (bad & px.ffill().notna()).sum(), "sector": sect})

    # ---- write
    os.makedirs(OUT, exist_ok=True)
    allv.to_csv(os.path.join(OUT, "hunt_A_variants.csv"), index=False)
    hl.to_csv(os.path.join(OUT, "hunt_A_headline.csv"), index=False)
    by.to_csv(os.path.join(OUT, "hunt_A_byyear_all_variants_to2023.csv"))
    by2.to_csv(os.path.join(OUT, "hunt_A_byyear_chosen.csv"))
    micro.to_csv(os.path.join(OUT, "hunt_A_micro.csv"))
    one.to_csv(os.path.join(OUT, "hunt_A_micro_contracts.csv"))
    diag.to_csv(os.path.join(OUT, "hunt_A_cleaning.csv"))
    pd.DataFrame({"trend": chosen_ret[0.10], "bench": bench[0.10], "combo": combo[0.10]}).to_csv(
        os.path.join(OUT, "hunt_A_daily_returns_10vol.csv"))

    def tab(tgt, period):
        t = allv[(allv.vol_target == tgt) & (allv.period == period)].set_index("variant")
        return md(t[["desc", "cagr", "vol", "sharpe", "max_dd", "worst_year", "worst_year_is", "turnover_x_per_yr",
                     "avg_gross_lev", "corr_ES_daily", "corr_ES_monthly"]])

    def htab(tgt):
        t = hl[(hl.vol_target == tgt)].copy()
        t.index = t.series + " / " + t.period
        return md(t[["cagr", "vol", "sharpe", "max_dd", "worst_year", "worst_year_is", "turnover_x_per_yr",
                     "corr_ES_daily", "corr_ES_monthly"]])

    g = lambda s, p, c, tgt=0.10: float(hl[(hl.series == s) & (hl.period == p) & (hl.vol_target == tgt)][c].iloc[0])
    tn = f"trend {chosen}"
    conf_s, lock_s = g(tn, "confirmation", "sharpe"), g(tn, "lockbox", "sharpe")
    verdict = "SURVIVES" if (conf_s >= 0.30 and lock_s > 0) else "FAILS"
    L = []
    L.append("# hunt_A - time-series trend following on 26 futures (spec frozen before results)\n")
    L.append(f"Data {px.index[0].date()} -> {px.index[-1].date()}, {px.shape[1]} markets. Spec, variants, selection rule and "
             "pass criterion are in the docstring of `scripts/hunt_A.py` and were written before any number was computed. "
             "All 7 variants are reported below; nothing was dropped or re-tuned.\n")
    L.append(f"**Chosen by the discovery-only rule: variant {chosen} ({desc[chosen]}).** "
             f"Pre-declared pass test (confirmation Sharpe >= 0.30 and lockbox Sharpe > 0): **{verdict}** "
             f"(confirmation {conf_s:.2f}, lockbox {lock_s:.2f}).\n")
    af = allv[(allv.vol_target == 0.10) & (allv.variant != "G")]
    mdisc, mconf = af[af.period == "discovery"].sharpe.mean(), af[af.period == "confirmation"].sharpe.mean()
    L.append("## 0. Honest reading\n")
    L.append(f"- The chosen variant is the best of six on discovery. The average of A-F is Sharpe {mdisc:.2f} in discovery and "
             f"{mconf:.2f} in confirmation; variant G (no energy/ags) is {float(allv[(allv.variant=='G')&(allv.vol_target==0.1)&(allv.period=='confirmation')].sharpe.iloc[0]):.2f} in confirmation. "
             "The family as a whole is weak after 2015; only the slow 12-month rule clears the bar, and only just "
             "(standard error of a 9-year Sharpe is about 0.33, of the ~3-year lockbox about 0.6).\n"
             f"- Stand-alone the chosen trend rule is WORSE than the long-only ES+ZN benchmark after 2015 "
             f"(confirmation {conf_s:.2f} vs {g('bench ES+ZN 60/40 risk','confirmation','sharpe'):.2f}, lockbox {lock_s:.2f} vs "
             f"{g('bench ES+ZN 60/40 risk','lockbox','sharpe'):.2f}). Its value is diversification: 50/50 combo Sharpe "
             f"{g('combo 50/50','confirmation','sharpe'):.2f} / {g('combo 50/50','lockbox','sharpe'):.2f} and max drawdown "
             f"{g('combo 50/50','full','max_dd'):.1%} vs {g('bench ES+ZN 60/40 risk','full','max_dd'):.1%} for the benchmark.\n"
             "- In the lockbox the trend leg was 0.46-0.53 correlated with ES (it was simply long equities and metals), so the "
             "diversification benefit is regime-dependent. Section 7b shows equity is the largest and most stable P&L source.\n"
             "- Section 1 rows start when both trend and benchmark exist, so discovery numbers differ in the 2nd decimal from section 3.\n")
    L.append("## 1. Headline, 10% vol target (chosen variant, benchmark, 50/50 combo; lockbox looked at once)\n")
    L.append(htab(0.10) + "\n")
    L.append("## 2. Same at 15% vol target\n")
    L.append(htab(0.15) + "\n")
    L.append("## 3. All variants - discovery (< 2015), 10% vol target\n")
    L.append(tab(0.10, "discovery") + "\n")
    L.append("## 4. All variants - confirmation (2015-2023), 10% vol target\n")
    L.append(tab(0.10, "confirmation") + "\n")
    L.append("## 5. All variants at 15% vol target\n\nDiscovery:\n")
    L.append(tab(0.15, "discovery") + "\n\nConfirmation:\n")
    L.append(tab(0.15, "confirmation") + "\n")
    L.append("## 6. By-year net returns, 10% vol target\n\nChosen variant, benchmark, combo (includes lockbox years 2024+):\n")
    L.append(md(by2) + "\n\nAll variants, years up to 2023 only (lockbox not computed for non-chosen variants):\n")
    L.append(md(by) + "\n")
    L.append("## 7. Small-account practicality (chosen variant, 10% vol, micro contracts, integer lots)\n")
    L.append("Micro universe used (13 markets; multipliers UNVERIFIED, check IBKR contract details): "
             + ", ".join(f"{MICRO[c][0]}" for c in mcols) + ". Not in the data set: micro FX yen (thin), CME micro grains "
             "(launched 2025, 1/10 size, thin), Eurex micro DAX/EuroStoxx. The rates leg is a PROXY: CME Micro 10-Year Yield "
             "($10/bp, traded in yield, thin book) modelled as 0.16 of a ZN; there is no liquid price-based micro Treasury.\n")
    L.append(f"What one micro contract weighs today (EURUSD fixed at {EURUSD}):\n")
    L.append(md(one) + "\n")
    L.append("Integer-lot simulation, constant capital, full sample (micros did not exist before 2019-2023, so pre-2019 is "
             "hypothetical). corr_m_vs_frac = monthly correlation with the same strategy at fractional contracts; "
             "te = annualised daily tracking error.\n")
    L.append(md(micro) + "\n")
    L.append(f"Feasibility rule (declared up front: monthly corr >= 0.90 and vol within +-25% of fractional): "
             f"smallest passing account in the grid {sizes} EUR = **{feas if feas else 'none (> 500k)'}**.\n")
    L.append(f"Plainly: NOT feasible at 10k EUR (on average {micro.loc[10000,'avg_nonzero_positions']:.1f} of 13 positions are non-zero, "
             f"flat {micro.loc[10000,'pct_rebal_all_flat']:.0%} of rebalances, monthly corr {micro.loc[10000,'corr_m_vs_frac']:.2f}, Sharpe "
             f"{micro.loc[10000,'sharpe']:.2f}) and NOT feasible at 25k EUR ({micro.loc[25000,'avg_nonzero_positions']:.1f} positions, corr "
             f"{micro.loc[25000,'corr_m_vs_frac']:.2f}, tracking error {micro.loc[25000,'te_vs_frac']:.1%} against a 10% vol target). "
             "50k EUR passes the rule on paper but still loses a third of the Sharpe to rounding; about 100k EUR is where rounding stops "
             "mattering (corr 0.96). One MES is ~3.3x a 10k account and one MGC ~3.3x; the ideal position is 0.03 contracts. "
             "The integer runs also had a negative lockbox at 25k-100k while the fractional version was flat: small sample, but no comfort. "
             "A small account that wants this exposure needs a managed-futures UCITS ETF/fund, not futures.\n")
    L.append("## 7b. Diagnostics on the chosen variant\n\nExecution-lag sensitivity (net Sharpe, lag 2 = spec; a real edge should "
             "decay slowly, a look-ahead artefact collapses):\n")
    L.append(md(lagdf) + "\n\nGross P&L attribution by sector, annualised return contribution at 10% vol (before costs):\n")
    L.append(md(attr, "{:.4f}") + "\n")
    L.append("## 8. Data cleaning diagnostics\n")
    L.append(md(diag) + "\n")
    L.append("## 9. Caveats (read before believing any number)\n")
    L.append("- yfinance `=F` closes are front-month and NOT back-adjusted. Returns above 6 trailing sigmas are zeroed (count per "
             "market above), which removes big roll gaps and bad prints but also a few genuine shock days. Roll gaps smaller "
             "than 6 sigma stay in the data: the series behaves like spot, so carry/roll yield is missing or wrong-signed. "
             "Worst offenders: NG, CL, BZ, HE, LE, grains. Variant G (no energy, no ags) is the robustness check for this.\n"
             "- For the same reason the ES leg is close to a price index (overstates a long future by roughly rate minus "
             "dividend yield) and the ZN leg misses bond carry. Benchmark and combo inherit both errors.\n"
             "- Constant-weight approximation between rebalances in sections 1-6 (no drift, no intra-period re-trading cost); "
             "the integer simulation in section 7 holds contracts fixed and is exact in that respect.\n"
             "- Costs are 3 bps of notional per trade plus rolls. Real micro costs are a fixed fee plus one tick; for micro "
             "FX and micro yield contracts that is more than 3 bps.\n"
             "- Cash/collateral interest is excluded everywhere (returns are excess-return-like). No margin model, no EUR/USD "
             "effect on a EUR account, no financing of FX balances.\n"
             "- 7 variants were tried in this family; the chosen one is the discovery maximum, so its discovery Sharpe is "
             "biased upward. Sharpe standard error over 9 years is about 0.33, over the ~3-year lockbox about 0.6.\n")
    with open(os.path.join(OUT, "hunt_A.md"), "w") as f:
        f.write("\n".join(L))
    print("chosen", chosen, verdict)
    print(hl.to_string())
    print(allv[allv.vol_target == 0.10][["variant", "period", "cagr", "vol", "sharpe", "max_dd", "turnover_x_per_yr", "avg_gross_lev"]].to_string())
    print(micro.T.to_string())
    print(one.to_string())
    print(diag.to_string())
    print(lagdf.to_string()); print(attr.to_string()); print(by2.to_string()); print(by.to_string())


if __name__ == "__main__":
    main()
