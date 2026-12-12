"""paperbook: forward PAPER ledger of two frozen strategies. NEVER places orders, never talks to a broker:
the only network use is Alpaca market-data GET requests (via bot.gapwatch.api, credentials from env/.env.alpaca).

  python -m bot.paperbook run [--date YYYY-MM-DD] [--db data/paperbook/paper.db]
  python -m bot.paperbook backfill --start YYYY-MM-DD --end YYYY-MM-DD
  python -m bot.paperbook report [--include-replay]            (see docs/paperbook.md)

CORE = Nasdaq-100 volatility target (bot.voltarget) on QQQ/TQQQ. INTRADAY = bot.intraday.backtest.NoiseArea on QQQ
5-min bars through the existing run_backtest. Rows are append-only (triggers) and hash-chained; replay rows
(computed after the fact) are flagged and excluded from verdicts unless --include-replay.
"""
import argparse
import dataclasses
import hashlib
import inspect
import json
import math
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from bot import gapwatch as gw
from bot import voltarget as vt
from bot.intraday import backtest as bt, costs as co
from bot.intraday.backtest import NoiseArea, Params, run_backtest
from bot.intraday.costs import micro_costs
from bot.intraday.data import COLS, NY, regular_session

PARAMS = {
    "start_equity": 10_000.0, "core_cost_bps": 5.0, "core_dd_flag": 0.40, "feed": "sip", "adjustment": "all",
    "history_sessions": 30, "fetch_days": 60, "close_delay_min": 20, "feed_delay_min": 16,
    "intraday_leverage_cap": 2.0, "intraday_strategy": "NoiseArea() defaults", "intraday_costs": "micro_costs(1 tick)",
    # pre-registered intraday criteria (frozen)
    "kill_min_sessions": 60, "kill_cum_loss": -0.08, "kill_bps_sessions": 250, "pass_sessions": 775, "pass_t": 2.0,
}
RULE_VERSION = "2"
DB = "data/paperbook/paper.db"
_SRC = [Path(m.__file__) for m in (bt, co, vt)]


def params_hash() -> str:
    """Covers PARAMS, the numeric defaults of the engine/strategy/costs/voltarget and the source text of the engine files."""
    na = {k: v.default for k, v in inspect.signature(NoiseArea.__init__).parameters.items() if v.default is not inspect._empty}
    frozen = dict(params=PARAMS, noise=na, engine=dataclasses.asdict(Params()), costs=dataclasses.asdict(micro_costs()),
                  vt=[vt.TARGET_VOL, vt.WINDOW, vt.MAX_LEV, vt.max_lev()], rule=RULE_VERSION,
                  src={f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in _SRC})
    return hashlib.sha256(json.dumps(frozen, sort_keys=True, default=str).encode()).hexdigest()


def check_frozen(db):
    for t in TABLES:
        r = db.execute(f"SELECT params_hash FROM {t} WHERE replay=0 ORDER BY id LIMIT 1").fetchone()
        if r and r[0] != params_hash():
            raise SystemExit(f"frozen parameters/code changed since the first forward row of {t} (params_hash differs): refusing")


# ---------------- ledger ----------------
TABLES = {
    "core": ["session_date", "replay", "late", "params_hash", "qqq_close", "tqqq_close", "equity", "bench", "v1", "v3", "day_ret",
             "cost", "lev", "pending_json", "last_rebal"],
    "intraday": ["session_date", "replay", "late", "params_hash", "equity", "day_ret", "pnl", "n_trades", "trades_json"],
}
TEXT = {"session_date", "params_hash", "pending_json", "last_rebal", "trades_json"}
SCHEMA = "".join(
    f"CREATE TABLE IF NOT EXISTS {t}(id INTEGER PRIMARY KEY, " + ", ".join(c + (" TEXT" if c in TEXT else " INTEGER" if c in ("replay", "late", "n_trades") else " REAL") for c in cols)
    + ", prev_hash TEXT, row_hash TEXT, UNIQUE(session_date, replay));"
    + "".join(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{o.lower()} BEFORE {o} ON {t} BEGIN SELECT RAISE(ABORT, 'append-only'); END;"
              for o in ("UPDATE", "DELETE")) for t, cols in TABLES.items())


