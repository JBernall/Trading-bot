"""Trend v2: CTA-style EWMAC trend following on CME futures (Carver / Moskowitz-Ooi-Pedersen).

Daily, vectorised across instruments. All maths in PRICE-DIFFERENCE space (no division by price), so
negative prints (CL Apr-2020) and back-adjusted series are handled.

Timing: forecast/position at close t uses data <= t; PnL_{t+1} = contracts_t * mult * dP_{t+1}.

LIMITATIONS
- yfinance `=F` series are front-month, NOT back-adjusted: each roll creates a fake jump. We zero any daily
  |dP| > 8 x trailing ewm std(dP) ("roll gap"). This also kills a few genuine crash days and misses small
  roll gaps (contango/backwardation carry is silently mixed into returns).
- Contract specs, commissions and ticks are UNVERIFIED constants (see SPECS). No margin modelling; idle cash earns 0.
- Sizing uses fixed (non-compounding) capital, as Carver does for a fixed-size account.
"""
import argparse
import os

import numpy as np
import pandas as pd

from bot.metrics import compute_stats

CACHE = "/Users/jorge/Desktop/open_projects/Trading-bot/data/cache_fut"
SPEEDS = {"all": [(8, 32), (16, 64), (32, 128), (64, 256)],
          "fast": [(8, 32), (16, 64)], "slow": [(32, 128), (64, 256)]}
# Carver forecast scalars (avg |forecast| = 10); divided by 10 -> avg |forecast| ~ 1, cap +-2.
SCALARS = {(8, 32): 10.6, (16, 64): 7.5, (32, 128): 5.3, (64, 256): 3.75}
GAP_K, VOL_SPAN, BUFFER, IDM_CAP = 8.0, 36, 0.10, 2.5
COMM = {"micro": 1.25, "full": 2.5}   # $/contract/side incl. exchange fees (UNVERIFIED)

# ticker: (asset_class, contract, $ multiplier per 1.0 of yfinance quote, tick in quote units, micro?)
# ALL UNVERIFIED. Grains/softs/livestock quoted in cents by yfinance -> multiplier is $ per cent.
SPECS = {
    "ES=F": ("equity", "MES", 5, 0.25, True), "NQ=F": ("equity", "MNQ", 2, 0.25, True),
    "YM=F": ("equity", "MYM", 0.5, 1.0, True), "RTY=F": ("equity", "M2K", 5, 0.1, True),
    "GC=F": ("metals", "MGC", 10, 0.1, True), "SI=F": ("metals", "SIL", 1000, 0.005, True),
    "HG=F": ("metals", "MHG", 2500, 0.0005, True), "PL=F": ("metals", "PL", 50, 0.1, False),
    "CL=F": ("energy", "MCL", 100, 0.01, True), "BZ=F": ("energy", "BZ", 1000, 0.01, False),
    "NG=F": ("energy", "MNG", 1000, 0.001, True),
    "ZN=F": ("rates", "ZN", 1000, 1 / 64, False), "ZB=F": ("rates", "ZB", 1000, 1 / 32, False),
    "ZF=F": ("rates", "ZF", 1000, 1 / 128, False),
    "6E=F": ("fx", "M6E", 12500, 0.0001, True), "6J=F": ("fx", "6J", 12_500_000, 0.0000005, False),
    "6B=F": ("fx", "M6B", 6250, 0.0001, True), "6A=F": ("fx", "M6A", 10000, 0.0001, True),
    "ZC=F": ("ags", "ZC", 50, 0.25, False), "ZW=F": ("ags", "ZW", 50, 0.25, False),
    "ZS=F": ("ags", "ZS", 50, 0.25, False), "KC=F": ("ags", "KC", 375, 0.05, False),
    "SB=F": ("ags", "SB", 1120, 0.01, False), "CC=F": ("ags", "CC", 10, 1.0, False),
    "LE=F": ("ags", "LE", 400, 0.025, False), "HE=F": ("ags", "HE", 400, 0.025, False),
}


# ---------------------------------------------------------------- data
def load(tickers=None, start="2000-01-01", refresh=False) -> pd.DataFrame:
    tickers = list(SPECS) if tickers is None else tickers
    path = os.path.join(CACHE, "closes.csv")
    if os.path.exists(path) and not refresh:
        px = pd.read_csv(path, index_col=0, parse_dates=True)
    else:
        import yfinance as yf
        os.makedirs(CACHE, exist_ok=True)
        px = yf.download(tickers, start=start, auto_adjust=False, progress=False)["Close"]
        px.to_csv(path)
    px = px[[t for t in tickers if t in px.columns]]
    return px.loc[:, px.notna().sum() > 756]     # drop instruments with < ~3y history


