"""hunt_C: leveraged index exposure with trend / volatility filter and levered risk parity.

SPEC FROZEN BEFORE ANY RESULT WAS COMPUTED (see results/hunt_C.md for the prose version).

Data: data/cache_fut/closes.csv = Yahoo front-month continuous futures, NOT back-adjusted.
  => ES/NQ series ~ price index (no dividends), GC ~ spot gold, ZN ~ clean price of a 7-10y note
     (roll gaps remove the carry).  They are NOT true excess returns, so funded total returns are
     rebuilt with stated assumptions:
        ES_TR = r + 1.5%/yr net dividends      NQ_TR = r + 0.6%/yr net dividends
        ZN_TR = r + assumed 10y yield          GC_TR = r
  Short-rate proxy (rf): 2000-08 3%, 2009-15 0.2%, 2016-19 1.5%, 2020-21 0.1%, 2022+ 4.5%.
  10y yield proxy:       2000-08 4.5%, 2009-15 2.6%, 2016-19 2.3%, 2020-21 1.1%, 2022+ 4.1%.
Products: 1x ETF = TR - 0.10% TER.  Lx daily-reset ETP = L*TR - (L-1)*(rf+0.5%) - 0.60% TER.
  Cash = rf - 0.10%.  Trading cost 5 bps of capital traded (both legs counted).
Timing: signal at close t, executed at close t+1, earns from t+2.
Periods: discovery 2001-07-02..2009-12-31, confirmation 2010..2023, lockbox 2024-01-01.. (looked at
  once, only for the two variants picked by the mechanical rule below + 1x benchmarks).
Variants (8) + 6 buy&hold benchmarks, ALL reported:
  B1-B6  buy&hold ES 1x/2x/3x, NQ 1x/2x/3x
  V1 NQ 2x when close > SMA200 else cash (daily check)
  V2 NQ 3x when close > SMA200 else cash (daily check)
  V3 NQ 3x when month-end close > 10-month SMA else cash (monthly check)
  V4 ES vol target 15% (20d realised vol, lev cap 3x, weekly rebalance, 1x/3x mix)
  V5 NQ vol target 20% (same mechanics)
  V6 Risk parity ES+ZN+GC: inverse 60d vol, scaled to 12% ex-ante vol (60d cov), gross cap 3x, monthly
  V7 V6 + trend filter: an asset's sleeve goes to cash while its close < SMA200 (not redistributed)
  V8 Combo: 50% capital in NQ 3x-when-above-SMA200 (else cash) + 25% gold 1x + 25% ZN(7-10y) 1x, monthly rebalance
Selection rule (uses discovery + confirmation only):
  best risk-adjusted  = highest confirmation Sharpe among V1-V8 with discovery Sharpe > 0
  highest CAGR        = highest confirmation CAGR among all 14 with max DD over 2001-07..2023 > -40%
"""
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results"
START, DISC_END, CONF_END = "2001-07-02", "2009-12-31", "2023-12-31"
SPREAD, TER_L, TER_1, COST = 0.005, 0.006, 0.001, 0.0005
DIV = {"ES": 0.015, "NQ": 0.006, "ZN": 0.0, "GC": 0.0}


def regime(idx, table):
    s = pd.Series(index=idx, dtype=float)
    for (a, b), v in table.items():
        s[(idx.year >= a) & (idx.year <= b)] = v
    return s


def load():
    px = pd.read_csv(ROOT / "data/cache_fut/closes.csv", index_col=0, parse_dates=True)
    px = px[["ES=F", "NQ=F", "ZN=F", "GC=F", "6E=F"]].rename(columns=lambda c: c.replace("=F", ""))
    core = px[["ES", "NQ", "ZN", "GC"]].dropna(how="any")  # common trading days only
    eur = px["6E"].reindex(core.index).ffill()
    rf = regime(core.index, {(2000, 2008): .03, (2009, 2015): .002, (2016, 2019): .015, (2020, 2021): .001, (2022, 2100): .045})
    y10 = regime(core.index, {(2000, 2008): .045, (2009, 2015): .026, (2016, 2019): .023, (2020, 2021): .011, (2022, 2100): .041})
    r = core.pct_change()
    tr = pd.DataFrame({k: r[k] + DIV[k] / 252 for k in r})
    tr["ZN"] = r["ZN"] + y10 / 252
    return core, eur, rf, r, tr