def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def append(db, table, content: dict, commit=True):
    last = db.execute(f"SELECT row_hash FROM {table} ORDER BY id DESC LIMIT 1").fetchone()
    prev = last[0] if last else ""
    cols = TABLES[table]
    db.execute(f"INSERT INTO {table}({','.join(cols)},prev_hash,row_hash) VALUES({','.join('?' * len(cols))},?,?)",
               [content[c] for c in cols] + [prev, gw.row_hash(prev, content)])
    if commit:
        db.commit()


def verify_chain(db, table):
    """First broken row id, or None."""
    prev = ""
    for r in db.execute(f"SELECT * FROM {table} ORDER BY id"):
        if r["prev_hash"] != prev or r["row_hash"] != gw.row_hash(prev, {c: r[c] for c in TABLES[table]}):
            return r["id"]
        prev = r["row_hash"]
    return None


# ---------------- data (Alpaca market-data GET only; free feed, ~15 min delayed, irrelevant after the close) ----------------
def _fetch(symbol, tf, start, end) -> pd.DataFrame:
    d = gw.paged(f"{gw.DATA}/v2/stocks/bars", {"symbols": symbol, "timeframe": tf, "start": gw.rfc(start), "end": gw.rfc(end),
                 "limit": 10000, "adjustment": PARAMS["adjustment"], "feed": PARAMS["feed"]}, "bars")
    rows = d.get(symbol) or []
    if not rows:
        return pd.DataFrame(columns=COLS)
    df = pd.DataFrame(rows)
    idx = pd.DatetimeIndex(pd.to_datetime(df["t"], utc=True))
    return pd.DataFrame({"open": df["o"].values, "high": df["h"].values, "low": df["l"].values, "close": df["c"].values,
                         "volume": df["v"].values}, index=idx)


def fetch_daily(symbol, start, end) -> pd.Series:
    """Adjusted daily closes indexed by session date (python date)."""
    df = _fetch(symbol, "1Day", start, end)
    return pd.Series(df["close"].values, index=[t.tz_convert(NY).date() for t in df.index], dtype=float)


def fetch_5m(symbol, start, end) -> pd.DataFrame:
    return _fetch(symbol, "5Min", start, end)


def complete_sessions(reg: pd.DataFrame) -> set:
    """Sessions (regular_session frame) whose first bar is the open and last bar is close-5min (calendar-aware, half days)."""
    return {s for s, g in reg.groupby("session")
            if g.index[0] == g["session_open"].iloc[0] and g.index[-1] == g["session_close"].iloc[0] - pd.Timedelta(minutes=5)}


def feed_limit(now: pd.Timestamp) -> pd.Timestamp:
    return now - pd.Timedelta(minutes=PARAMS["feed_delay_min"])


def bars_5m(symbol, start: date, end: date, cache_dir, now) -> pd.DataFrame:
    """Raw 5-min bars of COMPLETE sessions in [start, end], cached as CSV. Always fetches from the cached max timestamp
    (or the window start) up to now-16min; incomplete sessions are never cached nor returned."""
    path = Path(cache_dir) / f"{symbol}_5m.csv"
    old = pd.read_csv(path, index_col=0, parse_dates=True) if path.exists() else pd.DataFrame(columns=COLS)
    if len(old):
        old.index = pd.DatetimeIndex(pd.to_datetime(old.index, utc=True))
    lo, hi = pd.Timestamp(start, tz=NY).tz_convert("UTC"), (pd.Timestamp(end, tz=NY) + timedelta(days=1)).tz_convert("UTC")
    lim = min(hi, feed_limit(now))
    frm = old.index.max() if len(old) and old.index.min() <= lo + timedelta(days=4) else lo
    if frm < lim:
        old = pd.concat([old, fetch_5m(symbol, frm, lim)])
    old = old[~old.index.duplicated(keep="last")].sort_index()
    if len(old):
        ok = complete_sessions(regular_session(old))
        old = old[[d in ok for d in old.index.tz_convert(NY).date]]
    path.parent.mkdir(parents=True, exist_ok=True)
    old.to_csv(path)
    return old[(old.index >= lo) & (old.index < hi)]


def session_bars(symbol, start, end, cache_dir, now) -> pd.DataFrame:
    raw = bars_5m(symbol, start, end, cache_dir, now)
    return regular_session(raw) if len(raw) else raw.assign(session=[], session_open=[], session_close=[])


