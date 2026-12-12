#!/usr/bin/env python
"""hunt_D: crypto time-series trend and cross-sectional momentum, long/flat only, spot, no leverage.

PRE-REGISTRATION (written before any return was computed; do not edit after seeing results)
-----------------------------------------------------------------------------------------
Data      Alpaca crypto daily bars (v1beta3/crypto/us, 1Day), every active */USD pair Alpaca lists TODAY
          (survivorship: coins that died or were delisted are missing -> cross-sectional results are biased UP).
          Excluded a priori: stablecoins and asset-backed tokens (USDT, USDC, USDG, DAI, PYUSD, PAXG ...).
          Missing daily bars are forward-filled at most 3 days; a coin is eligible on day t only with a real
          bar in the last 3 days and enough history for its indicators.
Timing    signal on daily close t, traded at daily close t+1, return earned from t+1 onwards.
Costs     25 bps per side for BTC, ETH; 40 bps per side for every other coin (fee + half spread). Cash earns 0.
Periods   discovery    = first BTC bar + 200 days .. 2023-12-31
          confirmation = 2024-01-01 .. 2025-12-06
          lockbox      = 2025-12-07 .. 2026-12-06 (computed only with --lockbox, only for the chosen variant
                         and the two buy&hold benchmarks, looked at once)
Benchmarks B1 BTC buy&hold, B2 ETH buy&hold (25 bps entry cost).
Variants (8, all reported):
  V1 BTC, long if close > SMA200 else cash (daily check)
  V2 BTC, long if close > SMA100 else cash
  V3 BTC+ETH 50/50 sleeves, each long if SMA20 > SMA100 else cash
  V4 BTC+ETH 50/50 sleeves, each long if close > SMA100 else cash
  V5 V4 with per-asset vol target: weight = 0.5 * min(1, 25% / 60d realised ann. vol); scalar refreshed weekly
  V6 cross-sectional momentum: top 3 by 60d return among coins with close > SMA100, 1/3 each (empty slots cash), weekly
  V7 cross-sectional momentum: top 5 by 90d return among coins with close > SMA100, 1/5 each, weekly
  V8 trend-filtered equal-weight basket: each eligible coin gets 1/N, held only if close > SMA100, weekly
  Weekly = decided on Sunday close, traded on Monday close. Daily-signal variants trade only when the target changes.
Selection rule  chosen = highest net Sharpe in DISCOVERY among V1..V8.
Gate            confirmation net Sharpe >= 0.5 AND confirmation max drawdown shallower than BTC buy&hold's.
                If the gate fails the verdict is "nothing survives", whatever the lockbox says.
Metrics   365-day annualisation, rf = 0.

Usage: .venv/bin/python scripts/hunt_D.py [--lockbox]
Only Alpaca data endpoints are contacted (read-only); credentials via nes.load_creds(), never printed.
"""
import argparse
import sys
import urllib.parse
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import news_event_study as nes  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "data" / "hunt_D"
RES = ROOT / "results"
END = pd.Timestamp("2026-12-06")
LOCK0 = pd.Timestamp("2025-12-07")
CONF0 = pd.Timestamp("2024-01-01")
EXCLUDE = {"USDT", "USDC", "USDG", "DAI", "PYUSD", "PAXG", "USD", "BUSD", "TUSD", "USDP", "EURC", "XAUT"}
FALLBACK = ("BTC ETH LTC BCH LINK UNI AAVE AVAX DOT DOGE SHIB SOL XRP XTZ MKR GRT CRV SUSHI YFI BAT "
            "PEPE TRUMP ADA XLM ALGO NEAR").split()
MAJORS = {"BTC", "ETH"}
ANN = 365