def instruments(tr, rf):
    ins = {}
    for k in tr:
        ins[k + "1"] = tr[k] - TER_1 / 252
        for L in (2, 3):
            ins[f"{k}{L}"] = L * tr[k] - (L - 1) * (rf + SPREAD) / 252 - TER_L / 252
    return pd.DataFrame(ins)


def simulate(ins, rf, target, flag):
    """target: capital weights per instrument decided at close t; flag[t]=True -> trade at close t+1."""
    cols = list(ins.columns)
    X = ins.fillna(0).values
    T = target.reindex(columns=cols).fillna(0).values
    F = flag.values
    cash = (rf.values - 0.001) / 252
    n = len(X)
    LV = np.array([int(c[-1]) for c in cols], float)  # product leverage -> gross index exposure
    h = np.zeros(len(cols))
    ret = np.zeros(n); cost = np.zeros(n); ntr = np.zeros(n); expo = np.zeros(n)
    for d in range(n):
        r = h @ X[d] + (1 - h.sum()) * cash[d]
        h = h * (1 + X[d]) / (1 + r)
        if d >= 1 and F[d - 1]:
            new = T[d - 1]
            traded = np.abs(new - h).sum()
            if traded > 1e-9:
                c = COST * traded
                r -= c; cost[d] = c; ntr[d] = traded
                h = new.copy()
        ret[d] = r
        expo[d] = h @ LV
    idx = ins.index
    return pd.Series(ret, idx), pd.Series(cost, idx), pd.Series(ntr, idx), pd.Series(expo, idx)


def mix13(lev, asset, idx):
    """capital weights of 1x/3x products delivering leverage `lev` (0..3) on one asset."""
    lev = lev.clip(0, 3)
    w3 = ((lev - 1) / 2).clip(lower=0)
    w1 = np.where(lev >= 1, 1 - w3, lev)
    return pd.DataFrame({asset + "1": w1, asset + "3": w3}, index=idx)


