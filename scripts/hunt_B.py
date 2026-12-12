#!/usr/bin/env python3
"""hunt_B: cross-sectional US equity factors, long-only, concentrated (20 names), monthly rebalance.

SPEC (frozen before any result was computed; 8 variants, all reported)
---------------------------------------------------------------------
Data      : data/edgar_pilot/daily/b_*.csv.gz (Alpaca SIP daily bars, adjustment=all, 2018-10-15..2026-12-04).
            The universe was built from tickers CURRENTLY listed on NYSE/Nasdaq/NYSE American (SEC submissions "tickers" field);
            delisted / acquired / bankrupt companies are ABSENT -> survivorship bias (quantified in the report, not removable).
Universe  : at each month-end close t: >=245 valid closes in the last 252 sessions, close at t and t-252 present,
            median 60-session dollar volume >= $50M, month-end close >= $10. SPY excluded.
            DEVIATION FROM SPEC (made before seeing any result): the spec wanted the RAW (unadjusted) close for the $10 filter;
            the raw monthly fetch stalled >6 min under the shared Alpaca rate limit, so FETCH_RAW=False and the ADJUSTED close is
            used. Adjusted prices leak future splits/dividends (a later splitter looks cheaper in the past -> excluded early: this
            biases AGAINST past winners; a later reverse-splitter looks dearer -> kept). The filter removes only 3-49 names/month.
Timing    : signal at close of last session of month (t); trade at close t+1; new weights earn from t+2.
Portfolio : top 20 by signal, equal weight at rebalance, drift in between, fully invested, no buffer rule.
Costs     : 5 bps commission/impact + 2 bps half-spread = 7 bps per side on traded notional (stress: 20 bps per side,
            which is what a $0.35-$1 minimum ticket costs on a ~$500 line of a 10k account).
Variants  : V1 MOM12_1  c[t-21]/c[t-252]-1
            V2 MOM6_1   c[t-21]/c[t-126]-1
            V3 LOWVOL   lowest 252d std of daily returns
            V4 HI52     c[t]/max(c[t-251..t])
            V5 REV1W    lowest 5-session return (held one month)
            V6 MOM_LV   mean of cross-sectional pct-ranks of MOM12_1 and -vol252
            V7 MOM12_1_L200  V1 restricted to the 200 most liquid names (size proxy = median $ volume)
            V8 MOM_LV_L200   V6 restricted to the 200 most liquid names
Periods   : discovery 2019-11-01..2022-06-30, confirmation 2022-07-01..2025-05-31, lockbox 2025-06-01..2026-12-04.
Selection : variant with the highest min(t_alpha_discovery, t_alpha_confirmation); alpha = net-of-cost daily OLS intercept vs SPY,
            Newey-West (5 lags) t. The lockbox is computed ONLY for that variant and only with --lockbox.
Benchmarks: SPY; equal-weight eligible universe (same mechanics, gross); ETFs RSP/IWM/QQQ/MTUM/USMV for tilt regressions.
No orders are placed. Credentials are read through nes.load_creds() and never printed.
"""
import argparse
import sys
import urllib.parse
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
ROOT = Path(__file__).resolve().parents[1]
DAILY = ROOT / "data" / "edgar_pilot" / "daily"
CACHE = ROOT / "data" / "hunt_B"
RES = ROOT / "results"
N = 20
COST = 7e-4
COST_STRESS = 20e-4
FETCH_RAW = False  # raw monthly fetch stalled under the shared rate limit (>6 min); see caveat in the report
PERIODS = {"discovery": ("2019-11-01", "2022-06-30"), "confirmation": ("2022-07-01", "2025-05-31"),
           "lockbox": ("2025-06-01", "2026-12-31")}
ETFS = ["RSP", "IWM", "QQQ", "MTUM", "USMV"]
VARIANTS = ["MOM12_1", "MOM6_1", "LOWVOL", "HI52", "REV1W", "MOM_LV", "MOM12_1_L200", "MOM_LV_L200"]


