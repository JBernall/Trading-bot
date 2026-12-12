from datetime import date

import numpy as np
import pandas as pd
import pytest

from bot import paperbook as pb
from bot import voltarget as vt
from bot.intraday.backtest import NoiseArea, Params, run_backtest
from bot.intraday.costs import micro_costs
from bot.intraday.data import regular_session

NOW = pd.Timestamp("2026-03-20 23:00", tz="UTC")


def sessions(n=45):
    return pb.sessions_between(date(2026, 1, 5), date(2026, 3, 20))[-n:]


def fake_5m(days):
    rng = np.random.default_rng(1)
    rows, px = [], 400.0
    for d in days:
        o = pd.Timestamp(f"{d} 09:30", tz="America/New_York")
        drift = rng.choice([-1, 1]) * 0.0004
        for i in range(78):
            px *= 1 + drift + rng.normal(0, 0.0006)
            rows.append((o + pd.Timedelta(minutes=5 * i), px * 0.9995, px * 1.001, px * 0.999, px, 1e5))
    df = pd.DataFrame(rows, columns=["t", "open", "high", "low", "close", "volume"]).set_index("t")
    df.index = df.index.tz_convert("UTC")
    return df


@pytest.fixture
def daily():
    days = sessions()
    q = pd.Series(400 * np.cumprod(1 + np.random.default_rng(2).normal(0.001, 0.01, len(days))), index=days)
    return {"QQQ": q, "TQQQ": q.iloc[0] / 10 * (q / q.iloc[0]) ** 3}


@pytest.fixture
def db(tmp_path, monkeypatch, daily):
    def f5(s, a, b):                                          # only data strictly before the requested end
        x = fake_5m(sessions())
        return x[(x.index >= a) & (x.index < b)]

    def fd(s, a, b):                                          # a daily bar exists only after that session's close
        return daily[s][[pb._cal().session_close(pd.Timestamp(d)) <= b for d in daily[s].index]]
    monkeypatch.setattr(pb, "fetch_5m", f5)
    monkeypatch.setattr(pb, "fetch_daily", fd)
    return pb.connect(tmp_path / "p.db")


def at(d, minutes=20):
    return pb._cal().session_close(pd.Timestamp(d)) + pd.Timedelta(minutes=minutes)


def test_core_rebalance_next_close_fill_and_costs():
    d0 = date(2026, 3, 13)                                    # Friday
    hist = [100 * 1.001 ** i for i in range(30)]               # ~zero vol -> cap leverage
    r0 = pb.core_step(None, {}, d0, hist)
    assert r0["equity"] == 10_000 and r0["pending"]["L"] == vt.max_lev() and r0["v1"] == 0
    prev = dict(r0, **{"equity": r0["equity"]})
    r1 = pb.core_step(prev, {"QQQ": (100, 101), "TQQQ": (50, 53)}, date(2026, 3, 16), hist)   # Monday fill
    w = vt.weights(vt.max_lev())
    k = 5e-4 * (w["QQQ"] + w["TQQQ"])
    assert r1["cost"] == pytest.approx(10_000 * k / (1 + k))                  # sized on equity after cost
    assert r1["equity"] - r1["v1"] - r1["v3"] >= -1e-6                        # cash never negative at L=3
    assert r1["v1"] == pytest.approx(w["QQQ"] * r1["equity"]) and r1["pending"] is None
    assert r1["bench"] == pytest.approx(10_100)
    # drift between rebalances, no new trade
    r2 = pb.core_step(dict(r1, pending=None), {"QQQ": (101, 102.01), "TQQQ": (53, 54)}, date(2026, 3, 17), hist)
    assert r2["cost"] == 0 and r2["v1"] == pytest.approx(r1["v1"] * 1.01)


def test_idempotent_and_replay_flag(db):
    d = sessions()[-1]
    assert "recorded: core, intraday" in pb.run_date(db, d, False)
    assert "nothing new" in pb.run_date(db, d, False)
    assert db.execute("SELECT COUNT(*) FROM core").fetchone()[0] == 1


def test_hash_chain_detects_tampering(db):
    for d in sessions()[-3:]:
        pb.run_date(db, d, True)
    assert pb.verify_chain(db, "core") is None
    with pytest.raises(Exception):
        db.execute("UPDATE core SET equity=1")                # triggers block it
    db.execute("DROP TRIGGER core_no_update")
    db.execute("UPDATE core SET equity=99999 WHERE id=2")
    assert pb.verify_chain(db, "core") == 2


def test_replay_is_separate_section(db):
    for d in sessions()[-5:]:
        pb.run_date(db, d, True)
    fwd, rep = pb.report(db, include_replay=True).split("=== REPLAY")
    assert "no sessions" in fwd and "sessions 5" not in fwd and "sessions 5" in rep
    assert "REPLAY" not in pb.report(db)


def test_intraday_equals_run_backtest(db):
    days = sessions()
    bars = regular_session(fake_5m(days))
    eqs, tr = run_backtest(bars, NoiseArea(), Params(leverage_cap=2.0, initial_equity=10_000.0), micro_costs())
    r, pnl, trades = pb.intraday_day(bars, days[-1], 10_000.0)
    # last-30-session window gives the same strategy decisions (lookback 14) -> same day return
    assert r == pytest.approx(eqs.iloc[-1] / eqs.iloc[-2] - 1, rel=1e-6, abs=1e-9)
    assert len(trades) == int((tr["session"] == days[-1]).sum()) if len(tr) else not trades