def build_targets(px, r, ins):
    idx = px.index
    true = pd.Series(True, idx)
    month_end = pd.Series(idx.to_period("M"), idx).ne(pd.Series(idx.to_period("M"), idx).shift(-1))
    week_end = pd.Series(idx.to_period("W"), idx).ne(pd.Series(idx.to_period("W"), idx).shift(-1))
    sma = px.rolling(200).mean()
    up = (px > sma) & sma.notna()
    T, Fl, sig = {}, {}, {}
    for k in ("ES", "NQ"):
        for L in (1, 2, 3):
            t = pd.DataFrame(0.0, idx, ins.columns); t[f"{k}{L}"] = 1.0
            f = pd.Series(False, idx); f.iloc[0] = True
            T[f"B_{k}{L}x_hold"], Fl[f"B_{k}{L}x_hold"] = t, f
    for name, L in (("V1_NQ2x_sma200", 2), ("V2_NQ3x_sma200", 3)):
        t = pd.DataFrame(0.0, idx, ins.columns); t[f"NQ{L}"] = up["NQ"].astype(float)
        T[name], Fl[name], sig[name] = t, up["NQ"].ne(up["NQ"].shift()), up["NQ"]
    # V3 10-month SMA on month-end closes, held through the month
    m = px["NQ"][month_end]
    s10 = (m > m.rolling(10).mean()) & m.rolling(10).mean().notna()
    s10d = s10.reindex(idx).ffill().fillna(False).astype(bool)
    t = pd.DataFrame(0.0, idx, ins.columns); t["NQ3"] = s10d.astype(float)
    T["V3_NQ3x_10m"], Fl["V3_NQ3x_10m"], sig["V3_NQ3x_10m"] = t, s10d.ne(s10d.shift()), s10d
    # V4/V5 vol targeting
    for name, k, tgt in (("V4_ES_voltgt15", "ES", .15), ("V5_NQ_voltgt20", "NQ", .20)):
        vol = r[k].rolling(20).std() * np.sqrt(252)
        lev = (tgt / vol).clip(upper=3).fillna(0)
        T[name], Fl[name] = mix13(lev, k, idx).reindex(columns=ins.columns).fillna(0), week_end
    # V6/V7 risk parity ES+ZN+GC
    A = ["ES", "ZN", "GC"]
    vol = r[A].rolling(60).std() * np.sqrt(252)
    iv = (1 / vol).div((1 / vol).sum(axis=1), axis=0)
    cov = r[A].rolling(60).cov() * 252
    pv = pd.Series(np.nan, idx)
    for d in idx[60:]:
        w = iv.loc[d].values
        if np.isfinite(w).all():
            pv[d] = np.sqrt(w @ cov.loc[d].values @ w)
    scale = (0.12 / pv)
    e = iv.mul(scale, axis=0)
    e = e.mul((3 / e.sum(axis=1)).clip(upper=1), axis=0).fillna(0)

    def to_caps(e):
        g = e.sum(axis=1)
        alpha = ((1 - 1 / g.where(g > 1)) * 1.5).clip(0, 1).fillna(0)
        t = pd.DataFrame(0.0, idx, ins.columns)
        for k in A:
            t[k + "1"] = e[k] * (1 - alpha); t[k + "3"] = e[k] * alpha / 3
        return t
    T["V6_RP_ES_ZN_GC_12"], Fl["V6_RP_ES_ZN_GC_12"] = to_caps(e), month_end
    e_tr = e.where(month_end).ffill().fillna(0) * up[A]  # monthly weights, daily trend gate
    chg = up[A].ne(up[A].shift()).any(axis=1)
    T["V7_RP_trend_12"], Fl["V7_RP_trend_12"] = to_caps(e_tr), month_end | chg
    # V8 combo
    t = pd.DataFrame(0.0, idx, ins.columns)
    t["NQ3"] = 0.5 * up["NQ"]; t["GC1"] = 0.25; t["ZN1"] = 0.25
    T["V8_combo_NQ3xtrend_GC_ZN"], Fl["V8_combo_NQ3xtrend_GC_ZN"], sig["V8_combo_NQ3xtrend_GC_ZN"] = t, month_end | up["NQ"].ne(up["NQ"].shift()), up["NQ"]
    return T, Fl, sig


def stats(ret, rf, a, b):
    x = ret[a:b]; f = rf[a:b] / 252
    if len(x) < 20:
        return {}
    eq = (1 + x).cumprod()
    yrs = len(x) / 252
    dd = eq / eq.cummax().clip(lower=1) - 1
    under = (dd < 0).astype(int)
    run = under.groupby((under == 0).cumsum()).cumsum().max()
    by = (1 + x).groupby(x.index.year).prod() - 1
    return {"CAGR": eq.iloc[-1] ** (1 / yrs) - 1, "vol": x.std() * np.sqrt(252),
            "Sharpe": (x - f).mean() / x.std() * np.sqrt(252), "maxDD": dd.min(),
            "worst_year": by.min(), "worst_year_id": int(by.idxmin()), "best_year": by.max(),
            "longest_underwater_days": int(run)}


def whipsaw(sig, px, L):
    """out-periods re-entered at a higher price than the exit: cost in index % times leverage."""
    s = sig.astype(int)
    ex = px.shift(-1)  # execution at next close
    chg = s.diff().fillna(0)
    exits = ex[chg == -1]; entries = ex[chg == 1]
    tot = 0.0; n = 0
    for d, p in exits.items():
        nxt = entries[entries.index > d]
        if len(nxt) and nxt.iloc[0] > p:
            tot += L * (nxt.iloc[0] / p - 1); n += 1
    return n, tot