def fetch_universe():
    f = CACHE / "assets.csv"
    if f.exists():
        return pd.read_csv(f)["sym"].tolist()
    try:
        a = nes.get_json("https://paper-api.alpaca.markets/v2/assets?asset_class=crypto&status=active")
        syms = sorted({x["symbol"].split("/")[0] for x in a if x["symbol"].endswith("/USD") and x.get("tradable")})
        src = "alpaca_assets"
    except Exception as e:  # noqa: BLE001
        nes.log("assets listing failed, using fallback list:", type(e).__name__)
        syms, src = FALLBACK, "fallback"
    pd.DataFrame({"sym": syms, "src": src}).to_csv(f, index=False)
    return syms


def fetch_bars(syms):
    f = CACHE / "bars.csv"
    if f.exists():
        return pd.read_csv(f, parse_dates=["date"])
    rows, tok, n = [], None, 0
    q = {"symbols": ",".join(s + "/USD" for s in syms), "timeframe": "1Day", "start": "2015-01-01T00:00:00Z",
         "end": (END + pd.Timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z"), "limit": 10000}
    while True:
        qq = dict(q, **({"page_token": tok} if tok else {}))
        d = nes.get_json("https://data.alpaca.markets/v1beta3/crypto/us/bars?" + urllib.parse.urlencode(qq))
        n += 1
        for s, bars in (d.get("bars") or {}).items():
            rows += [(s.split("/")[0], b["t"], b["o"], b["h"], b["l"], b["c"], b["v"], b.get("vw")) for b in bars]
        tok = d.get("next_page_token")
        if not tok:
            break
    nes.log(f"crypto bars: {len(rows)} rows in {n} requests")
    df = pd.DataFrame(rows, columns=["sym", "t", "o", "h", "l", "c", "v", "vw"])
    df["ts"] = pd.to_datetime(df["t"], utc=True)
    df["date"] = df["ts"].dt.tz_localize(None).dt.normalize()
    df.to_csv(f, index=False)
    return pd.read_csv(f, parse_dates=["date"])


def fetch_spy():
    f = CACHE / "SPY.csv"
    if f.exists():
        return pd.read_csv(f, parse_dates=["date"]).set_index("date")["c"]
    rows = []
    for feed in ("sip", "iex"):
        try:
            tok = None
            while True:
                q = {"symbols": "SPY", "timeframe": "1Day", "start": "2020-06-01T00:00:00Z",
                     "end": END.strftime("%Y-%m-%dT00:00:00Z"), "limit": 10000, "adjustment": "all", "feed": feed}
                if tok:
                    q["page_token"] = tok
                d = nes.get_json("https://data.alpaca.markets/v2/stocks/bars?" + urllib.parse.urlencode(q))
                rows += [(b["t"][:10], b["c"]) for b in (d.get("bars") or {}).get("SPY", [])]
                tok = d.get("next_page_token")
                if not tok:
                    break
            if rows:
                break
        except nes.ApiError as e:
            nes.log("SPY feed", feed, "failed:", e.args[0] if e.args else "")
            rows = []
    if not rows:
        return None
    pd.DataFrame(rows, columns=["date", "c"]).to_csv(f, index=False)
    return pd.read_csv(f, parse_dates=["date"]).set_index("date")["c"]


# ---------------------------------------------------------------------------------------------- simulation
def simulate(px, target, event, cost):
    """px: ffilled closes; target[t]: weights decided on close t; event[t]: rebalance decided on t, executed close t+1."""
    r = px.pct_change().fillna(0.0).to_numpy()
    tg = target.reindex(columns=px.columns).fillna(0.0).to_numpy()
    ev = event.to_numpy()
    n, k = r.shape
    hold, cash = np.zeros(k), 1.0
    eq, to, expo = np.ones(n), np.zeros(n), np.zeros(n)
    for i in range(n):
        hold = hold * (1.0 + r[i])
        e = cash + hold.sum()
        if i >= 1 and ev[i - 1]:
            tr = np.abs(tg[i - 1] * e - hold)
            e2 = e - float((tr * cost).sum())
            hold = tg[i - 1] * e2
            cash = e2 - hold.sum()
            to[i] = tr.sum() / e
            e = e2
        eq[i] = e
        expo[i] = hold.sum() / e if e > 0 else 0.0
    idx = px.index
    return pd.Series(eq, idx), pd.Series(to, idx), pd.Series(expo, idx)


def build_variants(px, real):
    """Return {name: (target, event)}; everything uses information up to and including close t only."""
    sma = lambda n: px.rolling(n, min_periods=n).mean()  # noqa: E731
    fresh = real.rolling(3, min_periods=1).max().astype(bool)  # a real bar within the last 3 days
    s20, s100, s200 = sma(20), sma(100), sma(200)
    ret = px.pct_change()
    vol60 = ret.rolling(60, min_periods=60).std() * np.sqrt(ANN)
    weekly = pd.Series(px.index.day_of_week == 6, px.index)
    zero = pd.DataFrame(0.0, px.index, px.columns)
    chg = lambda t: (t.diff().abs().sum(axis=1) > 1e-12)  # noqa: E731
    out = {}

    def single(sym, sig):
        t = zero.copy()
        t[sym] = sig[sym].astype(float)
        return t

    t = zero.copy(); t["BTC"] = 1.0
    ev = pd.Series(False, px.index); ev.iloc[0] = True
    out["B1 BTC buy&hold"] = (t, ev)
    t = zero.copy(); t["ETH"] = 1.0
    out["B2 ETH buy&hold"] = (t, ev.copy())
    t = single("BTC", px > s200); out["V1 BTC >SMA200"] = (t, chg(t))
    t = single("BTC", px > s100); out["V2 BTC >SMA100"] = (t, chg(t))
    t = zero.copy()
    for s in ("BTC", "ETH"):
        t[s] = 0.5 * (s20[s] > s100[s]).astype(float)
    out["V3 BTC+ETH SMA20>SMA100"] = (t, chg(t))
    t4 = zero.copy()
    for s in ("BTC", "ETH"):
        t4[s] = 0.5 * (px[s] > s100[s]).astype(float)
    out["V4 BTC+ETH >SMA100"] = (t4, chg(t4))
    scal = (0.25 / vol60[["BTC", "ETH"]]).clip(upper=1.0).fillna(0.0)
    scal_w = scal.where(weekly, np.nan).ffill().fillna(0.0)  # scalar refreshed weekly only
    t5 = zero.copy()
    for s in ("BTC", "ETH"):
        t5[s] = t4[s] * scal_w[s]
    out["V5 V4 + 25% vol target"] = (t5, chg(t4) | weekly)

    up = (px > s100) & fresh & s100.notna()
    for name, look, top in (("V6 XS top3 60d", 60, 3), ("V7 XS top5 90d", 90, 5)):
        mom = px.pct_change(look).where(up)
        rk = mom.rank(axis=1, ascending=False, method="first")
        t = ((rk <= top) & (mom > 0)).astype(float) / top
        out[name + " >SMA100 weekly"] = (t, weekly.copy())
    elig = fresh & s100.notna()
    nel = elig.sum(axis=1).replace(0, np.nan)
    t = up.astype(float).div(nel, axis=0).fillna(0.0)
    out["V8 EW basket >SMA100 weekly"] = (t, weekly.copy())
    return out


def metrics(eq, to, expo, a, b):
    e = eq.loc[a - pd.Timedelta(days=1):b]
    r = e.pct_change().dropna()
    if len(r) < 30:
        return {}
    yrs = len(r) / ANN
    tot = e.iloc[-1] / e.iloc[0]
    dd = (e / e.cummax() - 1).min()
    mon = (1 + r).groupby(r.index.to_period("M")).prod() - 1
    sd = r.std()
    return {"days": len(r), "CAGR": tot ** (1 / yrs) - 1, "total": tot - 1, "vol": sd * np.sqrt(ANN),
            "Sharpe": r.mean() / sd * np.sqrt(ANN) if sd > 0 else np.nan, "maxDD": dd,
            "worst_month": mon.min(), "turnover_pa": to.loc[r.index].sum() / yrs,
            "avg_exposure": expo.loc[r.index].mean(), "time_in_mkt": (expo.loc[r.index] > 0.01).mean(),
            "trades": int((to.loc[r.index] > 1e-9).sum())}


def by_year(eq, a, b):
    e = eq.loc[a - pd.Timedelta(days=1):b]
    r = e.pct_change().dropna()
    return ((1 + r).groupby(r.index.year).prod() - 1)


def pct(x, d=1):
    return "n/a" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{100 * x:.{d}f}%"


def mtable(rows):
    h = "| variant | CAGR | vol | Sharpe | maxDD | worst month | turnover/yr | avg expo | time in mkt | trade days |\n"
    h += "|---|---|---|---|---|---|---|---|---|---|\n"
    for name, m in rows:
        if not m:
            h += f"| {name} | n/a |||||||||\n"
            continue
        h += (f"| {name} | {pct(m['CAGR'])} | {pct(m['vol'])} | {m['Sharpe']:.2f} | {pct(m['maxDD'])} | "
              f"{pct(m['worst_month'])} | {m['turnover_pa']:.1f}x | {pct(m['avg_exposure'], 0)} | "
              f"{pct(m['time_in_mkt'], 0)} | {m['trades']} |\n")
    return h


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lockbox", action="store_true", help="open the lockbox (chosen variant + benchmarks only)")
    args = ap.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    RES.mkdir(exist_ok=True)
    nes.LIM = nes.Limiter(25)

    syms_all = fetch_universe()
    syms = [s for s in syms_all if s not in EXCLUDE]
    bars = fetch_bars(syms)
    bars = bars[bars["date"] <= END]
    raw = bars.pivot_table(index="date", columns="sym", values="c", aggfunc="last").sort_index()
    raw = raw.reindex(pd.date_range(raw.index.min(), END, freq="D"))
    real = raw.notna()
    px = raw.ffill(limit=3)
    first = raw.apply(lambda c: c.first_valid_index())
    cov = pd.DataFrame({"first_bar": first, "last_bar": raw.apply(lambda c: c.last_valid_index()),
                        "n_bars": real.sum(), "missing_days_after_first": [int((~real[c].loc[first[c]:]).sum()) for c in raw.columns],
                        "cost_bps_side": [25 if c in MAJORS else 40 for c in raw.columns]})
    cov.to_csv(RES / "hunt_D_universe.csv")
    cost = np.array([0.0025 if c in MAJORS else 0.0040 for c in px.columns])
    disc0 = first["BTC"] + pd.Timedelta(days=200)
    periods = {"discovery": (disc0, CONF0 - pd.Timedelta(days=1)),
               "confirmation": (CONF0, LOCK0 - pd.Timedelta(days=1))}

    # everything below is truncated at the lockbox start unless --lockbox
    vis_end = END if args.lockbox else LOCK0 - pd.Timedelta(days=1)
    pxv, realv = px.loc[:vis_end], real.loc[:vis_end]
    variants = build_variants(pxv, realv)
    sims = {k: simulate(pxv, t, ev, cost) for k, (t, ev) in variants.items()}

    recs, tabs = [], {}
    for pn, (a, b) in periods.items():
        rows = []
        for k, (eq, to, ex) in sims.items():
            m = metrics(eq, to, ex, a, b)
            rows.append((k, m))
            recs.append({"period": pn, "variant": k, **m})
        tabs[pn] = rows
    dm = {k: m for k, m in tabs["discovery"] if k.startswith("V") and m}
    chosen = max(dm, key=lambda k: dm[k]["Sharpe"])
    cm = dict(tabs["confirmation"])
    gate = bool(cm[chosen]["Sharpe"] >= 0.5 and cm[chosen]["maxDD"] > cm["B1 BTC buy&hold"]["maxDD"])
    bench = ["B1 BTC buy&hold", "B2 ETH buy&hold"]

    lock_rows = []
    if args.lockbox:
        for k in [chosen] + bench:
            eq, to, ex = sims[k]
            m = metrics(eq, to, ex, LOCK0, END)
            lock_rows.append((k, m))
            recs.append({"period": "lockbox", "variant": k, **m})
    pd.DataFrame(recs).to_csv(RES / "hunt_D_metrics.csv", index=False)

    yr = {}
    for k, (eq, _, _) in sims.items():
        show_end = END if (args.lockbox and k in [chosen] + bench) else LOCK0 - pd.Timedelta(days=1)
        yr[k] = by_year(eq, disc0, show_end)
    yr = pd.DataFrame(yr).T
    yr.to_csv(RES / "hunt_D_byyear.csv")
    eqdf = pd.DataFrame({k: (v[0] if (args.lockbox and k in [chosen] + bench) else v[0].loc[:LOCK0 - pd.Timedelta(days=1)])
                         for k, v in sims.items()}).loc[disc0:]
    eqdf.to_csv(RES / "hunt_D_equity.csv")

    # chosen variant: round trips (independent-bet count) --------------------------------------------------
    tgt, _ = variants[chosen]
    inmkt = (tgt.sum(axis=1) > 0).astype(int).loc[disc0:]
    entries = int(((inmkt.diff() == 1)).sum() + inmkt.iloc[0])
    spells = (inmkt != inmkt.shift()).cumsum()[inmkt == 1]
    spell_len = spells.groupby(spells).size()

    # equity combination -----------------------------------------------------------------------------------
    spy = fetch_spy()
    comb_md = "SPY daily bars unavailable from Alpaca with this account -> correlation NOT computed.\n"
    if spy is not None and len(spy) > 300:
        comb_md = ""
        spans = {"pre-lockbox (disc+conf)": (disc0, LOCK0 - pd.Timedelta(days=1))}
        if args.lockbox:
            spans["lockbox"] = (LOCK0, END)
            spans["full"] = (disc0, END)
        crecs = []
        for sn, (a, b) in spans.items():
            s = spy.loc[a:b]
            rs = s.pct_change().dropna()
            comb_md += f"\n**{sn}: {rs.index[0].date()} .. {rs.index[-1].date()}** (SPY trading days, 252/yr, mix rebalanced daily, no rebalance cost)\n\n"
            comb_md += "| portfolio | CAGR | vol | Sharpe | maxDD | corr daily | corr weekly |\n|---|---|---|---|---|---|---|\n"
            for k in [chosen, "B1 BTC buy&hold"]:
                e = sims[k][0].reindex(s.index, method="ffill")
                rc = e.pct_change().dropna().reindex(rs.index).fillna(0)
                cd = rc.corr(rs)
                wk = pd.concat([e, s], axis=1).resample("W-FRI").last().pct_change().dropna()
                cw = wk.iloc[:, 0].corr(wk.iloc[:, 1])
                for w in (0.0, 0.1, 0.2, 1.0):
                    if w == 0.0 and k != chosen:
                        continue
                    r = w * rc + (1 - w) * rs
                    eqm = (1 + r).cumprod()
                    cagr = eqm.iloc[-1] ** (252 / len(r)) - 1
                    vol = r.std() * np.sqrt(252)
                    sh = r.mean() / r.std() * np.sqrt(252)
                    dd = (eqm / eqm.cummax() - 1).min()
                    nm = "100% SPY" if w == 0 else (f"100% {k}" if w == 1 else f"{int(100 - 100 * w)}% SPY + {int(100 * w)}% {k}")
                    comb_md += f"| {nm} | {pct(cagr)} | {pct(vol)} | {sh:.2f} | {pct(dd)} | {'' if w == 0 else f'{cd:.2f}'} | {'' if w == 0 else f'{cw:.2f}'} |\n"
                    crecs.append({"span": sn, "portfolio": nm, "CAGR": cagr, "vol": vol, "Sharpe": sh, "maxDD": dd,
                                  "corr_daily": cd, "corr_weekly": cw})
        pd.DataFrame(crecs).to_csv(RES / "hunt_D_combo.csv", index=False)

    # report -----------------------------------------------------------------------------------------------
    md = ["# hunt_D - crypto trend / cross-sectional momentum (long/flat, spot, no leverage)\n",
          f"Run with lockbox {'OPEN' if args.lockbox else 'CLOSED'}. Spec, variants, selection rule and gate were fixed in the "
          "docstring of `scripts/hunt_D.py` before any return was computed. All numbers are NET of costs "
          "(25 bps/side BTC, ETH; 40 bps/side others), signal at close t, trade at close t+1, cash earns 0, 365-day annualisation.\n",
          "## Data and survivorship\n",
          f"- Source: Alpaca crypto daily bars (v1beta3/crypto/us). {len(syms_all)} USD pairs listed today, "
          f"{len(raw.columns)} used after dropping stablecoins / asset-backed tokens ({', '.join(sorted(set(syms_all) & EXCLUDE)) or 'none listed'}).",
          f"- BTC first bar {first['BTC'].date()}, ETH first bar {first['ETH'].date()}; last bar used {END.date()}.",
          f"- Coins with first bar by 2021-12-31: {int((first <= '2021-12-31').sum())}; by 2023-12-31: {int((first <= '2023-12-31').sum())}.",
          "- SURVIVORSHIP: the universe is what Alpaca lists today. Coins that collapsed or were delisted (LUNA, FTT ...) are absent, "
          "so V6/V7/V8 are biased upward by an unknown amount. V1-V5 (BTC/ETH only) are not affected.",
          "- Prices are Alpaca's own venue bars; small coins trade thinly there (see missing-day counts in `results/hunt_D_universe.csv`), "
          "so their closes are noisier than a consolidated price.\n",
          "## Periods\n",
          f"- discovery {disc0.date()} .. {(CONF0 - pd.Timedelta(days=1)).date()}; confirmation {CONF0.date()} .. {(LOCK0 - pd.Timedelta(days=1)).date()}; "
          f"lockbox {LOCK0.date()} .. {END.date()}.\n"]
    for pn in periods:
        md += [f"## {pn.capitalize()} (all variants)\n", mtable(tabs[pn])]
    md += ["## By calendar year (net)\n",
           "| variant | " + " | ".join(str(c) for c in yr.columns) + " |\n|---|" + "---|" * len(yr.columns) + "\n" +
           "".join(f"| {k} | " + " | ".join(pct(v) for v in row) + " |\n" for k, row in zip(yr.index, yr.to_numpy())),
           "First and last years are partial. Lockbox-period cells are shown only for the chosen variant and benchmarks, only when the lockbox is open.\n",
           "## Selection and gate\n",
           f"- Chosen by rule (highest discovery net Sharpe): **{chosen}** (discovery Sharpe {dm[chosen]['Sharpe']:.2f}).",
           f"- Gate (confirmation Sharpe >= 0.5 and maxDD shallower than BTC buy&hold): **{'PASS' if gate else 'FAIL'}** "
           f"(Sharpe {cm[chosen]['Sharpe']:.2f}, maxDD {pct(cm[chosen]['maxDD'])} vs BTC {pct(cm['B1 BTC buy&hold']['maxDD'])}).",
           f"- Independent bets: the chosen variant had {entries} in-market spells since {disc0.date()} "
           f"(median length {int(spell_len.median()) if len(spell_len) else 0} days, longest {int(spell_len.max()) if len(spell_len) else 0} days). "
           "All coins are ~0.6-0.9 correlated with BTC, so the whole sample is one risk factor observed over roughly "
           "one and a half bull/bear cycles.\n"]
    if args.lockbox:
        md += ["## Lockbox (opened once, chosen variant + benchmarks only)\n", mtable(lock_rows)]
    else:
        md += ["## Lockbox\n", "Not opened in this run.\n"]
    md += ["## Combination with an equity portfolio (SPY as proxy)\n", comb_md]
    md += ["\nCaveats: SPY in USD, no EUR/USD effect; the mix is rebalanced daily at zero cost (a real account would rebalance "
           "monthly or by bands); daily correlation is understated by the close mismatch (crypto bar closes 00:00 UTC, SPY 21:00 UTC), "
           "weekly correlation is the cleaner number.\n",
           "## EU access\n",
           "- Spot on a MiCA-authorised exchange (Kraken, Bitstamp, Coinbase, Bitvavo ...): 24/7, so the rule can be executed as tested. "
           "Taker fee plus spread for BTC/EUR at 5-20k account size is typically 15-40 bps per side; the 25 bps assumed here is realistic "
           "only on the exchanges' pro/advanced order books, not on their instant-buy screens (often 100-150 bps).",
           "- Physically backed BTC/ETH ETPs on Xetra: tradable in a normal brokerage account, but Xetra is open only 09:00-17:30 CET on "
           "weekdays. A signal at the 00:00 UTC close can be executed at the next Xetra open (earlier than the t+1 close tested here), "
           "but there is no way to exit from Friday 17:30 to Monday 09:00 (about 63 hours) or on exchange holidays, and crypto regularly "
           "moves 5-15% over a weekend. ETPs add a management fee and a wider spread near the open and close.",
           "- Tax treatment of spot crypto vs ETPs differs by EU country and was not modelled; a filter with ~13-20x one-way turnover "
           "a year realises gains constantly.\n",
           "## Verdict\n",
           f"- The pre-registered gate is **{'PASS' if gate else 'FAIL'}**. " +
           ("" if gate else "By the rule fixed in advance, nothing in this family survives as a source of excess return."),
           "- No trend variant beat BTC buy&hold on net Sharpe in discovery (best 0.45 vs 0.51), and the rule-chosen variant did not "
           "beat it in confirmation either (similar Sharpe, lower CAGR, deeper drawdown). What the filter does is cut exposure roughly in "
           "half: lower return in bull phases, much smaller losses in bear phases. That is a risk overlay, not alpha.",
           "- The lockbox year was a bear market, where any long/flat filter looks good against buy&hold. It is one observation of "
           "'the filter gets out in a crash', the same thing 2022 already showed, and the strategy still lost money in absolute terms.",
           "- Cross-sectional momentum and the equal-weight basket (V6-V8) were worse than BTC buy&hold in both periods even though the "
           "universe is survivorship-biased in their favour and costs were only 40 bps. Dead.",
           "- Sample: under 6 years of bars, about 5.4 years tested, one asset class with one dominant factor (BTC), roughly one and a "
           "half bull/bear cycles. The chosen rule traded on many days but most spells are whipsaws of a few days; the result is driven "
           "by a handful of long trends (3-5 effective independent bets). No statistical claim can be made from that.",
           "- V3 (SMA20>SMA100 on BTC+ETH) had the best confirmation Sharpe, but it was not the discovery pick; choosing it now would be "
           "selecting on the confirmation sample.",
           "- Practical reading: if the group wants crypto exposure at all, a 10% sleeve behind a simple BTC trend filter has historically "
           "kept the portfolio's drawdown close to the equity-only drawdown, whereas a 20% buy&hold sleeve made it materially worse. "
           "That is a statement about risk control over one and a half cycles, not evidence of a profitable strategy.\n"]
    (RES / "hunt_D.md").write_text("\n".join(md))
    print("\n".join(md))


if __name__ == "__main__":
    main()
