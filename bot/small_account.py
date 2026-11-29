"""Small-account ($5k) friction study: integer shares + per-order minimum commissions.

Wraps the existing engines without changing them: strategies are run frictionless (or with their usual costs),
then the trade list is REPLAYED on a compounding small account with integer sizing and minimum commissions.

A) Intraday noise-area on QQQ via CFD (UNVERIFIED cost model, IBKR UK): qty = floor(E * w / price) where
   w = trade notional / equity at entry in the frictionless run (= vol-target lev capped at 1x/2x/3x);
   commission max($1, rate*qty) per order (A1 rate $0.005, A2 $0.01), slippage $0.01/share/side, no financing.
   The daily loss limit / halts are taken from the frictionless path (approximation).
B) Daily Lite (bot.backtest, config.LITE, IB universe). Fractional run at the target capital; each trade is
   re-sized to floor(qty) and pays a per-order commission (B1 max($1.3, 0.05%), B2 $3.8 flat, UNVERIFIED) on
   top of the existing COST_PER_SIDE spread. P&L differences are applied on the equity curve at entry/exit dates
   (no re-optimisation of the freed cash -> slight approximation).
C) Passive: SPY buy-once and 60/40 SPY/IEF rebalanced yearly, integer shares, B1 commissions.

    python -m bot.small_account --out /abs/results/report_small_account.md
"""
import argparse
import math
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

MAIN = Path("/Users/jorge/Desktop/open_projects/Trading-bot")
CAPITAL = 5_000.0
KILL = 0.25


# ------------------------------------------------------------------------------------------- frictions
def commission(qty: float, notional: float, per_share: float = 0.0, minimum: float = 0.0,
               pct: float = 0.0) -> float:
    """Per-order commission: max(minimum, per_share*qty, pct*notional); 0 for qty == 0."""
    if qty <= 0:
        return 0.0
    return max(minimum, per_share * qty, pct * notional)


def int_qty(equity: float, weight: float, price: float) -> int:
    """floor(equity * weight / price), never negative."""
    if equity <= 0 or price <= 0 or weight <= 0:
        return 0
    return int(math.floor(equity * weight / price + 1e-9))


SCEN_A = {"A1": dict(per_share=0.005, minimum=1.0), "A2": dict(per_share=0.01, minimum=1.0)}
SCEN_B = {"B1": dict(minimum=1.3, pct=0.0005), "B2": dict(minimum=3.8)}
SLIP_A = 0.01


# ------------------------------------------------------------------------------------------- A: replay
def trade_weights(trades: pd.DataFrame, initial: float) -> pd.DataFrame:
    """Add w = notional / equity before entry for a FRICTIONLESS intraday trade list (pnl = gross)."""
    t = trades.reset_index(drop=True).copy()
    eq_before = initial + t["pnl"].cumsum().shift(1).fillna(0.0)
    t["w"] = t["notional"] / eq_before
    return t


def replay_intraday(trades: pd.DataFrame, sessions: pd.DatetimeIndex, capital: float, per_share: float,
                    minimum: float, slip: float = SLIP_A, integer: bool = True) -> pd.DataFrame:
    """Compound `capital` through trades (cols session, side, entry, exit, w). Returns daily DataFrame
    (ret, trades, cost [fraction of prior equity], gross [fraction], small [1 if a trade had qty<5])."""
    E = capital
    by = {}
    for r in trades.itertuples(index=False):
        by.setdefault(pd.Timestamp(r.session), []).append(r)
    rows = []
    for d in sessions:
        e0 = E
        n = cost = gross = 0.0
        small = 0
        for r in by.get(d, []):
            q = int_qty(E, r.w, r.entry) if integer else max(E * r.w / r.entry, 0.0)
            small |= int(q < 5)
            if q <= 0:
                continue
            pe, px = r.entry + r.side * slip, r.exit - r.side * slip
            c = commission(q, q * pe, per_share, minimum) + commission(q, q * px, per_share, minimum)
            g = r.side * q * (r.exit - r.entry)
            pnl = r.side * q * (px - pe) - c
            cost += c + q * 2 * slip
            gross += g
            E += pnl
            n += 1
            if E <= 0:
                E = 0.0
                break
        rows.append(dict(date=d, ret=E / e0 - 1 if e0 > 0 else 0.0, trades=n,
                         cost=cost / e0 if e0 > 0 else 0.0, gross=gross / e0 if e0 > 0 else 0.0,
                         small=small, traded=int(d in by), equity=E))
    return pd.DataFrame(rows).set_index("date")