def test_kill_and_pass_rules():
    one = lambda n, b=5.0: [[b]] * n
    assert pb.intraday_verdict([0.001] * 10, one(10)).startswith("not enough")
    assert pb.intraday_verdict([-0.002] * 60, one(60)).startswith("KILL")                      # -11% after 60
    assert pb.intraday_verdict([0.0005, -0.0004] * 125, one(250, -1.0)).startswith("KILL")     # 250 sessions, bps <= 0
    assert pb.intraday_verdict([0.0005, 0.0004] * 400, one(800)).startswith("PASS at session 775")
    assert pb.intraday_verdict([0.0005, -0.0004] * 30, one(60)) == "UNDECIDED"


def test_verdict_is_path_wise_and_permanent():
    dates = [f"d{i}" for i in range(400)]
    v = pb.intraday_verdict([-0.002] * 60 + [0.02] * 340, [[5.0]] * 400, dates)     # recovers later: still KILL
    assert v.startswith("KILL at session 60 (d59)")
    flat = [0.0004, -0.0004] * 387 + [0.0004]                                        # t ~ 0 at session 775
    assert pb.intraday_verdict(flat + [0.01] * 100, [[5.0]] * 875).startswith("NO PASS")  # later strength cannot pass


def test_frozen_params_enforced(db, monkeypatch, tmp_path):
    h0 = pb.params_hash()
    pb.run_date(db, sessions()[-1], False)
    f = tmp_path / "src.py"
    f.write_text("a=1")
    h1 = None
    for patch in (lambda: monkeypatch.setitem(pb.PARAMS, "core_cost_bps", 6.0), lambda: monkeypatch.setattr(vt, "TARGET_VOL", 0.3),
                  lambda: monkeypatch.setattr(pb, "_SRC", [f])):
        patch()
        assert pb.params_hash() != h1 and pb.params_hash() != h0
        h1 = pb.params_hash()
    with pytest.raises(SystemExit, match="frozen"):
        pb.report(db)
    with pytest.raises(SystemExit, match="frozen"):
        pb.cmd_run(tmp_path / "p.db", now=NOW)


def test_atomic_both_sleeves(db, monkeypatch):
    real = pb.append

    def bad(db_, table, content, commit=True):
        real(db_, table, content, commit)
        if table == "intraday":
            raise RuntimeError("boom")
    monkeypatch.setattr(pb, "append", bad)
    with pytest.raises(RuntimeError):
        pb.run_date(db, sessions()[-1], False)
    assert db.execute("SELECT COUNT(*) FROM core").fetchone()[0] == 0


def test_anchor_printed(db):
    for d in sessions()[-3:]:
        pb.run_date(db, d, False)
    h = db.execute("SELECT row_hash FROM core ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert f"ANCHOR core rows=3 last_row_hash={h}" in pb.report(db)


def test_consecutive_days_refetch_cache(db, tmp_path):
    p = tmp_path / "p.db"
    d1, d2, d3 = sessions()[-3:]
    for d in (d1, d2, d3):
        assert "recorded: core, intraday" in pb.cmd_run(p, now=at(d))
    assert db.execute("SELECT COUNT(*) FROM intraday WHERE replay=0").fetchone()[0] == 3


def test_partial_session_not_recorded_nor_cached(db, tmp_path):
    d = sessions()[-1]
    full = {"QQQ": pd.Series(1.0, index=[d]), "TQQQ": pd.Series(1.0, index=[d])}
    with pytest.raises(SystemExit, match="incomplete"):
        pb.run_date(db, d, False, daily=full, now=at(d, -120))                 # 14:00 ET: bars up to ~13:44 only
    assert db.execute("SELECT COUNT(*) FROM core").fetchone()[0] == 0
    cached = pd.read_csv(tmp_path / "QQQ_5m.csv", index_col=0, parse_dates=True)
    assert cached.index.tz_convert(pb.NY).date.max() < d
    assert pb.complete_sessions(regular_session(fake_5m(sessions()).iloc[:-3])) == set(sessions()[:-1])


def test_skipped_days_processed_in_order_and_late(db, tmp_path):
    p = tmp_path / "p.db"
    days = sessions()
    pb.cmd_run(p, now=at(days[-8]))
    pb.cmd_run(p, now=at(days[-1]))
    rows = db.execute("SELECT session_date, late FROM core WHERE replay=0 ORDER BY id").fetchall()
    assert [r[0] for r in rows] == [d.isoformat() for d in days[-8:]]
    assert [r[1] for r in rows] == [0] + [1] * 6 + [0]
    assert db.execute("SELECT COUNT(*) FROM intraday WHERE replay=0").fetchone()[0] == 8
    assert "nothing new" in pb.cmd_run(p, now=at(days[-1]))


def test_refuses_non_session_and_unclosed(db):
    with pytest.raises(SystemExit, match="not an NYSE"):
        pb.check_session(date(2026, 3, 21), NOW)              # Saturday
    with pytest.raises(SystemExit, match="not closed"):
        pb.check_session(date(2026, 3, 20), pd.Timestamp("2026-03-20 15:00", tz="UTC"))