# ---------------- calendar ----------------
def _cal():
    import exchange_calendars as xcals
    return xcals.get_calendar("XNYS")


def last_completed_session(now: pd.Timestamp) -> date:
    cal = _cal()
    day = pd.Timestamp(now.tz_convert(NY).date())
    for s in cal.sessions_in_range(day - pd.Timedelta(days=10), day)[::-1]:
        if cal.session_close(s) + pd.Timedelta(minutes=PARAMS["close_delay_min"]) <= now:
            return s.date()
    raise RuntimeError("no completed session found")


def next_session(d: date) -> date:
    return _cal().next_session(pd.Timestamp(d)).date()


def check_session(d: date, now: pd.Timestamp):
    if not _cal().is_session(pd.Timestamp(d)):
        raise SystemExit(f"{d} is not an NYSE trading session")
    if d > last_completed_session(now):
        raise SystemExit(f"{d} has not closed yet (+{PARAMS['close_delay_min']} min data delay)")


# ---------------- pure core math ----------------
def core_step(prev, closes: dict, d: date, qqq_hist, next_sess=None):
    """One CORE session. prev = last row's state dict or None; closes = {'QQQ': (prev_close, close), 'TQQQ': (...)};
    qqq_hist = QQQ closes up to and including d. Order: drift, fill pending at today's close (5 bps), then decide."""
    cost, fill = 0.0, None
    if prev is None:
        eq, bench, v1, v3, pending, last = PARAMS["start_equity"], PARAMS["start_equity"], 0.0, 0.0, None, None
    else:
        r1 = closes["QQQ"][1] / closes["QQQ"][0] - 1
        r3 = closes["TQQQ"][1] / closes["TQQQ"][0] - 1
        v1, v3 = prev["v1"] * (1 + r1), prev["v3"] * (1 + r3)
        eq = prev["equity"] - prev["v1"] - prev["v3"] + v1 + v3
        bench = prev["bench"] * (1 + r1)
        pending, last = prev["pending"], prev["last_rebal"]
        if pending:
            w1, w3 = pending["w"].get(vt.ONE_X, 0.0), pending["w"].get(vt.THREE_X, 0.0)
            e = eq
            for _ in range(30):                      # targets sized on equity AFTER cost (cash never < 0)
                cost = (abs(w1 * e - v1) + abs(w3 * e - v3)) * PARAMS["core_cost_bps"] / 1e4
                e = eq - cost
            t1, t3, eq = w1 * e, w3 * e, e
            v1, v3, fill, pending = t1, t3, pending, None
    if vt.is_rebalance_day(d, last, next_sess):
        L = vt.target_leverage(qqq_hist)
        if L is not None:
            pending, last = {"L": L, "w": vt.weights(L)}, d
    day_ret = 0.0 if prev is None else eq / prev["equity"] - 1
    return dict(equity=eq, bench=bench, v1=v1, v3=v3, pending=pending, last_rebal=last, cost=cost, day_ret=day_ret,
                lev=(v1 + 3 * v3) / eq if eq else 0.0)


def intraday_day(bars: pd.DataFrame, d: date, sleeve_equity: float):
    """(day_ret, pnl, trades) of session d from the existing engine on bars of sessions <= d."""
    b = bars[bars["session"] <= d]
    keep = sorted(b["session"].unique())[-PARAMS["history_sessions"]:]
    b = b[b["session"].isin(keep)]
    if not len(b) or b["session"].iloc[-1] != d:
        raise SystemExit(f"no 5-min bars for {d}")
    eqs, tr = run_backtest(b, NoiseArea(), Params(leverage_cap=PARAMS["intraday_leverage_cap"], initial_equity=sleeve_equity),
                           micro_costs())
    r = float(eqs.iloc[-1] / eqs.iloc[-2] - 1) if len(eqs) > 1 else 0.0
    out = []
    if len(tr):
        for _, t in tr[tr["session"] == d].iterrows():
            out.append(dict(entry_time=str(t["entry_date"]), exit_time=str(t["exit_date"]), side=int(t["side"]),
                            entry=float(t["entry"]), exit=float(t["exit"]), leverage=float(t["notional"] / eqs.iloc[-2]),
                            gross_bps=float(t["gross"] / t["notional"] * 1e4), net_bps=float(t["pnl"] / t["notional"] * 1e4),
                            reason=t["reason"]))
    return r, r * sleeve_equity, out


