#!/usr/bin/env python3
"""hunt_F: daily index short-term mean reversion + calendar effects, long/flat.

SPEC FROZEN BEFORE ANY NUMBER WAS COMPUTED (8 variants, all reported):
  V1 RSI2_200   RSI(2, Wilder) < 10 and close > SMA200 -> long at that close; exit at first close > SMA5
  V2 RSI2_unc   same without the SMA200 filter
  V3 3down      long after 3 consecutive down closes; exit at first up close
  V4 TOM        long over the last trading day of the month + first 3 of the next (4 daily returns)
  V5 preHol     long over the trading day before a NYSE holiday (1 daily return)
  V6 DOW        long over ONE weekday's close-to-close return; the weekday is the one with the highest
                mean on ES in discovery (<2012) - all five weekdays are tabulated
  V7 V1orV4     long if V1 or V4 is long, else flat
  V8 1x+V1      always long 1x, 2x while V1 is long (extra leg pays 2 bps/day financing)
  (6) overnight vs intraday on SPY/QQQ/IWM is a 2016+ descriptive diagnostic (no discovery data exists).
Data: data/cache_fut/closes.csv ES=F NQ=F YM=F RTY=F (Yahoo front-month splice, closes only; roll days are
  checked against SPY 2016+). ETF OHLC (adjustment=all) from Alpaca, cached in data/hunt_F/.
Periods: discovery < 2012 | confirmation 2012-2023 | lockbox 2024+ (computed ONLY for the chosen variant).
Execution: V1-V3 need the close of t; they are computable a few minutes before the close (RSI2/SMA5/"down
  day" only flip if price crosses a level in the last minutes) -> executed at the same close; a next-close
  lag and a next-open execution (ETFs) are reported as sensitivity. V4-V6 are known in advance.
Costs: 3 bps per side on every change of exposure. No cash interest credited while flat.
Selection rule (frozen): chosen = highest mean discovery Sharpe over ES/NQ/YM. It PASSES only if, in
  confirmation on ES, Bonferroni(x8) p of the Newey-West t of daily net return < 0.05 AND Sharpe > buy&hold.
  It is a PROFIT edge only if confirmation CAGR > buy&hold CAGR as well.
"""
import math
import sys
import urllib.parse
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
CACHE = ROOT / "data" / "hunt_F"
RES = ROOT / "results"
COST = 3e-4
FIN = 2e-4
NVAR = 8
FUT = {"ES": "ES=F", "NQ": "NQ=F", "YM": "YM=F", "RTY": "RTY=F"}
ETFS = ["SPY", "QQQ", "IWM"]
PERIODS = {"disc": ("2000-01-01", "2011-12-31"), "conf": ("2012-01-01", "2023-12-31"),
           "pre2009": ("2000-01-01", "2008-12-31"), "2009-16": ("2009-01-01", "2016-12-31"),
           "2017-23": ("2017-01-01", "2023-12-31"), "lock": ("2024-01-01", "2099-01-01")}
VARS = ["V1_RSI2_200", "V2_RSI2_unc", "V3_3down", "V4_TOM", "V5_preHol", "V6_DOW", "V7_V1orV4", "V8_1x+V1"]


def nyse_holidays():
    from pandas.tseries.holiday import (AbstractHolidayCalendar, GoodFriday, Holiday, USLaborDay, USMartinLutherKingJr,
                                        USMemorialDay, USPresidentsDay, USThanksgivingDay, nearest_workday)

    class Cal(AbstractHolidayCalendar):
        rules = [Holiday("NY", month=1, day=1, observance=nearest_workday), USMartinLutherKingJr, USPresidentsDay,
                 GoodFriday, USMemorialDay,
                 Holiday("Jun", month=6, day=19, start_date="2022-01-01", observance=nearest_workday),
                 Holiday("Jul4", month=7, day=4, observance=nearest_workday), USLaborDay, USThanksgivingDay,
                 Holiday("Xmas", month=12, day=25, observance=nearest_workday)]
    return Cal().holidays("1999-01-01", "2027-12-31")


HOLS = nyse_holidays()


def rsi2(c):
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=0.5, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=0.5, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan)).fillna(np.inf)