def kill_hits(equity: pd.Series, dd: float = KILL) -> int:
    """Number of drawdown episodes reaching -dd (episode resets at a new equity high)."""
    peak, hit, n = -np.inf, False, 0
    for v in equity:
        if v > peak:
            peak, hit = v, False
        elif not hit and v <= peak * (1 - dd):
            n, hit = n + 1, True
    return n


def full_stats(daily: pd.DataFrame, capital: float) -> dict:
    from bot.intraday.walkforward import stats
    s = stats(daily)
    yrs = len(daily) / 252
    eq = capital * (1 + daily["ret"].fillna(0)).cumprod()
    s["gross_ann"] = float(daily["gross"].sum() / yrs) if "gross" in daily else np.nan
    s["small_pct"] = float(daily["small"].sum() / max(daily["traded"].sum(), 1)) if "small" in daily else 0.0
    s["yrs50"] = int((s["by_year"] >= 0.5).sum())
    s["kill"] = kill_hits(eq)
    s["final"] = float(eq.iloc[-1])
    return s


def viable(s: dict) -> bool:
    g = s["gross_ann"]
    return s["sharpe"] >= 0.5 and g > 0 and s["cost_drag"] < g / 3


# ------------------------------------------------------------------------------------------- A: runs
_BARS = None


def _init(bars):
    global _BARS
    _BARS = bars


def _job(job):
    from bot.intraday.backtest import Params, Costs, run_backtest, cost_scenarios
    from bot.intraday.walkforward import make_strategy, daily_from_run
    lab, cfg, lev, scen = job
    p = Params(leverage_cap=lev)
    costs = Costs(0.0, 0.0, 0.0) if scen == "free" else cost_scenarios()[scen]
    eq, tr = run_backtest(_BARS, make_strategy(cfg, "5m", lev), p, costs)
    return job[:1] + job[2:], daily_from_run(eq, tr, p.initial_equity), tr, eq.attrs.get("active")


def run_intraday(levs=(1, 2, 3), workers=None):
    from bot.intraday.data import load_bars
    from bot.intraday.walkforward import grid
    bars = load_bars("QQQ", "5m", str(MAIN / "data/intraday"))
    cfgs = grid("5m")["Noise-area"]
    jobs = [(lab, cfg, 1, "papel") for lab, cfg in cfgs.items()]
    jobs += [(lab, cfg, lev, "free") for lab, cfg in cfgs.items() for lev in levs]
    out = {}
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(bars,)) as ex:
        for key, daily, tr, act in ex.map(_job, jobs):
            out[key] = (daily, tr, act)
            print("  done", key, flush=True)
    sessions = pd.to_datetime(pd.Index(sorted(bars["session"].unique())))
    return out, list(cfgs), sessions


def intraday_trade_sets(out, labels, sessions, levs):
    """{(mode, lev): (trades_with_w, sessions_index)} for mode 'oos' (walk-forward stitched) and 'full'."""
    from bot.intraday.walkforward import windows, select
    years = sorted(set(sessions.year))
    wins = windows(years)
    chosen = {t: select({lab: out[(lab, 1, "papel")][0]["ret"] for lab in labels}, tr) for tr, t in wins}
    sets = {}
    for lev in levs:
        w = {lab: trade_weights(out[(lab, lev, "free")][1], 100_000.0) for lab in labels}
        parts = [w[lab][pd.to_datetime(w[lab]["session"]).dt.year == y] for y, lab in chosen.items()]
        oos_idx = sessions[sessions.year >= min(chosen)]
        sets[("oos", lev)] = (pd.concat(parts, ignore_index=True), oos_idx)
        lab = "lb14_chk30"
        act = out[(lab, lev, "free")][2]
        sets[("full", lev)] = (w[lab], sessions[sessions >= act[0]] if act is not None and len(act) else sessions)
    return sets, chosen


# ------------------------------------------------------------------------------------------- B
def load_lite(cache_dir=None):
    from bot import config
    from bot.data import load_prices
    from bot.indicators import add_indicators
    from bot.validation import ib_tickers
    p = config.LITE
    raw = load_prices(ib_tickers(), config.START_DATE, cache_dir=str(cache_dir or MAIN / "data/cache"))
    return {t: add_indicators(df, p) for t, df in raw.items()}, p