def nes_mod():
    import edgar_event_study as ees
    nes = ees.nes
    nes.LIM = nes.Limiter(20)  # shared limit with other agents: stay <= 30/min
    return nes


def fetch_bars(nes, syms, timeframe, adjustment, start="2018-10-15T00:00:00Z"):
    q = {"symbols": ",".join(syms), "timeframe": timeframe, "start": start, "limit": 10000, "adjustment": adjustment, "feed": "sip"}
    rows, token = [], None
    while True:
        qq = dict(q, **({"page_token": token} if token else {}))
        d = nes.get_json("https://data.alpaca.markets/v2/stocks/bars?" + urllib.parse.urlencode(qq))
        for s, bs in (d.get("bars") or {}).items():
            rows += [(s, x["t"][:10], x["c"]) for x in bs]
        token = d.get("next_page_token")
        if not token:
            return rows


def load_panel():
    p = CACHE / "panel.pkl"
    if p.exists():
        return pd.read_pickle(p)
    df = pd.concat([pd.read_csv(f) for f in sorted(DAILY.glob("b_*.csv.gz"))], ignore_index=True)
    df["d"] = df["t"].str[:10]
    df = df.drop_duplicates(["sym", "d"])
    c = df.pivot(index="d", columns="sym", values="c").sort_index()
    v = df.pivot(index="d", columns="sym", values="v").sort_index()
    c.index = pd.to_datetime(c.index)
    v.index = c.index
    out = {"c": c.astype("float32").astype("float64"), "dv": (c * v)}
    pd.to_pickle(out, p)
    return out


def load_etfs():
    p = CACHE / "etf_daily.csv"
    if not p.exists():
        nes = nes_mod()
        pd.DataFrame(fetch_bars(nes, ETFS, "1Day", "all"), columns=["sym", "d", "c"]).to_csv(p, index=False)
    e = pd.read_csv(p).pivot(index="d", columns="sym", values="c")
    e.index = pd.to_datetime(e.index)
    return e


def load_raw_monthly(syms):
    """Raw (unadjusted) month-end closes, keyed by YYYY-MM. Cached."""
    p = CACHE / "raw_monthly.csv.gz"
    have = pd.read_csv(p) if p.exists() else pd.DataFrame(columns=["sym", "d", "c"])
    todo = sorted(set(syms) - set(have["sym"]))
    if not FETCH_RAW:
        todo = []
        if not len(have):
            return pd.DataFrame()
    if todo:
        nes = nes_mod()
        rows = []
        for i in range(0, len(todo), 90):
            rows += fetch_bars(nes, todo[i:i + 90], "1Month", "raw")
            print(f"raw monthly {i + 90}/{len(todo)}", flush=True)
        have = pd.concat([have, pd.DataFrame(rows, columns=["sym", "d", "c"])], ignore_index=True)
        have.to_csv(p, index=False, compression="gzip")
    have["ym"] = have["d"].str[:7]
    return have.drop_duplicates(["sym", "ym"]).pivot(index="ym", columns="sym", values="c")


def nw_ols(y, X, lags=5):
    X = np.column_stack([np.ones(len(y)), X])
    b = np.linalg.lstsq(X, y, rcond=None)[0]
    u = y - X @ b
    xu = X * u[:, None]
    S = xu.T @ xu
    for l in range(1, lags + 1):
        g = xu[l:].T @ xu[:-l]
        S += (1 - l / (lags + 1)) * (g + g.T)
    XXi = np.linalg.inv(X.T @ X)
    V = XXi @ S @ XXi
    return b, b / np.sqrt(np.diag(V))