def state(entry, exit_):
    pos = np.zeros(len(entry))
    on = 0
    for i, (e, x) in enumerate(zip(entry.values, exit_.values)):
        if on and x:
            on = 0
        elif not on and e:
            on = 1
        pos[i] = on
    return pd.Series(pos, index=entry.index)


def signals(c, dow_pick):
    """pos[t] = exposure held from close t to close t+1 (decided at close t)."""
    idx = c.index
    r2, s5, s200 = rsi2(c), c.rolling(5).mean(), c.rolling(200).mean()
    ex = c > s5
    v1 = state((r2 < 10) & (c > s200), ex)
    v2 = state((r2 < 10) & s200.notna(), ex)
    dn = c < c.shift(1)
    v3 = state(dn & dn.shift(1, fill_value=False) & dn.shift(2, fill_value=False) & s200.notna(), c > c.shift(1))
    ym = pd.Series(idx.year * 12 + idx.month, index=idx)
    first_n = ym.groupby(ym).cumcount()  # 0-based trading day of month
    last = ym != ym.shift(-1)
    held = (first_n < 3) | last  # day whose return is held
    held.iloc[-1] = first_n.iloc[-1] < 3
    v4 = held.shift(-1, fill_value=False).astype(float)
    nxt = pd.Series(idx, index=idx).shift(-1)
    # day d is pre-holiday if a NYSE holiday lies strictly between d and the next trading day (or is that day)
    hol = pd.Series(False, index=idx)
    pos_h = np.searchsorted(idx.values, HOLS.values, side="left") - 1
    for p, h in zip(pos_h, HOLS):
        if 0 <= p < len(idx) and (h - idx[p]).days <= 4:
            hol.iloc[p] = True
    v5 = hol.shift(-1, fill_value=False).astype(float)
    wd = pd.Series(idx.day_of_week, index=idx)
    v6 = (wd.shift(-1) == dow_pick).astype(float)
    v7 = np.maximum(v1, v4)
    v8 = 1 + v1
    for s in (v4, v5, v6):
        s[s200.isna()] = 0
    v7 = v7.where(s200.notna(), 0)
    return dict(zip(VARS, [v1, v2, v3, v4, v5, v6, v7, v8]))


def net_returns(pos, r, base=0.0):
    prev = pos.shift(1).fillna(base)
    return prev * r - COST * (pos - prev).abs() - FIN * (prev - 1).clip(lower=0)


def nw_t(x, lag=5):
    x = np.asarray(x, float)
    n = len(x)
    if n < 30 or x.std() == 0:
        return np.nan
    e = x - x.mean()
    v = (e @ e) / n
    for k in range(1, lag + 1):
        v += 2 * (1 - k / (lag + 1)) * (e[k:] @ e[:-k]) / n
    return x.mean() / math.sqrt(max(v, 1e-18) / n)


def pval(t):
    return float("nan") if t != t else math.erfc(abs(t) / math.sqrt(2))


def stats(net, r, pos, base=0.0):
    """net, r, pos already sliced to the period. Trades = runs of pos > base."""
    n = len(net)
    if n < 60:
        return None
    yrs = n / 252
    eq = (1 + net).cumprod()
    bh = (1 + r).cumprod()
    act = (pos.shift(1).fillna(base) > base)
    on = pos > base
    tid = (on & ~on.shift(1, fill_value=False)).cumsum()[on]
    # trade pnl: net return earned on the days after each on-day (shift), incl. costs at entry/exit
    extra = net - base * r
    held = act
    grp = (held & ~held.shift(1, fill_value=False)).cumsum()[held]
    tr = extra[held].groupby(grp).sum()
    sd = net.std()
    out = {"days": n, "trades": len(tr), "bps_trade": 1e4 * tr.mean() if len(tr) else np.nan,
           "t_trade": tr.mean() / tr.std() * math.sqrt(len(tr)) if len(tr) > 5 and tr.std() > 0 else np.nan,
           "win%": 100 * (tr > 0).mean() if len(tr) else np.nan,
           "tim%": 100 * held.mean(), "cagr%": 100 * (eq.iloc[-1] ** (1 / yrs) - 1),
           "sharpe": net.mean() / sd * math.sqrt(252) if sd > 0 else np.nan,
           "maxdd%": 100 * (eq / eq.cummax() - 1).min(), "t_nw": nw_t(net), "t_act_nw": nw_t(net - r),
           "bh_cagr%": 100 * (bh.iloc[-1] ** (1 / yrs) - 1), "bh_sharpe": r.mean() / r.std() * math.sqrt(252),
           "bh_maxdd%": 100 * (bh / bh.cummax() - 1).min(),
           "bps_day_in": 1e4 * extra[held].mean() if held.any() else np.nan, "bh_bps_day": 1e4 * r.mean()}
    out["p_bonf"] = min(1.0, NVAR * pval(out["t_nw"]))
    _ = tid
    return out