def clean_diffs(px: pd.DataFrame, k=GAP_K):
    """Price diffs with roll gaps zeroed. Returns (dP, gap_mask). Uses only trailing vol (shifted)."""
    d = px.ffill().diff()
    gap = pd.DataFrame(False, d.index, d.columns)
    for _ in range(3):   # re-estimate vol without flagged days, so a bad print's reversal is caught too
        sd = d.mask(gap).ewm(span=VOL_SPAN, min_periods=10, ignore_na=True).std().shift(1).ffill()
        gap = d.abs() > k * sd
    return d.mask(gap, 0.0), gap


# ---------------------------------------------------------------- signal
def forecast(px: pd.DataFrame, dP: pd.DataFrame, speeds=SPEEDS["all"], long_only=False) -> pd.DataFrame:
    """Average of capped, vol-normalised EWMAC forecasts in [-2, 2] (avg |f| ~ 1)."""
    p = px.ffill()
    sd = dP.ewm(span=VOL_SPAN, min_periods=10).std()
    fs = []
    for f, s in speeds:
        raw = (p.ewm(span=f, min_periods=f).mean() - p.ewm(span=s, min_periods=s).mean()) / sd
        fs.append((raw * SCALARS.get((f, s), 1.0) / 10).clip(-2, 2))
    out = (sum(fs) / len(fs)).clip(-2, 2)
    return out.clip(lower=0) if long_only else out


# ---------------------------------------------------------------- sizing
def weights(cols) -> pd.Series:
    cls = pd.Series({c: SPECS[c][0] for c in cols})
    return cls.map(1 / cls.value_counts()) / cls.nunique()


def idm(dP: pd.DataFrame, w: pd.Series, window=252, cap=IDM_CAP) -> pd.Series:
    """1/sqrt(w'Cw) from trailing correlations of vol-normalised returns (neg corr floored at 0), monthly."""
    z = dP / dP.ewm(span=VOL_SPAN, min_periods=10).std().shift(1)
    ends = z.resample("ME").last().index
    vals = {}
    for e in ends:
        c = z.loc[:e].tail(window).corr().clip(lower=0).fillna(0)
        live = z.loc[:e].tail(window).notna().sum() > window // 2
        ww = (w * live).reindex(c.index).fillna(0)
        if ww.sum() == 0:
            continue
        ww = (ww / ww.sum()).to_numpy()
        m = c.to_numpy(copy=True)
        np.fill_diagonal(m, 1.0)
        vals[e] = min(cap, 1 / np.sqrt(max(ww @ m @ ww, 1e-9)))
    return pd.Series(vals).reindex(dP.index, method="ffill").fillna(1.0)


def buffered_integer(ideal: np.ndarray, width: np.ndarray, integer=True) -> np.ndarray:
    """Carver buffer: hold position until it leaves [ideal - width, ideal + width], then trade to ideal
    (rounded if integer). width = BUFFER x |position at forecast 1|."""
    held = np.zeros_like(ideal)
    cur = np.zeros(ideal.shape[1])
    for t in range(len(ideal)):
        tgt, wdt = ideal[t], width[t]
        ok = ~np.isnan(tgt)
        tgt = np.where(ok, tgt, 0.0)
        wdt = np.where(ok, wdt, 0.0)
        move = np.abs(tgt - cur) > (np.maximum(wdt, 0.5) if integer else wdt)
        new = np.round(tgt) if integer else tgt
        cur = np.where(move, new, cur)
        held[t] = cur
    return held