def lite_small(res_equity: pd.Series, trades: pd.DataFrame, minimum: float = 0.0, pct: float = 0.0,
               integer: bool = True) -> tuple[pd.Series, dict]:
    """Adjust a fractional Lite equity curve for floor(qty) and per-order commissions.
    Entry order commission charged at entry_date, exit at exit_date; fractional P&L removed at exit_date.
    Partial closes of the same position share one entry order."""
    from bot.backtest import _cost_rate
    adj = pd.Series(0.0, index=res_equity.index)
    n_orders = 0
    tot_comm = 0.0
    seen = {}
    total_q = trades.groupby(["ticker", "entry_date"])["qty"].transform("sum") if len(trades) else None
    for i, r in enumerate(trades.itertuples(index=False)):
        key = (r.ticker, r.entry_date)
        q_full = float(total_q.iloc[i])
        frac = r.qty / q_full if q_full > 0 else 0.0
        qi_full = math.floor(q_full + 1e-9) if integer else q_full
        qi = qi_full * frac
        if key not in seen:
            seen[key] = True
            if qi_full > 0:
                c = commission(qi_full, qi_full * r.entry_price, minimum=minimum, pct=pct)
                adj[adj.index >= pd.Timestamp(r.entry_date)] -= c
                n_orders += 1
                tot_comm += c
        rate = _cost_rate(r.ticker)
        pnl_unit = (r.exit_price - r.entry_price) - rate * (r.exit_price + r.entry_price)
        delta = (qi - r.qty) * pnl_unit
        c = commission(qi, qi * r.exit_price, minimum=minimum, pct=pct) if qi > 0 else 0.0
        n_orders += int(qi > 0)
        tot_comm += c
        adj[adj.index >= pd.Timestamp(r.exit_date)] += delta - c
    eq = res_equity + adj
    return eq, dict(orders=n_orders, comm=tot_comm)


def eq_stats(eq: pd.Series, extra_cost: float = 0.0) -> dict:
    """Stats from an equity curve (calendar-year based); cost drag = extra_cost / mean equity / years."""
    from bot.metrics import compute_stats
    eq = eq.dropna()
    s = compute_stats(eq, None)
    r = eq.pct_change().dropna()
    yrs = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    s["se"] = float(np.sqrt((1 + 0.5 * s["sharpe"] ** 2) / yrs))
    s["kill"] = kill_hits(eq)
    yr = (1 + r).groupby(r.index.year).prod() - 1
    s["yrs50"] = int((yr >= 0.5).sum())
    s["cost_drag"] = float(extra_cost / eq.mean() / yrs)
    s["yrs"] = yrs
    s["final"] = float(eq.iloc[-1])
    return s


def run_lite_at(frames, p, capital, scen, start=None):
    from bot import backtest
    res = backtest.run_backtest(frames, p, start=start, initial_capital=capital)
    if scen == "free":
        return res.equity, dict(orders=2 * len(res.trades), comm=0.0), res
    eq, info = lite_small(res.equity, res.trades, **SCEN_B[scen])
    return eq, info, res


def lite_gross_drag(res, capital_eq, info):
    """Approx gross annual return (fractional, before spread) and total cost drag (spread + commission)."""
    from bot.backtest import _cost_rate
    t = res.trades
    spread = float(sum(_cost_rate(r.ticker) * r.qty * (r.entry_price + r.exit_price) for r in t.itertuples()))
    eq = res.equity
    yrs = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    drag = (spread + info["comm"]) / capital_eq.mean() / yrs
    net = float((capital_eq.iloc[-1] - capital_eq.iloc[0]) / capital_eq.mean() / yrs)
    return net + drag, drag


# ------------------------------------------------------------------------------------------- C
def passive(capital, start, end=None, weights=None, minimum=1.3, pct=0.0005, cache_dir=None):
    """Integer-share passive portfolio on daily closes; rebalanced on the first trading day of each year
    (only if weights has > 1 asset). Commission per order max(minimum, pct*notional)."""
    weights = weights or {"SPY": 1.0}
    cd = Path(cache_dir or MAIN / "data/cache")
    px = pd.DataFrame({t: pd.read_csv(cd / f"{t}.csv", index_col=0, parse_dates=True)["close"]
                       for t in weights}).dropna().loc[start:end]
    cash, q, eq, comm = capital, {t: 0 for t in weights}, {}, 0.0
    yr = None
    for d, row in px.iterrows():
        if yr is None or (d.year != yr and len(weights) > 1):
            yr = d.year
            tot = cash + sum(q[t] * row[t] for t in weights)
            for t, w in sorted(weights.items(), key=lambda kv: kv[1]):   # sells first not needed: fine
                tgt = int_qty(tot * 0.995, w, row[t])
                dq = tgt - q[t]
                if dq:
                    c = commission(abs(dq), abs(dq) * row[t], minimum=minimum, pct=pct)
                    cash -= dq * row[t] + c
                    comm += c
                    q[t] = tgt
        eq[d] = cash + sum(q[t] * row[t] for t in weights)
    return pd.Series(eq), comm