def sl(s, per):
    a, b = PERIODS[per]
    return s.loc[a:b]


def md(df, fmt="{:.2f}"):
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, row in df.iterrows():
        lines.append("| " + " | ".join((fmt.format(v) if isinstance(v, (float, np.floating)) else str(v)) for v in row) + " |")
    return "\n".join(lines)


def load_etf():
    p = CACHE / "etf_daily.csv"
    if not p.exists():
        import news_event_study as nes
        nes.LIM = nes.Limiter(25)
        rows, token = [], None
        while True:
            q = {"symbols": ",".join(ETFS), "timeframe": "1Day", "start": "2016-01-01T00:00:00Z",
                 "end": "2026-11-28T00:00:00Z", "limit": 10000, "adjustment": "all", "feed": "sip"}
            if token:
                q["page_token"] = token
            d = nes.get_json("https://data.alpaca.markets/v2/stocks/bars?" + urllib.parse.urlencode(q))
            for sy, bs in (d.get("bars") or {}).items():
                rows += [{"sym": sy, "d": b["t"][:10], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]} for b in bs]
            token = d.get("next_page_token")
            if not token:
                break
        CACHE.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows).to_csv(p, index=False)
    e = pd.read_csv(p, parse_dates=["d"])
    return {s: g.set_index("d").sort_index() for s, g in e.groupby("sym")}