def simulate(px, capital=100_000, vol_target=0.20, speeds="all", long_only=False, integer=True,
             fc=None, dP=None, idm_s=None):
    """Returns dict(equity, pnl, contracts, ideal, costs). fc can override forecast (benchmarks)."""
    if dP is None:
        dP, _ = clean_diffs(px)
    cols = px.columns
    w = weights(cols)
    if idm_s is None:
        idm_s = idm(dP, w)
    if fc is None:
        fc = forecast(px, dP, SPEEDS[speeds] if isinstance(speeds, str) else speeds, long_only)
    mult = pd.Series({c: SPECS[c][2] for c in cols})
    tick = pd.Series({c: SPECS[c][3] for c in cols})
    comm = pd.Series({c: COMM["micro" if SPECS[c][4] else "full"] for c in cols})
    ann_pvol = dP.ewm(span=VOL_SPAN, min_periods=20).std() * 16          # $-free annual price vol
    unit = pd.DataFrame(np.outer(idm_s, vol_target * capital * w), px.index, cols) / (ann_pvol * mult)  # contracts @ f=1
    unit = unit.replace([np.inf, -np.inf], np.nan)
    ideal = fc * unit
    held = pd.DataFrame(buffered_integer(ideal.to_numpy(), (BUFFER * unit.abs()).to_numpy(), integer),
                        index=px.index, columns=cols)
    pnl_i = held.shift(1) * dP.fillna(0) * mult
    costs = held.diff().fillna(held).abs() * (comm + tick * mult)
    pnl = (pnl_i - costs).sum(axis=1).fillna(0)
    eq = capital + pnl.cumsum()
    return dict(equity=eq, pnl=pnl, contracts=held, ideal=ideal, costs=costs.sum(axis=1), pnl_i=pnl_i)


# ---------------------------------------------------------------- validation
def _stats(eq):
    s = compute_stats(eq, None)
    return {k: s[k] for k in ("cagr", "vol", "sharpe", "max_dd", "calmar")}


def _eq_from_ret(r, capital):
    return capital * (1 + r.fillna(0)).cumprod()


def walk_forward(rets: dict, train_years=5, test_years=1):
    """rets: config -> daily return series (positions causal, so slicing is legal). Pick best train Sharpe."""
    idx = next(iter(rets.values())).index
    t0, out, chosen = idx[0], [], []
    while True:
        tr_end = t0 + pd.DateOffset(years=train_years)
        te_end = tr_end + pd.DateOffset(years=test_years)
        if tr_end >= idx[-1]:
            break
        sh = {k: (r.loc[t0:tr_end - pd.Timedelta(days=1)].mean() / r.loc[t0:tr_end - pd.Timedelta(days=1)].std())
              for k, r in rets.items()}
        best = max(sh, key=lambda k: -np.inf if np.isnan(sh[k]) else sh[k])
        out.append(rets[best].loc[tr_end:te_end - pd.Timedelta(days=1)])
        chosen.append((str(tr_end.date()), best))
        t0 += pd.DateOffset(years=test_years)
    r = pd.concat(out)
    return r[~r.index.duplicated()], chosen


def _md(df, fmt="{:.3f}"):
    df = df.copy()
    head = "| " + " | ".join([df.index.name or ""] + [str(c) for c in df.columns]) + " |"
    lines = [head, "|" + "---|" * (len(df.columns) + 1)]
    for i, row in df.iterrows():
        lines.append("| " + " | ".join([str(i)] + [fmt.format(v) if isinstance(v, (float, np.floating)) else str(v)
                                                   for v in row]) + " |")
    return "\n".join(lines)