def bootstrap(x, n_paths=20000, horizon=756, block=63, seed=7):
    rng = np.random.default_rng(seed)
    v = x.values; n = len(v)
    nb = horizon // block
    starts = rng.integers(0, n, size=(n_paths, nb))
    ix = (starts[:, :, None] + np.arange(block)[None, None, :]) % n
    p = v[ix.reshape(n_paths, -1)]
    eq = np.cumprod(1 + p, axis=1)
    y1 = eq[:, 251] - 1
    yy = np.stack([eq[:, 251] - 1, eq[:, 503] / eq[:, 251] - 1, eq[:, 755] / eq[:, 503] - 1], 1)
    dd = (eq / np.maximum(np.maximum.accumulate(eq, axis=1), 1) - 1).min(axis=1)
    return {"P(year>=+50%)": (y1 >= .5).mean(), "P(any of 3 yrs>=+50%)": (yy >= .5).any(1).mean(),
            "P(year<=-20%)": (y1 <= -.2).mean(), "P(DD<-40% in 3y)": (dd < -.4).mean(),
            "median 3y CAGR": np.median(eq[:, -1]) ** (1 / 3) - 1, "5th pct 3y total": np.percentile(eq[:, -1], 5) - 1}


def to_md(d, floatfmt=None):
    d = d.copy()
    if isinstance(d.index, pd.MultiIndex):
        d.index = [" / ".join(map(str, t)) for t in d.index]
    def cell(v):
        if isinstance(v, (float, np.floating)):
            return "" if pd.isna(v) else f"{v:.3f}"
        return str(v)
    head = "| | " + " | ".join(map(str, d.columns)) + " |"
    sep = "|---|" + "---:|" * len(d.columns)
    body = ["| " + str(i) + " | " + " | ".join(cell(v) for v in row) + " |" for i, row in zip(d.index, d.values)]
    return "\n".join([head, sep] + body)


def fmt(df, pct):
    d = df.copy()
    for c in d.columns:
        if c in pct:
            d[c] = d[c].map(lambda v: "" if pd.isna(v) else f"{v*100:.1f}%")
        elif d[c].dtype == float:
            d[c] = d[c].map(lambda v: "" if pd.isna(v) else f"{v:.2f}")
    return to_md(d)


VERDICT = """## Reading of the results (written after the run; numbers are in the tables above)

- **Leverage does not create Sharpe, it only scales it.** Buy&hold 1x/2x/3x have the same Sharpe; 2x/3x buy&hold lost 85-98% in 2001-09 and 60-82% in 2022. Not usable.
- **SMA200 / 10-month filter on 3x NQ**: cuts the drawdown versus 3x buy&hold but still -57% to -70% (the 2020 crash was faster than the filter: -57% in five weeks), and its confirmation Sharpe (0.69-0.71) is BELOW plain 1x NQ (0.84). Fails the -40% constraint. Whipsaws are frequent (about 2.6 losing round trips per year).
- **V5 NQ vol-target 20% (rule winner on both criteria)**: confirmation Sharpe 0.87 vs 0.84 for 1x NQ buy&hold - the difference is far inside the noise (standard error of a 14-year Sharpe is about 0.27). Its return is Nasdaq beta at 1.2-1.4x average exposure with a volatility brake. Discovery was poor (CAGR 3.6%, Sharpe 0.15) and its pre-lockbox max DD of -39.8% sits right on the -40% line; in EUR terms (unhedged) discovery was negative with a -46% drawdown.
- **V8 combo (runner-up)** and **V6 risk parity** are the only variants with a decent Sharpe in BOTH discovery and confirmation (pre-lockbox 0.67 each vs 0.61 for V5). V6 is hurt by 2022 (stocks and bonds fell together, levered).
- **Nothing here delivers +50%/yr reliably**: bootstrap probability of a +50% year is roughly 9-14% for the top two, with a 2-11% chance of a drawdown worse than -40% inside three years (higher if the next decade looks like 2001-09 instead of 2010-23).
- Lockbox (2024-01..2026-11): V5 19.6% CAGR / Sharpe 0.70 / DD -19%; V8 18.3% / 0.58 / -30%; 1x ES 17.0% / 0.78; 1x NQ 17.4% / 0.63. Neither leveraged spec clearly beat a plain 1x index ETF on a risk-adjusted basis out of sample.

## Implementation vehicles (EU retail, IBKR)

- Micro futures are too coarse for 5-20k EUR accounts: one MNQ is about 2 x 26,765 = 53k USD notional, one MES about 5 x 7,300 = 36k USD. Use UCITS ETFs/ETPs.
- V5: blend of a 1x Nasdaq-100 UCITS ETF (e.g. iShares CSNDX/SXRV, Invesco EQQQ) and a 3x daily ETP (WisdomTree NASDAQ 100 3x Daily Leveraged, QQQ3) so that 1*w1 + 3*w3 = min(3, 20% / 20-day realised vol); leverage below 1 = part in a EUR overnight-rate ETF (e.g. Xtrackers XEON). Recompute on the last close of each week, trade the next close.
- V8: 50% QQQ3 while the Nasdaq-100 closes above its 200-day SMA (else XEON), 25% physical gold ETC (e.g. iShares IGLN, Invesco SGLD), 25% 7-10y US Treasury UCITS ETF (e.g. iShares IBTM). Rebalance to 50/25/25 monthly and on each trend switch.
- V6/V7: 3x ETPs exist for the legs (WisdomTree 3USL S&P 500, 3TYL US 10Y Treasuries, 3GOL gold) but small-account lot sizes and ETP spreads make the monthly rebalance noisy.

## Caveats

- Data are unadjusted front-month futures (ES 1469.5 on 2000-09-21 = actual contract price). Dividends (ES 1.5%, NQ 0.6%), the 10y yield add-back for ZN and the short-rate path are flat regime assumptions, not series. A 1%/yr error in financing moves a 3x product by about 2%/yr.
- Roll artefacts: quarterly roll gaps in ES/NQ are small and are the reason the series is treated as a price index; ZB has a +10.4% roll artefact on 2015-03-23 (ZB is not used); NQ +16.7% on 2001-01-03 is the real Fed surprise cut and is before the sample start.
- The sample starts 2001-07 (200-day warm-up), so it misses most of the dot-com crash: 1x NQ lost 74% from 2000-09 to 2002-12 and a 3x product was wiped out.
- USD exposure is unhedged; see the EUR table. Real ETPs add swap spreads, wider bid/ask in stress, intraday resets/termination clauses after extreme one-day moves, and taxes on every switch - none modelled beyond 0.5% financing spread, 0.6% TER and 5 bps per trade.
- 14 specs were looked at; the confirmation winner beats 1x NQ by 0.03 Sharpe. Treat it as 'leveraged Nasdaq beta with a brake', not as a discovered edge. The runner-up tie-break was added after the first run (disclosed above) and its lockbox figure is a second look.
- V7's cost drag (1.1%/yr) is inflated by the 1x/3x product re-mix on every trend flip; a smarter execution would trade less.
"""