# ---------------- run ----------------
def _last(db, table, replay):
    return db.execute(f"SELECT * FROM {table} WHERE replay=? ORDER BY session_date DESC LIMIT 1", (replay,)).fetchone()


def _daily(a: date, b: date, now) -> dict:
    s, e = pd.Timestamp(a - timedelta(days=PARAMS["fetch_days"]), tz=NY), min(pd.Timestamp(b + timedelta(days=1), tz=NY), feed_limit(now))
    return {k: fetch_daily(k, s, e) for k in (vt.ONE_X, vt.THREE_X)}


def run_date(db, d: date, replay: bool, cache_dir=None, daily=None, bars=None, now=None) -> str:
    """Record session d in BOTH sleeves in one transaction; idempotent. `daily`/`bars` (regular-session frame) may be pre-fetched."""
    rp, ph, ds = int(replay), params_hash(), d.isoformat()
    now = now if now is not None else pd.Timestamp.now(tz="UTC")
    if db.execute("SELECT 1 FROM core WHERE session_date=? AND replay=?", (ds, rp)).fetchone():
        return f"{d} {'REPLAY ' if replay else ''}recorded: nothing new (already in ledger)"
    cache_dir = cache_dir or Path(db.execute("PRAGMA database_list").fetchone()[2]).parent
    crow, irow = _last(db, "core", rp), _last(db, "intraday", rp)
    if crow and crow["session_date"] > ds:
        raise SystemExit(f"{ds} is older than the last recorded {'replay' if rp else 'forward'} session {crow['session_date']}")
    if daily is None:
        daily = _daily(d, d, now)
    q, t3 = daily[vt.ONE_X], daily[vt.THREE_X]
    q, t3 = q[q.index <= d], t3[t3.index <= d]
    if d not in q.index or d not in t3.index:
        raise SystemExit(f"{d}: daily bar missing for QQQ/TQQQ (session incomplete or data not yet available); nothing recorded, rerun later")
    if bars is None:
        bars = session_bars("QQQ", d - timedelta(days=PARAMS["fetch_days"]), d, cache_dir, now)
    if d not in complete_sessions(bars[bars["session"] <= d]):
        raise SystemExit(f"{d}: 5-min session incomplete or missing (need 09:30 .. close-5min); nothing recorded, rerun later")
    closes, prev = {}, None
    if crow:
        pdate = date.fromisoformat(crow["session_date"])
        if pdate not in q.index or pdate not in t3.index:
            raise SystemExit(f"no daily bars for previous ledger session {pdate}")
        closes = {"QQQ": (q[pdate], q[d]), "TQQQ": (t3[pdate], t3[d])}
        prev = dict(crow, pending=json.loads(crow["pending_json"]) if crow["pending_json"] else None,
                    last_rebal=date.fromisoformat(crow["last_rebal"]) if crow["last_rebal"] else None)
    nxt = next_session(d)
    r = core_step(prev, closes, d, list(q.values), nxt)
    eq0 = irow["equity"] if irow else PARAMS["start_equity"]
    ir, pnl, trades = intraday_day(bars, d, eq0)
    late = int(now > _cal().session_open(pd.Timestamp(nxt)))
    try:
        append(db, "core", dict(session_date=ds, replay=rp, late=late, params_hash=ph, qqq_close=float(q[d]), tqqq_close=float(t3[d]),
               equity=r["equity"], bench=r["bench"], v1=r["v1"], v3=r["v3"], day_ret=r["day_ret"], cost=r["cost"], lev=r["lev"],
               pending_json=json.dumps(r["pending"]) if r["pending"] else "", last_rebal=r["last_rebal"].isoformat() if r["last_rebal"] else ""), commit=False)
        append(db, "intraday", dict(session_date=ds, replay=rp, late=late, params_hash=ph, equity=eq0 + pnl, day_ret=ir, pnl=pnl,
               n_trades=len(trades), trades_json=json.dumps(trades)), commit=False)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return f"{d} {'REPLAY ' if replay else ''}{'LATE ' if late else ''}recorded: core, intraday"


def sessions_between(a: date, b: date):
    return [s.date() for s in _cal().sessions_in_range(pd.Timestamp(a), pd.Timestamp(b))]