def run(capital=100_000, vol_target=0.20, quick=False, out="results"):
    px = load()
    if quick:
        px = px.loc["2012":]
    dP, gap = clean_diffs(px)
    w = weights(px.columns)
    idm_s = idm(dP, w)
    common = dict(dP=dP, idm_s=idm_s, vol_target=vol_target)

    # strategies (integer contracts at chosen capital)
    cfg = {(s, lo): simulate(px, capital, speeds=s, long_only=lo, **common)
           for s in SPEEDS for lo in (False, True)}
    main = cfg[("all", False)]
    rets = {f"{s}{'_LO' if lo else ''}": r["pnl"] / capital for (s, lo), r in cfg.items()}
    oos_r, chosen = walk_forward(rets)

    # benchmarks
    bh = simulate(px, capital, fc=pd.DataFrame(1.0, px.index, px.columns).where(px.ffill().notna()),
                  integer=False, **common)
    r_px = px.ffill().pct_change(fill_method=None)
    r6040 = (0.6 * r_px["ES=F"] + 0.4 * r_px["ZN=F"]).where(lambda s: s.abs() < 0.2, 0)
    bench = {"bh_ew_volscaled": bh["equity"], "60_40_ES_ZN": _eq_from_ret(r6040, capital)}

    start_oos = oos_r.index[0]
    rows = {"trend_v2 (all, L/S)": _stats(main["equity"]),
            "trend_v2 long-only": _stats(cfg[("all", True)]["equity"]),
            **{k: _stats(v) for k, v in bench.items()}}
    full_tbl = pd.DataFrame(rows).T
    oos_eq = _eq_from_ret(oos_r, capital)
    oos_rows = {"WF OOS trend_v2": _stats(oos_eq),
                "trend_v2 all L/S (same window)": _stats(main["equity"].loc[start_oos:]),
                **{k + " (same window)": _stats(v.loc[start_oos:]) for k, v in bench.items()}}
    oos_tbl = pd.DataFrame(oos_rows).T

    # annual returns (on fixed capital for trend; compounding for benchmarks)
    ann = pd.DataFrame({"trend_v2": main["pnl"].groupby(main["pnl"].index.year).sum() / capital,
                        "wf_oos": oos_r.groupby(oos_r.index.year).sum(),
                        **{k: v.groupby(v.index.year).last() / v.groupby(v.index.year).first() - 1
                           for k, v in bench.items()}})
    ann.index.name = "year"
    crisis = ann.loc[[y for y in (2008, 2020, 2022) if y in ann.index]]

    # capital realism
    cap_rows = {}
    frac = simulate(px, capital, integer=False, **common)
    for c in (10_000, 25_000, 50_000, 100_000, 250_000):
        si = simulate(px, c, **common)
        sf = simulate(px, c, integer=False, **common)
        last = si["contracts"].iloc[-504:]
        ri, rf = si["pnl"] / c, sf["pnl"] / c
        cap_rows[f"{c:,}"] = dict(sharpe_int=_stats(si["equity"])["sharpe"], sharpe_frac=_stats(sf["equity"])["sharpe"],
                                  cagr_int=ri.mean() * 252, n_instr=len(px.columns),
                                  traded_last2y=int((last.abs().sum() > 0).sum()),
                                  pct_days_any_pos=float((si["contracts"].abs().sum(axis=1) > 0).mean()),
                                  tracking_err=float((ri - rf).std() * np.sqrt(252)),
                                  corr_int_frac=float(ri.corr(rf)),
                                  cost_pa=float(si["costs"].mean() * 252 / c))
    cap_tbl = pd.DataFrame(cap_rows).T
    cap_tbl.index.name = "capital"

    os.makedirs(out, exist_ok=True)
    eqdf = pd.DataFrame({"strategy": main["equity"], "oos_strategy": oos_eq, "strategy_fractional": frac["equity"],
                         **bench})
    eqdf.to_csv(os.path.join(out, "equity_trend_v2.csv"))
    gaps = gap.sum().sort_values(ascending=False)
    rep = [f"# Trend v2 — EWMAC CTA on CME futures\n",
           f"Capital {capital:,} USD, vol target {vol_target:.0%}, {len(px.columns)} instruments, "
           f"{px.index[0].date()} → {px.index[-1].date()}. Integer contracts (micros where available), "
           f"buffer {BUFFER:.0%}, costs = commission + 1 tick/side. Cash earns 0.\n",
           f"Instruments: {', '.join(px.columns)}\n",
           "## Full sample\n", _md(full_tbl), "\n## Walk-forward OOS (train 5y / test 1y; pick speeds x long_only by Sharpe)\n",
           _md(oos_tbl), "\nChosen: " + ", ".join(f"{d}:{k}" for d, k in chosen) + "\n",
           "Reference (text only): SG Trend Index ~ Sharpe 0.3–0.6 over 2000–2024, strong 2008/2014/2022.\n",
           "## Crisis years\n", _md(crisis), "\n## Annual returns\n", _md(ann),
           "\n## Capital realism (all speeds, L/S)\n", _md(cap_tbl),
           f"\n## Roll-gap filter\nZeroed {int(gap.sum().sum())} daily moves (>{GAP_K:g}x trailing vol). "
           f"Top: {', '.join(f'{k}:{v}' for k, v in gaps.head(6).items())}. Front-month `=F` series are not "
           "back-adjusted; small roll gaps and carry leak into returns. Specs/costs UNVERIFIED.\n"]
    with open(os.path.join(out, "report_trend_v2.md"), "w") as f:
        f.write("\n".join(rep))
    return dict(full=full_tbl, oos=oos_tbl, cap=cap_tbl, crisis=crisis, chosen=chosen)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--capital", type=float, default=100_000)
    ap.add_argument("--vol-target", type=float, default=0.20)
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args(argv)
    r = run(a.capital, a.vol_target, a.quick)
    pd.set_option("display.width", 200)
    for k in ("full", "oos", "crisis", "cap"):
        print(f"\n== {k}\n", r[k].round(3))


if __name__ == "__main__":
    main()