def main():
    RES.mkdir(exist_ok=True)
    fut = pd.read_csv(ROOT / "data" / "cache_fut" / "closes.csv", index_col=0, parse_dates=True)
    series = {k: fut[v].dropna() for k, v in FUT.items()}
    etf = load_etf()
    L = []
    A = L.append
    A("# hunt_F - daily index mean reversion + calendar effects (long/flat)\n")
    A("Spec, variants, periods, costs and the selection rule were frozen in the docstring of `scripts/hunt_F.py` "
      "before computing. 8 variants, all reported. Costs 3 bps/side. Sharpe uses raw daily returns (no cash yield "
      "credited while flat; the Yahoo front-month splice behaves like the price index, ex-dividends).\n")

    # ---- roll artefact check: ES=F vs SPY daily returns 2016+
    es, spy = series["ES"].pct_change(), etf["SPY"]["c"].pct_change()
    j = pd.concat([es, spy], axis=1, keys=["es", "spy"]).dropna().loc["2016":"2023"]
    diff = j["es"] - j["spy"]
    roll = diff[(diff.index.month % 3 == 0) & (diff.index.day >= 8) & (diff.index.day <= 21)]
    A("## Data checks\n")
    A(f"- ES=F vs SPY daily returns 2016-2023: corr {j.corr().iloc[0, 1]:.3f}; diff std {1e4 * diff.std():.0f} bps "
      f"(futures 'close' is the 17:00 ET last trade, not the 16:00 cash close, so day-level differences are timing, "
      f"not rolls); largest |diff| {1e4 * diff.abs().max():.0f} bps on {diff.abs().idxmax().date()}; "
      f"mean diff in roll windows (8th-21st of Mar/Jun/Sep/Dec) {1e4 * roll.mean():.1f} bps/day vs "
      f"{1e4 * diff.mean():.1f} overall; days with |diff| > 100 bps: {(diff.abs() > 0.01).sum()}.")
    A(f"- Series start: " + ", ".join(f"{k} {s.index[0].date()}" for k, s in series.items())
      + ". RTY has no discovery data (starts 2017); it only appears in confirmation.")
    A("- Because the futures close differs from the ETF close, V1-V3 are re-run on SPY/QQQ/IWM cash closes 2016+ below.\n")

    # ---- V6 weekday pick on ES discovery
    r_es = sl(series["ES"].pct_change().dropna(), "disc")
    dow_tab = []
    for k, s in series.items():
        r = s.pct_change().dropna()
        for per in ("disc", "conf"):
            x = sl(r, per)
            if len(x) < 60:
                continue
            g = x.groupby(x.index.day_of_week)
            dow_tab.append({"idx": k, "period": per, **{["Mon", "Tue", "Wed", "Thu", "Fri"][d]: 1e4 * v for d, v in g.mean().items()}})
    dow_pick = int(r_es.groupby(r_es.index.day_of_week).mean().idxmax())
    A("## Day-of-week mean close-to-close return (bps, gross)\n")
    A(md(pd.DataFrame(dow_tab), "{:.1f}"))
    A(f"\nV6 trades the weekday chosen on ES discovery only: **{['Mon', 'Tue', 'Wed', 'Thu', 'Fri'][dow_pick]}**.\n")

    # ---- main grid
    rows, daily, lag_rows = [], {}, []
    for k, c in series.items():
        r = c.pct_change().fillna(0)
        sig = signals(c, dow_pick)
        valid = c.rolling(200).mean().notna()
        for v, pos in sig.items():
            base = 1.0 if v.startswith("V8") else 0.0
            net = net_returns(pos, r, base)[valid]
            daily[(k, v)] = (net, r[valid], pos[valid], base)
            for per in PERIODS:
                if per == "lock":
                    continue
                st = stats(sl(net, per), sl(r[valid], per), sl(pos[valid], per), base)
                if st:
                    rows.append({"idx": k, "variant": v, "period": per, **st})
            if v[:2] in ("V1", "V2", "V3"):
                pl = pos.shift(1).fillna(0)
                nl = net_returns(pl, r, 0.0)[valid]
                for per in ("disc", "conf"):
                    st = stats(sl(nl, per), sl(r[valid], per), sl(pl[valid], per), 0.0)
                    if st:
                        lag_rows.append({"idx": k, "variant": v + "_lag1", "period": per, **st})
    G = pd.DataFrame(rows)
    G.to_csv(RES / "hunt_F_grid.csv", index=False)
    pd.DataFrame(lag_rows).to_csv(RES / "hunt_F_lag1.csv", index=False)
    show = ["idx", "variant", "trades", "bps_trade", "t_trade", "tim%", "cagr%", "sharpe", "maxdd%", "t_nw", "p_bonf",
            "t_act_nw", "bh_cagr%", "bh_sharpe", "bh_maxdd%", "bps_day_in", "bh_bps_day"]
    for per, title in (("disc", "Discovery (< 2012)"), ("conf", "Confirmation (2012-2023)")):
        A(f"## {title} - all 8 variants, net of costs\n")
        A("`t_nw` = Newey-West(5) t of mean daily net return; `p_bonf` = its two-sided p x 8; `t_act_nw` = NW t of "
          "(strategy - buy&hold) daily; `bps_day_in` = net bps per day in market vs `bh_bps_day`.\n")
        A(md(G[G.period == per][show]))
        A("")

    # ---- selection (discovery only)
    D = G[(G.period == "disc") & G.idx.isin(["ES", "NQ", "YM"])].groupby("variant")["sharpe"].mean().sort_values(ascending=False)
    chosen = D.index[0]
    A("## Selection (discovery only)\n")
    A("Mean discovery Sharpe over ES/NQ/YM: " + ", ".join(f"{v} {s:.2f}" for v, s in D.items()) + f".\n\n**Chosen: {chosen}**\n")

    # ---- decay
    A("## Decay since publication (Connors 2009; calendar effects much older) - mean net bps per trade / per-trade t / Sharpe\n")
    dec = G[G.period.isin(["pre2009", "2009-16", "2017-23"]) & G.idx.isin(["ES", "NQ", "YM"])]
    piv = dec.pivot_table(index=["variant", "idx"], columns="period", values=["bps_trade", "t_trade", "sharpe"])
    piv = piv.reindex(columns=["pre2009", "2009-16", "2017-23"], level=1)
    piv.columns = [f"{a}_{b}" for a, b in piv.columns]
    A(md(piv.reset_index()))
    A("")

    # ---- lag sensitivity
    A("## Sensitivity: V1-V3 executed one close later (signal at close t, trade at close t+1)\n")
    A(md(pd.DataFrame(lag_rows)[["idx", "variant", "period", "trades", "bps_trade", "t_trade", "cagr%", "sharpe", "t_nw", "bh_sharpe"]]))
    A("")

    # ---- ETF replication + next-open execution + overnight/intraday (2016-2023 only; lockbox closed)
    erows, on_rows = [], []
    etf_daily = {}
    for s in ETFS:
        e = etf[s]
        c, o = e["c"], e["o"]
        r = c.pct_change().fillna(0)
        sig = signals(c, dow_pick)
        valid = c.rolling(200).mean().notna()
        oo = (o.shift(-1) / o - 1).fillna(0)  # open d -> open d+1
        for v in VARS[:3]:
            pos = sig[v]
            net = net_returns(pos, r)[valid]
            # next-open execution: exposure decided at close t is held open(t+1) -> open(t+2)
            po = pos.shift(1).fillna(0)
            prev = po
            neto = (po * oo - COST * (po - po.shift(1).fillna(0)).abs())[valid]
            etf_daily[(s, v)] = (net, r[valid], pos[valid], neto, po[valid])
            for nm, nn, pp in ((v + "@close", net, pos[valid]), (v + "@next_open", neto, None)):
                x = nn.loc["2017":"2023"]
                rr = r[valid].loc["2017":"2023"]
                if pp is not None:
                    st = stats(x, rr, pp.loc["2017":"2023"])
                else:
                    # shift po forward so stats' shift(1) aligns the holding flag with neto's day
                    st = stats(x, rr, po[valid].shift(-1).fillna(0).loc["2017":"2023"])
                erows.append({"etf": s, "variant": nm, **st})
            _ = prev
        on, intr = (o / c.shift(1) - 1).dropna(), (c / o - 1)
        for nm, x in (("overnight c->o", on), ("intraday o->c", intr), ("close->close", r)):
            x = x.loc["2016":"2023"]
            on_rows.append({"etf": s, "leg": nm, "mean_bps": 1e4 * x.mean(), "t_nw": nw_t(x), "ann%_gross": 100 * ((1 + x).prod() ** (252 / len(x)) - 1),
                            "sharpe_gross": x.mean() / x.std() * math.sqrt(252),
                            "ann%_net_6bps_rt": 100 * ((1 + x - (0 if nm == "close->close" else 2 * COST)).prod() ** (252 / len(x)) - 1)})
    E = pd.DataFrame(erows)
    E.to_csv(RES / "hunt_F_etf.csv", index=False)
    A("## ETF cash-close replication 2017-2023 (SPY/QQQ/IWM, Alpaca adjusted OHLC; needs 200 days so starts 2017)\n")
    A("`@next_open` = signal at the US close, traded at the next US open (15:30 CET - the only execution a UCITS-ETF "
      "investor can actually get, since Xetra/LSE are shut at the US close).\n")
    A(md(E[["etf", "variant", "trades", "bps_trade", "t_trade", "tim%", "cagr%", "sharpe", "maxdd%", "t_nw", "bh_cagr%", "bh_sharpe"]]))
    A("\n## Overnight vs intraday 2016-2023 (descriptive; counted in no selection)\n")
    A(md(pd.DataFrame(on_rows)))
    A("")

    # ---- lockbox: chosen only, looked at once
    A(f"## Chosen variant {chosen}: three periods vs buy&hold (lockbox 2024+ opened for this variant only)\n")
    crow, by = [], []
    for k in series:
        net, r, pos, base = daily[(k, chosen)]
        for per in ("disc", "conf", "lock"):
            st = stats(sl(net, per), sl(r, per), sl(pos, per), base)
            if st:
                crow.append({"idx": k, "period": per, **st})
        y = pd.DataFrame({"strat%": 100 * ((1 + net).groupby(net.index.year).prod() - 1),
                          "bh%": 100 * ((1 + r).groupby(r.index.year).prod() - 1)})
        y.insert(0, "idx", k)
        by.append(y.reset_index(names="year"))
    for s in ETFS:
        if (s, chosen) in etf_daily:
            net, r, pos, neto, po = etf_daily[(s, chosen)]
            st = stats(net.loc["2024":], r.loc["2024":], pos.loc["2024":])
            crow.append({"idx": s + "@close", "period": "lock", **st})
            st = stats(neto.loc["2024":], r.loc["2024":], po.shift(-1).fillna(0).loc["2024":])
            crow.append({"idx": s + "@next_open", "period": "lock", **st})
    C = pd.DataFrame(crow)
    C.to_csv(RES / "hunt_F_chosen.csv", index=False)
    A(md(C[["idx", "period", "trades", "bps_trade", "t_trade", "tim%", "cagr%", "sharpe", "maxdd%", "t_nw", "p_bonf", "t_act_nw",
            "bh_cagr%", "bh_sharpe", "bh_maxdd%", "bps_day_in", "bh_bps_day"]]))
    BY = pd.concat(by)
    BY.to_csv(RES / "hunt_F_byyear.csv", index=False)
    A("\n### By year, ES (strategy vs buy&hold, %)\n")
    A(md(BY[BY.idx == "ES"][["year", "strat%", "bh%"]], "{:.1f}"))
    ce = C[(C.idx == "ES") & (C.period == "conf")].iloc[0]
    ok = (ce["p_bonf"] < 0.05) and (ce["sharpe"] > ce["bh_sharpe"])
    A(f"\n## Mechanical verdict (frozen rule)\n\nES confirmation: t_nw {ce['t_nw']:.2f}, Bonferroni p {ce['p_bonf']:.3f}, "
      f"Sharpe {ce['sharpe']:.2f} vs B&H {ce['bh_sharpe']:.2f}, CAGR {ce['cagr%']:.1f}% vs B&H {ce['bh_cagr%']:.1f}% -> "
      f"{'PASS' if ok else 'FAIL'}; profit edge over buy&hold: {'YES' if ok and ce['cagr%'] > ce['bh_cagr%'] else 'NO'}.\n")
    A("## Reading (written after the run; no variant was added or changed)\n")
    A("- **No variant beats holding the index.** Every long/flat variant has confirmation CAGR of 0-7%/yr against "
      "10-18% for buy&hold, lower Sharpe on ES/NQ/YM, and a significantly NEGATIVE active return (t_act_nw about -2 to -3). "
      "None reaches the Bonferroni bar (|t| > 2.73) on daily net returns in discovery or confirmation.\n"
      "- **The mean-reversion effect is real per day in market but too small in total.** RSI(2)/3-down days earn 10-16 bps "
      "net per day held vs ~5 for the index, but the rule is invested only 8-19% of the time, so it gives up the drift.\n"
      "- **Decay:** V2 on ES earns 63 bps/trade before 2009, 39 in 2009-16, 33 in 2017-23 (per-trade t 2.1 -> 1.9 -> 1.3); "
      "roughly halved since publication, not gone. The 2024+ lockbox is strong (82 bps/trade, Sharpe 1.12) but still "
      "below buy&hold CAGR (11.2% vs 15.4%) and is one 3-year bull sample.\n"
      "- **It is fragile to execution.** One close later, V2 falls to Sharpe 0.15-0.30 and V3 to ~0. On ETF cash closes "
      "2017-23, trading at the next US open (the only fill a UCITS-ETF holder gets) cuts bps/trade by about half and "
      "leaves no t above 1.7. The edge lives in the last minutes before the US close, where EU UCITS venues are shut.\n"
      "- **V8 (1x, 2x on V1 signals)** shows confirmation CAGR 13.8% vs 11.9% on ES, but Sharpe 0.74 vs 0.75 and "
      "active t 1.5: that is ~1.12x average leverage, not skill. It was not the chosen variant and its lockbox was not opened.\n"
      "- **Calendar effects** (turn-of-month, pre-holiday, weekday): no per-trade t above 1.5 on ES in any period; "
      "Tuesday was a discovery artefact. Overnight vs intraday 2016-23: SPY/QQQ split roughly evenly, IWM is all "
      "overnight (t 2.9, uncorrected), and 6 bps/day of round-trip cost turns every leg negative.\n"
      "- Caveats: futures 'close' is the 17:00 ET last trade (Yahoo splice, rolls unadjusted); RTY has no discovery data; "
      "no cash yield credited while flat (worth ~0.8 x T-bill, i.e. 0-4%/yr, not enough to close the gap).\n")
    (RES / "hunt_F.md").write_text("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