def _run_days(db, days, replay, cache, now):
    daily = _daily(days[0], days[-1], now)
    bars = session_bars("QQQ", days[0] - timedelta(days=PARAMS["fetch_days"]), days[-1], cache, now)
    return [run_date(db, d, replay, cache, daily, bars, now) for d in days]


def cmd_run(dbp, d=None, now=None):
    """No --date: every session after the last forward row up to the last completed one, in order (late rows flagged)."""
    now = now or pd.Timestamp.now(tz="UTC")
    last = last_completed_session(now)
    db = connect(dbp)
    check_frozen(db)
    cache = Path(dbp).parent
    if d is not None and d != last:
        check_session(d, now)
        return "\n".join(_run_days(db, [d], True, cache, now))
    prow = _last(db, "core", 0)
    if not prow:
        days = [last]
    elif prow["session_date"] >= last.isoformat():
        return f"nothing new: forward ledger is up to date through {prow['session_date']}"
    else:
        days = sessions_between(date.fromisoformat(prow["session_date"]), last)[1:]
    return "\n".join(_run_days(db, days, False, cache, now))


def cmd_backfill(dbp, a: date, b: date, now=None):
    now = now or pd.Timestamp.now(tz="UTC")
    db = connect(dbp)
    days = sessions_between(a, b)
    if not days:
        raise SystemExit("no sessions in range")
    check_session(days[-1], now)
    return _run_days(db, days, True, Path(dbp).parent, now)


# ---------------- report ----------------
def stats(rets, n_years_days=252):
    r = pd.Series(rets, dtype=float)
    n = len(r)
    if n < 2:
        return dict(n=n)
    eq = (1 + r).cumprod()
    sd = r.std()
    return dict(n=n, cum=eq.iloc[-1] - 1, ann=eq.iloc[-1] ** (n_years_days / n) - 1, vol=sd * math.sqrt(252),
                sharpe=r.mean() / sd * math.sqrt(252) if sd > 0 else float("nan"),
                mdd=(eq / eq.cummax() - 1).min(), t=r.mean() / sd * math.sqrt(n) if sd > 0 else 0.0)


def intraday_verdict(day_rets, bps_by_day, dates=None) -> str:
    """Frozen pre-registered rule, walked path-wise over forward sessions. The first session where a KILL condition holds
    is a permanent KILL; PASS is judged once, at session pass_sessions (t > pass_t)."""
    cum, nb, sb = 1.0, 0, 0.0
    for i, r in enumerate(day_rets, 1):
        cum *= 1 + r
        nb, sb = nb + len(bps_by_day[i - 1]), sb + sum(bps_by_day[i - 1])
        at = f"session {i}" + (f" ({dates[i - 1]})" if dates else "")
        if i >= PARAMS["kill_min_sessions"] and cum - 1 < PARAMS["kill_cum_loss"]:
            return f"KILL at {at} (cumulative net P&L below -8% after >= 60 sessions)"
        if i >= PARAMS["kill_bps_sessions"] and (sb / nb if nb else 0.0) <= 0:
            return f"KILL at {at} (mean net bps per trade <= 0 after >= 250 sessions)"
        if i == PARAMS["pass_sessions"] and stats(day_rets[:i])["t"] > PARAMS["pass_t"]:
            return f"PASS at {at} (>= 775 sessions and t > 2)"
    n = len(day_rets)
    if n < PARAMS["kill_min_sessions"]:
        return f"not enough data yet ({n}/{PARAMS['kill_min_sessions']} sessions)"
    return "NO PASS (t <= 2 at session 775; no kill)" if n >= PARAMS["pass_sessions"] else "UNDECIDED"


def _fmt(st):
    if st.get("n", 0) < 2:
        return "  too few sessions"
    return (f"  cum {st['cum']:+.2%}  ann {st['ann']:+.2%}  vol {st['vol']:.2%}  Sharpe {st['sharpe']:.2f}  maxDD {st['mdd']:.2%}")