# ------------------------------------------------------------------------------------------- report
def fmt_a(name, s):
    return (f"| {name} | {s['cagr']:+.1%} | {s['sharpe']:.2f} ± {s['se']:.2f} | {s['max_dd']:.1%} | "
            f"{s['cost_drag']:.1%} | {s['gross_ann']:+.1%} | {s['small_pct']:.0%} | {s['yrs50']} | {s['kill']} | "
            f"${s['final']:,.0f} |")


def fmt_b(name, s, orders_yr):
    return (f"| {name} | {s['cagr']:+.1%} | {s['sharpe']:.2f} ± {s['se']:.2f} | {s['max_dd']:.1%} | "
            f"{s['cost_drag']:.1%} | {orders_yr:.0f} | {s['yrs50']} | {s['kill']} | ${s['final']:,.0f} |")


SWEEP = (2_500, 5_000, 10_000, 15_000, 25_000, 50_000)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(MAIN / "results/report_small_account.md"))
    ap.add_argument("--workers", type=int, default=None)
    a = ap.parse_args(argv)
    t0 = time.time()
    levs = (1, 2, 3)
    L = ["# Small account ($5,000): do the strategies survive frictions?", "",
         "All broker cost figures are **UNVERIFIED** assumptions (IBKR UK, FCA 5:1 cap for ETF CFDs). "
         "Method: strategies run with the unchanged engines; trades replayed on a compounding account with "
         "integer shares and per-order minimum commissions (see `bot/small_account.py` docstring).", ""]
    summary = []

    # ---------------- A
    out, labels, sessions = run_intraday(levs, a.workers)
    sets, chosen = intraday_trade_sets(out, labels, sessions, levs)
    L += ["## A) Intraday noise-area, QQQ CFD", "",
          "Walk-forward OOS 2019-2026: train 3y / test 1y, selection = best train Sharpe at 1x with 'papel' "
          "costs (as `bot.intraday.walkforward`). Full sample = lb14_chk30. Slippage $0.01/share/side; "
          "A1 = $0.005/sh min $1/order, A2 = $0.01/sh min $1/order; 'frac' = fractional shares, $0.005/sh, "
          "no minimum (reference). Lev = cap on the vol-target leverage (2%/vol14).", "",
          "Chosen configs: " + ", ".join(f"{y}: {l}" for y, l in chosen.items()), "",
          "Cost drag = costs (commission+slippage) / prior equity, per year. Gross = P&L before costs / "
          "prior equity, per year. '<5 sh' = share of signal days where the integer position was < 5 shares. "
          "'Yrs>=50%' = calendar years with return >= +50%. Kill = drawdown episodes reaching -25%.", ""]
    hdr = ("| Run | CAGR | Sharpe ± SE | MaxDD | Cost drag/yr | Gross/yr | <5 sh | Yrs>=50% | Kill -25% | "
           "Final |\n|---|---|---|---|---|---|---|---|---|---|")
    a_stats = {}
    for mode in ("oos", "full"):
        L += [f"### {'Walk-forward OOS' if mode == 'oos' else 'Full sample'} at $5,000", "", hdr]
        for lev in levs:
            tr, idx = sets[(mode, lev)]
            for sc in ("frac", "A1", "A2"):
                kw = dict(per_share=0.005, minimum=0.0, integer=False) if sc == "frac" else dict(SCEN_A[sc])
                d = replay_intraday(tr, idx, CAPITAL, **kw)
                s = full_stats(d, CAPITAL)
                a_stats[(mode, lev, sc)] = s
                L.append(fmt_a(f"{lev}x {sc}", s))
        L.append("")
    L += ["### Capital sweep, A1, walk-forward OOS", "",
          "| Capital | Lev | CAGR | Sharpe | Cost drag/yr | Gross/yr | <5 sh | Viable (S>=0.5 & drag<gross/3) |",
          "|---|---|---|---|---|---|---|---|"]
    a_min = {}
    for lev in levs:
        tr, idx = sets[("oos", lev)]
        for cap in SWEEP:
            s = full_stats(replay_intraday(tr, idx, cap, **SCEN_A["A1"]), cap)
            v = viable(s)
            if v and lev not in a_min:
                a_min[lev] = cap
            L.append(f"| ${cap:,} | {lev}x | {s['cagr']:+.1%} | {s['sharpe']:.2f} | {s['cost_drag']:.1%} | "
                     f"{s['gross_ann']:+.1%} | {s['small_pct']:.0%} | {'yes' if v else 'no'} |")
    L.append("")

    # ---------------- B
    frames, p = load_lite()
    L += ["## B) Daily Lite (config.LITE, IB universe)", "",
          "Fractional run at $5k, then floor(qty) per position and per-order commission: B1 = max($1.3, 0.05%), "
          "B2 = $3.8 flat; spread COST_PER_SIDE (5 bp) kept. 'free' = fractional, spread only, no commission. "
          "Cost drag = (spread + commissions) / mean equity per year.", "",
          "| Run | CAGR | Sharpe ± SE | MaxDD | Cost drag/yr | Orders/yr | Yrs>=50% | Kill -25% | Final |",
          "|---|---|---|---|---|---|---|---|---|"]
    b_stats = {}
    for per, start in (("2016-2026", None), ("2019-2026", "2019-01-01")):
        for sc in ("free", "B1", "B2"):
            eq, info, res = run_lite_at(frames, p, CAPITAL, sc, start)
            gross, drag = lite_gross_drag(res, eq, info)
            s = eq_stats(eq)
            s["cost_drag"], s["gross_ann"] = drag, gross
            b_stats[(per, sc)] = s
            L.append(fmt_b(f"{per} {sc}", s, info["orders"] / s["yrs"]))
    L += ["", "### Capital sweep, B1, 2016-2026", "",
          "| Capital | CAGR | Sharpe | Cost drag/yr | Gross/yr | Viable |", "|---|---|---|---|---|---|"]
    b_min = None
    for cap in SWEEP:
        eq, info, res = run_lite_at(frames, p, cap, "B1")
        gross, drag = lite_gross_drag(res, eq, info)
        s = eq_stats(eq)
        s["cost_drag"], s["gross_ann"] = drag, gross
        v = viable(s)
        b_min = b_min or (cap if v else None)
        L.append(f"| ${cap:,} | {s['cagr']:+.1%} | {s['sharpe']:.2f} | {drag:.1%} | {gross:+.1%} | "
                 f"{'yes' if v else 'no'} |")
    L.append("")

    # ---------------- C
    L += ["## C) Passive baselines at $5k (integer shares, B1 commissions)", "",
          "| Portfolio | Period | CAGR | Sharpe ± SE | MaxDD | Commissions total | Final |", "|---|---|---|---|---|---|---|"]
    c_stats = {}
    for name, w in (("SPY buy once", {"SPY": 1.0}), ("60/40 SPY/IEF yearly", {"SPY": 0.6, "IEF": 0.4})):
        for per, start in (("2016-2026", "2016-01-01"), ("2019-2026", "2019-01-01")):
            eq, comm = passive(CAPITAL, start, weights=w)
            s = eq_stats(eq)
            c_stats[(name, per)] = s
            L.append(f"| {name} | {per} | {s['cagr']:+.1%} | {s['sharpe']:.2f} ± {s['se']:.2f} | "
                     f"{s['max_dd']:.1%} | ${comm:,.2f} | ${s['final']:,.0f} |")
    L.append("")

    # ---------------- D
    L += ["## D) ¿Qué funciona con 5.000 $?", "",
          "| Opción | Periodo | CAGR | Sharpe ± SE | MaxDD | Cost drag/yr | Viable a $5k |", "|---|---|---|---|---|---|---|"]

    def drow(n, per, s, v):
        L.append(f"| {n} | {per} | {s['cagr']:+.1%} | {s['sharpe']:.2f} ± {s['se']:.2f} | {s['max_dd']:.1%} | "
                 f"{s.get('cost_drag', 0):.1%} | {v} |")
    for lev in levs:
        for sc in ("A1", "A2"):
            s = a_stats[("oos", lev, sc)]
            drow(f"A noise-area CFD {lev}x {sc}", "OOS 2019-26", s, "sí" if viable(s) else "no")
    for sc in ("free", "B1", "B2"):
        s = b_stats[("2019-2026", sc)]
        drow(f"B Lite {sc}", "2019-26", s, "sí" if viable(s) else "no")
    for (n, per), s in c_stats.items():
        if per == "2019-2026":
            s = dict(s, cost_drag=0.0)
            drow(f"C {n}", per, s, "sí (referencia)")
    L += ["", "Minimum viable capital (Sharpe >= 0.5 and cost drag < 1/3 gross), swept " +
          ", ".join(f"${c:,}" for c in SWEEP) + ":", "",
          *[f"- A1 {lev}x: {('$%s' % format(a_min[lev], ',')) if lev in a_min else 'not viable up to $50k'}"
            for lev in levs],
          f"- B1: {('$%s' % format(b_min, ',')) if b_min else 'not viable up to $50k'}", ""]
    summary.append((a_min, b_min))
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text("\n".join(L) + "\n")
    print("wrote", a.out, f"{time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