def main():
    px, eur, rf, r, tr = load()
    ins = instruments(tr, rf)
    T, Fl, sig = build_targets(px, r, ins)
    res = {}
    for k in T:
        res[k] = simulate(ins, rf, T[k], Fl[k])
    rets = pd.DataFrame({k: v[0] for k, v in res.items()}).loc[START:]
    pre = rets[:CONF_END]
    # --- stats: discovery / confirmation for everything
    rows = []
    for k in rets:
        for per, a, b in (("discovery", START, DISC_END), ("confirmation", "2010-01-01", CONF_END), ("pre-lockbox", START, CONF_END)):
            s = stats(rets[k], rf, a, b); s.update(variant=k, period=per)
            c, n, e = res[k][1][a:b], res[k][2][a:b], res[k][3][a:b]
            yrs = len(c) / 252
            s["trades"] = int((n > 0).sum()); s["turnover_x_per_yr"] = n.sum() / yrs
            s["cost_drag_per_yr"] = c.sum() / yrs; s["avg_gross_exposure"] = e.mean(); s["max_gross_exposure"] = e.max()
            if k in sig:
                L = 2 if "2x" in k else 3
                sw = sig[k][a:b].astype(int).diff().abs().sum()
                wn, wc = whipsaw(sig[k][a:b], px["NQ"][a:b], L * (0.5 if "combo" in k else 1))
                s["switches"] = int(sw); s["whipsaws"] = wn; s["whipsaw_cost_per_yr"] = wc / yrs
                s["time_in_market"] = sig[k][a:b].mean()
            rows.append(s)
    st = pd.DataFrame(rows).set_index(["variant", "period"])
    # --- mechanical selection (no lockbox data touched)
    conf = st.xs("confirmation", level="period"); disc = st.xs("discovery", level="period"); prel = st.xs("pre-lockbox", level="period")
    vs = [k for k in rets if k.startswith("V")]
    best_sharpe = conf.loc[[k for k in vs if disc.loc[k, "Sharpe"] > 0], "Sharpe"].idxmax()
    best_cagr = conf.loc[prel.index[prel["maxDD"] > -0.40], "CAGR"].idxmax()
    chosen = list(dict.fromkeys([best_sharpe, best_cagr]))
    runner_up = None
    if len(chosen) == 1:
        # TIE-BREAK ADDED AFTER THE FIRST RUN (both rules picked the same variant; the task asks for a top 2).
        # Written before any lockbox number of the runner-up was computed: runner-up = next-best confirmation
        # Sharpe among V1-V8 with discovery Sharpe > 0.  This is a second lockbox look and is flagged as such.
        runner_up = conf.loc[[k for k in vs if disc.loc[k, "Sharpe"] > 0 and k != best_sharpe], "Sharpe"].idxmax()
        chosen.append(runner_up)
    # --- lockbox: chosen + 1x benchmarks only
    lock_keys = chosen + ["B_ES1x_hold", "B_NQ1x_hold"]
    lrows = []
    for k in lock_keys:
        s = stats(rets[k], rf, "2024-01-01", None); s.update(variant=k, period="lockbox")
        c = res[k][1]["2024-01-01":]; s["cost_drag_per_yr"] = c.sum() / (len(c) / 252); s["trades"] = int((res[k][2]["2024-01-01":] > 0).sum())
        if k in sig:
            s["switches"] = int(sig[k]["2024-01-01":].astype(int).diff().abs().sum())
        lrows.append(s)
    lock = pd.DataFrame(lrows).set_index(["variant", "period"])
    full = pd.concat([st, lock]).sort_index()
    full.to_csv(OUT / "hunt_C_stats.csv")
    # --- by-year (pre-lockbox all variants; lockbox years only for lock_keys)
    by = (1 + pre).groupby(pre.index.year).prod() - 1
    lk = rets.loc["2024-01-01":, lock_keys]
    by = pd.concat([by, (1 + lk).groupby(lk.index.year).prod() - 1])
    by.to_csv(OUT / "hunt_C_by_year.csv")
    # --- stress
    wins = {"2001-07..2002-12 (dotcom tail)": (START, "2002-12-31"), "2008": ("2008-01-01", "2008-12-31"),
            "2007-10-09..2009-03-09 (GFC)": ("2007-10-09", "2009-03-09"), "2020-02-19..2020-03-23 (covid)": ("2020-02-19", "2020-03-23"),
            "2022": ("2022-01-01", "2022-12-31")}
    srows = {}
    for w, (a, b) in wins.items():
        x = pre[a:b]; eq = (1 + x).cumprod()
        srows[w + " ret"] = eq.iloc[-1] - 1
        srows[w + " maxDD"] = (eq / eq.cummax().clip(lower=1) - 1).min()
    stress = pd.DataFrame(srows).T
    stress.to_csv(OUT / "hunt_C_stress.csv")
    # B&H from the true data start for the 2000-2002 view
    early = pd.DataFrame({k: res[k][0] for k in rets if k.startswith("B_")})[:"2002-12-31"]
    early_ret = (1 + early).prod() - 1
    # --- bootstrap for chosen
    brows = {}
    for k in chosen:
        brows[(k, "confirmation 2010-23")] = bootstrap(rets[k]["2010-01-01":CONF_END])
        brows[(k, "all pre-lockbox 2001-23")] = bootstrap(pre[k])
        yr = by.loc[2010:2023, k]
        brows[(k, "confirmation 2010-23")]["calendar yrs >= +50%"] = f"{int((yr >= .5).sum())}/{len(yr)}"
        yr = by.loc[:2023, k]
        brows[(k, "all pre-lockbox 2001-23")]["calendar yrs >= +50%"] = f"{int((yr >= .5).sum())}/{len(yr)}"
    boot = pd.DataFrame(brows).T
    boot.to_csv(OUT / "hunt_C_bootstrap.csv")
    # --- EUR view (unhedged USD product seen from a EUR account), chosen only, pre-lockbox
    fx = (eur.shift(1) / eur).loc[START:CONF_END].fillna(1)
    erows = {}
    for k in chosen:
        xe = (1 + pre[k]) * fx - 1
        for per, a, b in (("discovery", START, DISC_END), ("confirmation", "2010-01-01", CONF_END)):
            s = stats(xe, rf, a, b)
            erows[(k, per)] = {c: s[c] for c in ("CAGR", "vol", "maxDD", "worst_year")}
    eurv = pd.DataFrame(erows).T
    # --- report
    pct = ["CAGR", "vol", "maxDD", "worst_year", "best_year", "cost_drag_per_yr", "whipsaw_cost_per_yr", "time_in_market"]
    show = ["CAGR", "vol", "Sharpe", "maxDD", "worst_year", "worst_year_id", "longest_underwater_days", "trades", "switches", "whipsaws", "cost_drag_per_yr", "whipsaw_cost_per_yr", "time_in_market", "avg_gross_exposure", "max_gross_exposure"]
    md = [f"# hunt_C - leveraged index exposure with trend / vol filter\n",
          "Spec, assumptions and selection rule were frozen in the docstring of `scripts/hunt_C.py` before computing. 8 variants + 6 buy&hold benchmarks, all reported.\n",
          "## Assumptions\n" + "\n".join("    " + l for l in __doc__.strip().splitlines()[2:]) + "\n",
          f"## Mechanical selection (discovery+confirmation only)\n- best risk-adjusted: **{best_sharpe}**\n- highest CAGR with pre-lockbox max DD > -40%: **{best_cagr}**\n- runner-up (tie-break added after first run because both rules picked the same variant; second lockbox look): **{runner_up}**\n",
          "Column notes: `switches` = trend-state changes; `trades` = days with any trade; `cost_drag_per_yr` = 5 bps x capital traded; `whipsaws` = exits re-entered at a HIGHER price; `whipsaw_cost_per_yr` = gross sum of leverage x (re-entry/exit - 1) over those losing round trips (not netted against exits that saved money); `avg/max_gross_exposure` = index exposure as a multiple of equity.\n"]
    for per in ("discovery", "confirmation", "pre-lockbox"):
        d = st.xs(per, level="period")[show].copy()
        for c in ("worst_year_id", "longest_underwater_days", "trades"):
            d[c] = d[c].astype(int).astype(str)
        for c in ("switches", "whipsaws"):
            d[c] = d[c].map(lambda v: "" if pd.isna(v) else str(int(v)))
        md.append(f"## {per}\n" + fmt(d, pct) + "\n")
    d = lock.reset_index(level="period", drop=True)[["CAGR", "vol", "Sharpe", "maxDD", "worst_year", "longest_underwater_days", "trades", "cost_drag_per_yr"]]
    d["longest_underwater_days"] = d["longest_underwater_days"].astype(int).astype(str); d["trades"] = d["trades"].astype(int).astype(str)
    md.append(f"## lockbox 2024-01-01..{rets.index[-1].date()} (chosen variants + 1x benchmarks only, looked at once)\n" + fmt(d, pct) + "\n")
    md.append("## Stress windows (return and max drawdown inside the window)\n" + fmt(stress.T, list(stress.index)) + "\n")
    md.append("Buy&hold from the true data start 2000-09-18 to 2002-12-31 (strategies need 200d warm-up so they start 2001-07): "
              + ", ".join(f"{k} {v*100:.0f}%" for k, v in early_ret.items()) + "\n")
    md.append("## Block bootstrap (63-day circular blocks of daily returns, 20k paths of 3 years)\n" + to_md(boot) + "\n")
    md.append("## EUR-account view of the chosen variants (unhedged USD exposure converted with 6E=F)\n" + fmt(eurv, ["CAGR", "vol", "maxDD", "worst_year"]) + "\n")
    md.append("## By-year returns (lockbox years only for the chosen variants + 1x benchmarks)\n" + fmt(by, list(by.columns)) + "\n")
    md.append(VERDICT)
    (OUT / "hunt_C.md").write_text("\n".join(md))
    print("\n".join(md))


if __name__ == "__main__":
    main()