def _section(db, rp, verdict) -> list:
    core = pd.DataFrame([dict(r) for r in db.execute("SELECT * FROM core WHERE replay=? ORDER BY session_date", (rp,))])
    intr = pd.DataFrame([dict(r) for r in db.execute("SELECT * FROM intraday WHERE replay=? ORDER BY session_date", (rp,))])
    out = ["CORE (Nasdaq-100 vol target; index beta with a volatility brake, no pass/fail)"]
    if len(core):
        br = core["bench"].pct_change().dropna()
        peak_dd = (core["equity"] / core["equity"].cummax() - 1).min()
        out += [f"  sessions {len(core)}  (late rows: {int(core['late'].sum())})",
                _fmt(stats(core["day_ret"].iloc[1:])), "  benchmark 1x QQQ:" + _fmt(stats(br)).strip(),
                f"  realised leverage mean {core['lev'].mean():.2f} last {core['lev'].iloc[-1]:.2f}  costs paid {core['cost'].sum():.2f}",
                f"  equity {core['equity'].iloc[-1]:.2f}  bench {core['bench'].iloc[-1]:.2f}"]
        if peak_dd < -PARAMS["core_dd_flag"]:
            out.append(f"  FLAG: drawdown from peak {peak_dd:.1%} exceeds {PARAMS['core_dd_flag']:.0%}")
    else:
        out.append("  no sessions")
    out.append("INTRADAY (noise-area momentum QQQ" + ("; pre-registered kill/pass rule)" if verdict else "; no verdict)"))
    if len(intr):
        by_day = [[t["net_bps"] for t in json.loads(js)] for js in intr["trades_json"]]
        bps = [b for d in by_day for b in d]
        best5, tot = intr["pnl"].nlargest(5).sum(), intr["pnl"].sum()
        out += [f"  sessions {len(intr)}  (late rows: {int(intr['late'].sum())})", _fmt(stats(intr["day_ret"])),
                f"  trades {len(bps)}  mean net {sum(bps) / len(bps):+.1f} bps  hit rate {sum(b > 0 for b in bps) / len(bps):.0%}"
                if bps else "  trades 0",
                "  share of P&L from best 5 days: " + (f"{best5 / tot:.0%}" if tot > 0 else "n/a (total P&L <= 0)")]
        if verdict:
            out.append("  verdict: " + intraday_verdict(list(intr["day_ret"]), by_day, list(intr["session_date"])))
    else:
        out.append("  no sessions" + ("\n  verdict: not enough data yet" if verdict else ""))
    return out


def report(db, include_replay=False) -> str:
    check_frozen(db)
    out = [f"paperbook report; params_hash {params_hash()[:12]}"]
    for t in TABLES:
        bad = verify_chain(db, t)
        n, h = db.execute(f"SELECT COUNT(*), COALESCE((SELECT row_hash FROM {t} ORDER BY id DESC LIMIT 1), '') FROM {t}").fetchone()
        out.append(f"chain {t}: " + ("OK" if bad is None else f"BROKEN at row {bad}"))
        out.append(f"ANCHOR {t} rows={n} last_row_hash={h}   <- keep this line OUTSIDE the db")
    out += ["", "=== FORWARD (the only series with a verdict) ==="] + _section(db, 0, True)
    if include_replay:
        out += ["", "=== REPLAY (computed after the fact, separate series, never mixed with forward) ==="] + _section(db, 1, False)
    out.append(f"\nFrozen rule: KILL if >= {PARAMS['kill_min_sessions']} fwd sessions and cum < {PARAMS['kill_cum_loss']:.0%}, or >= "
               f"{PARAMS['kill_bps_sessions']} sessions and mean net bps/trade <= 0 (first hit is permanent); PASS only if t > "
               f"{PARAMS['pass_t']:g} at forward session {PARAMS['pass_sessions']}. CORE: flag drawdown > {PARAMS['core_dd_flag']:.0%}.")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="bot.paperbook", description="forward paper ledger; no orders, data GET only")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--date", type=date.fromisoformat)
    b = sub.add_parser("backfill")
    b.add_argument("--start", type=date.fromisoformat, required=True)
    b.add_argument("--end", type=date.fromisoformat, required=True)
    p = sub.add_parser("report")
    p.add_argument("--include-replay", action="store_true")
    for s in (r, b, p):
        s.add_argument("--db", default=DB)
    a = ap.parse_args(argv)
    if a.cmd == "run":
        print(cmd_run(a.db, a.date))
    elif a.cmd == "backfill":
        print("\n".join(cmd_backfill(a.db, a.start, a.end)))
    else:
        print(report(connect(a.db), a.include_replay))


if __name__ == "__main__":
    main()