def perf(r):
    n = len(r)
    eq = np.cumprod(1 + r)
    cagr = eq[-1] ** (252 / n) - 1
    vol = r.std(ddof=1) * np.sqrt(252)
    dd = (eq / np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:] - 1).min()
    dd = min(dd, (eq / np.maximum.accumulate(eq) - 1).min(), eq.min() - 1 if eq.min() < 1 else 0)
    return cagr, vol, (r.mean() * 252) / vol if vol > 0 else np.nan, dd


def backtest(R, sig_pos, targets, cost):
    """R: ndarray days x syms daily returns. targets[k]: weight vector decided at close sig_pos[k], traded at close sig_pos[k]+1."""
    T, M = R.shape
    w = np.zeros(M)
    out = np.zeros(T)
    to = {}
    trade = {p + 1: k for k, p in enumerate(sig_pos) if p + 1 < T}
    for d in range(T):
        pr = float(w @ R[d])
        s = w.sum()
        if s > 0:
            w = w * (1 + R[d]) / (1 + pr)
        if d in trade:
            tgt = targets[trade[d]]
            turn = np.abs(tgt - w).sum()
            pr = (1 + pr) * (1 - turn * cost) - 1
            to[d] = turn / 2
            w = tgt.copy()
        out[d] = pr
    return out, to


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lockbox", action="store_true", help="open the lockbox for the single chosen variant")
    ap.add_argument("--minprice", type=float, default=10.0, help="post-hoc sensitivity only; != 10 prints, never writes results")
    a = ap.parse_args()
    if a.minprice != 10.0:
        assert not a.lockbox, "sensitivity runs never touch the lockbox"
        pd.DataFrame.to_csv = lambda *x, **k: None  # print-only
    CACHE.mkdir(parents=True, exist_ok=True)
    RES.mkdir(exist_ok=True)
    P = load_panel()
    c, dv = P["c"], P["dv"]
    last_bar = c.apply(lambda s: s.last_valid_index())
    first_bar = c.apply(lambda s: s.first_valid_index())
    surv = {"symbols": c.shape[1], "last bar before 2026-11": int((last_bar < "2026-11-01").sum()),
            "first bar <= 2018-12": int((first_bar <= "2018-12-31").sum())}
    spy = c["SPY"].pct_change().fillna(0)
    etf = load_etfs().reindex(c.index).ffill().pct_change().fillna(0)
    c = c.drop(columns=["SPY"])
    dv = dv.drop(columns=["SPY"])
    days = c.index
    cf = c.ffill(limit=5)
    ret = cf.pct_change(fill_method=None)
    R = ret.fillna(0).to_numpy()
    # month-end signal days (complete months only)
    ym = pd.Series(days.strftime("%Y-%m"), index=days)
    lastpos = {m: np.where(ym.values == m)[0][-1] for m in ym.unique()}
    months = [m for m in sorted(lastpos) if m != ym.values[-1] and lastpos[m] >= 252]
    cnt = c.notna().rolling(252).sum()
    vol = ret.rolling(252, min_periods=245).std()
    hi = cf.rolling(252, min_periods=245).max()
    mdv = dv.rolling(60, min_periods=40).median()
    liq_ever = sorted(mdv.loc[[days[lastpos[m]] for m in months]].ge(50e6).any().pipe(lambda s: s[s].index))
    raw = load_raw_monthly(liq_ever)
    C = cf.to_numpy()
    cols = c.columns
    sig_pos, elig_list, sigs, n_el, price_drop = [], [], {v: [] for v in VARIANTS}, [], []
    for m in months:
        p = lastpos[m]
        rawp = raw.loc[m].reindex(cols) if m in raw.index else pd.Series(np.nan, index=cols)
        rawp = rawp.fillna(c.iloc[p])  # fallback: adjusted close when raw bar missing
        base = (cnt.iloc[p] >= 245) & c.iloc[p].notna() & pd.notna(cf.iloc[p - 252]) & (mdv.iloc[p] >= 50e6)
        el = base & (rawp >= a.minprice)
        price_drop.append(int(base.sum() - el.sum()))
        e = el.to_numpy()
        m12 = pd.Series(C[p - 21] / C[p - 252] - 1, index=cols)[e]
        m6 = pd.Series(C[p - 21] / C[p - 126] - 1, index=cols)[e]
        vv = vol.iloc[p][e]
        h52 = (cf.iloc[p] / hi.iloc[p])[e]
        r5 = pd.Series(C[p] / C[p - 5] - 1, index=cols)[e]
        mlv = (m12.rank(pct=True) + (-vv).rank(pct=True)) / 2
        l200 = mdv.iloc[p][e].nlargest(200).index
        S = {"MOM12_1": m12, "MOM6_1": m6, "LOWVOL": -vv, "HI52": h52, "REV1W": -r5, "MOM_LV": mlv,
             "MOM12_1_L200": m12.loc[l200],
             "MOM_LV_L200": (m12.loc[l200].rank(pct=True) + (-vv.loc[l200]).rank(pct=True)) / 2}
        for k, s in S.items():
            sigs[k].append(list(s.dropna().sort_values(ascending=False, kind="mergesort").index[:N]))
        sig_pos.append(p)
        elig_list.append(list(cols[e]))
        n_el.append(int(e.sum()))
    colpos = {s: i for i, s in enumerate(cols)}

    def tg(names):
        w = np.zeros(len(cols))
        if names:
            w[[colpos[s] for s in names]] = 1.0 / len(names)
        return w

    series, turns = {}, {}
    for v in VARIANTS:
        T_ = [tg(x) for x in sigs[v]]
        series[v], turns[v] = backtest(R, sig_pos, T_, COST)
        series[v + "|gross"], _ = backtest(R, sig_pos, T_, 0.0)
        series[v + "|stress"], _ = backtest(R, sig_pos, T_, COST_STRESS)
    series["EW_UNIVERSE"], turns["EW_UNIVERSE"] = backtest(R, sig_pos, [tg(x) for x in elig_list], 0.0)
    D = pd.DataFrame(series, index=days)
    D["SPY"] = spy
    for e_ in ETFS:
        D[e_] = etf[e_]

    def stats(name, per, col=None):
        lo, hi_ = PERIODS[per]
        d = D.loc[lo:hi_]
        r = d[col or name].to_numpy()
        s = d["SPY"].to_numpy()
        cagr, vol_, sh, dd = perf(r)
        b, t = nw_ols(r, s[:, None])
        F = np.column_stack([s, d["IWM"] - s, d["QQQ"] - s, d["MTUM"] - s, d["USMV"] - s])
        b5, t5 = nw_ols(r, F)
        tt = [x for k_, x in turns.get(name.split("|")[0], {}).items() if lo <= str(days[k_])[:10] <= hi_]
        spc = perf(s)[0]
        return {"variant": name, "period": per, "CAGR": cagr, "vol": vol_, "Sharpe": sh, "maxDD": dd, "SPY_CAGR": spc,
                "excess_CAGR": cagr - spc, "alpha_ann": b[0] * 252, "alpha_t": t[0], "beta": b[1],
                "turnover_1way_pa": float(np.mean(tt) * 12) if tt else np.nan,
                "a5_ann": b5[0] * 252, "a5_t": t5[0], "b_mkt": b5[1], "b_size(IWM-SPY)": b5[2], "b_tech(QQQ-SPY)": b5[3],
                "b_mom(MTUM-SPY)": b5[4], "b_lowvol(USMV-SPY)": b5[5]}

    rows = [stats(v, per) for v in VARIANTS + ["EW_UNIVERSE", "SPY", "RSP", "IWM", "QQQ", "MTUM", "USMV"]
            for per in ("discovery", "confirmation")]
    ST = pd.DataFrame(rows)
    piv = ST[ST.variant.isin(VARIANTS)].pivot(index="variant", columns="period", values="alpha_t")
    score = piv.min(axis=1).sort_values(ascending=False)
    chosen = score.index[0]
    extra = [stats(chosen + "|gross", per) for per in ("discovery", "confirmation")] + \
            [stats(chosen + "|stress", per) for per in ("discovery", "confirmation")]
    lock = []
    if a.lockbox:
        lock = [stats(x, "lockbox") for x in [chosen, chosen + "|gross", chosen + "|stress", "EW_UNIVERSE", "SPY", "RSP", "IWM",
                                               "QQQ", "MTUM", "USMV"]]
    ALL = pd.concat([ST, pd.DataFrame(extra + lock)], ignore_index=True)
    ALL.to_csv(RES / "hunt_B_variants.csv", index=False)
    end = PERIODS["lockbox"][1] if a.lockbox else PERIODS["confirmation"][1]
    Dv = D.loc[PERIODS["discovery"][0]:end]
    lab = pd.Series(Dv.index.year.astype(str), index=Dv.index)
    lab[(Dv.index >= "2025-01-01") & (Dv.index <= "2025-05-31")] = "2025 Jan-May (conf)"
    lab[(Dv.index >= "2025-06-01") & (Dv.index <= "2025-12-31")] = "2025 Jun-Dec (LOCKBOX)"
    lab[Dv.index >= "2026-01-01"] = "2026 YTD (LOCKBOX)"
    bycols = (VARIANTS if not a.lockbox else [chosen]) + ["EW_UNIVERSE", "SPY", "RSP", "MTUM"]
    if a.lockbox:  # other variants stay sealed in the lockbox window
        BY = pd.concat([(1 + D.loc[PERIODS["discovery"][0]:PERIODS["confirmation"][1], VARIANTS + ["EW_UNIVERSE", "SPY", "RSP", "MTUM"]])
                        .groupby(lab.loc[:PERIODS["confirmation"][1]]).prod() - 1,
                        (1 + Dv.loc[PERIODS["lockbox"][0]:, bycols]).groupby(lab.loc[PERIODS["lockbox"][0]:]).prod() - 1])
    else:
        BY = (1 + Dv[bycols]).groupby(lab).prod() - 1
    EX = BY.drop(columns=["SPY"]).sub(BY["SPY"], axis=0)
    EX.insert(0, "SPY_return", BY["SPY"])
    EX.to_csv(RES / "hunt_B_byyear.csv")
    H = pd.DataFrame({"signal_day": [str(days[p])[:10] for p in sig_pos], "n_eligible": n_el, "dropped_by_$10_raw_price": price_drop,
                      "holdings": [" ".join(x) for x in sigs[chosen]]})
    if not a.lockbox:
        H = H[H.signal_day <= PERIODS["confirmation"][1]]
    H.to_csv(RES / "hunt_B_holdings.csv", index=False)
    Dv[[chosen, chosen + "|gross", "EW_UNIVERSE", "SPY", "RSP", "MTUM"]].to_csv(RES / "hunt_B_daily.csv")
    # name concentration of the chosen variant
    from collections import Counter
    hc = Counter(s for x, p in zip(sigs[chosen], sig_pos) if str(days[p])[:10] <= end for s in x)
    pd.set_option("display.width", 250, "display.max_columns", 40, "display.float_format", lambda x: f"{x:.3f}")
    print("survivorship:", surv)
    print("months:", months[0], "..", months[-1], "eligible min/median/max:", min(n_el), int(np.median(n_el)), max(n_el))
    print(ALL.drop(columns=["SPY_CAGR"]).to_string(index=False))
    print("\nselection score min(t_disc,t_conf):\n", score.to_string())
    print("\nchosen:", chosen)
    print("\nby-year excess vs SPY:\n", EX.to_string())
    print("\nmost-held names:", hc.most_common(30))
    print("holdings last pre-lockbox:", H[H.signal_day <= "2025-05-31"].iloc[-1].holdings)


if __name__ == "__main__":
    main()
