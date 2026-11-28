import sqlite3
import pandas as pd
import pytest
from bot.contracts import DayPlan, Entry, Exit, Position, StopUpdate
from bot.live import guard, runner
from bot.live.broker import PaperBroker
from bot.live.state import State

DATES = pd.bdate_range("2026-01-01", periods=5)


def frame(close=100.0, high=101.0):
    return pd.DataFrame({"open": close, "high": high, "low": close - 1, "close": close, "volume": 1e6}, index=DATES)


def test_check_kill():
    assert guard.check_kill([], 100) is None
    assert guard.check_kill([100, 100], 99) is None
    assert "daily" in guard.check_kill([100], 94)
    assert "drawdown" in guard.check_kill([100, 80, 78], 74.5)


def test_check_orders():
    plan = DayPlan(DATES[-1], "aggressive", entries=[
        Entry("SPY", 10, 100, 95, 110),                    # ok: 1000 <= 2500
        Entry("QQQ", 100, 100, 95, 110),                   # too big
        Entry("XLK", 1, 100, 95, 110, leverage=10),        # equity cap 5
    ] + [Entry(f"T{i}", 1, 10, 9, 11) for i in range(12)], exits=[Exit("GLD", 1, "trend")])
    out, v = guard.check_orders(plan, 10_000)
    assert [e.ticker for e in out.entries][:1] == ["SPY"] and len(out.entries) == 9
    assert len(out.exits) == 1
    assert any("QQQ" in x for x in v) and any("XLK" in x for x in v) and any("orders/day" in x for x in v)


def test_reconcile():
    assert guard.reconcile({"A": 1}, {"A": 1}) == []
    assert guard.reconcile({"A": 1, "B": 2}, {"A": 2, "C": 1}) == ["A: db=1 broker=2", "B: db=2 broker=0", "C: db=0 broker=1"]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner.config, "TICKERS", ["SPY", "GLD", "XLK"])
    monkeypatch.setattr(runner.data, "load_prices", lambda tickers, start, *a, **k: {t: frame() for t in tickers})
    monkeypatch.setattr(runner.indicators, "add_indicators", lambda df, p: df)
    plan = DayPlan(DATES[-1], "aggressive", entries=[Entry("SPY", 10, 99.0, 95.0, 110.0)],
                   exits=[Exit("GLD", 5, "trend")], updates=[StopUpdate("XLK", 97.0, 120.0)])
    monkeypatch.setattr(runner.signals, "plan_day", lambda *a: plan)
    db = str(tmp_path / "bot.db")
    st = State(db)
    st.save_positions([Position("GLD", 5, 90, DATES[0], 85, 200), Position("XLK", 3, 90, DATES[0], 85, 200)])
    broker = PaperBroker(cash=9_000, positions={"GLD": 5, "XLK": 3}, prices={"GLD": 100, "XLK": 100})
    return db, broker


def test_runner_end_to_end(setup):
    db, broker = setup
    assert runner.main(["--execute", "--db", db], broker=broker) == 0
    assert ("sell_market", "GLD", 5) in broker.calls
    assert ("set_stop", "XLK", 3, 97.0) in broker.calls
    assert ("buy_limit", "SPY", 10, 99.0) in broker.calls
    con = sqlite3.connect(db)
    pos = dict(con.execute("SELECT ticker, stop FROM positions"))
    assert pos == {"XLK": 97.0, "SPY": 95.0}
    kinds = {r for r in con.execute("SELECT ticker, side, kind FROM orders")}
    assert kinds == {("GLD", "SELL", "MKT"), ("XLK", "SELL", "STP"), ("SPY", "BUY", "LMT")}
    assert {a for (a,) in con.execute("SELECT action FROM decisions")} == {"exit", "update", "entry"}
    assert con.execute("SELECT COUNT(*) FROM equity").fetchone()[0] == 1


def test_runner_tp1(setup, monkeypatch):
    db, broker = setup
    monkeypatch.setattr(runner.data, "load_prices", lambda tickers, start, *a, **k:
                        {t: frame(high=250.0 if t == "XLK" else 101.0) for t in tickers})
    monkeypatch.setattr(runner.signals, "plan_day", lambda *a: DayPlan(DATES[-1], "aggressive"))
    assert runner.main(["--execute", "--db", db], broker=broker) == 0
    assert ("sell_market", "XLK", 1.5) in broker.calls and ("set_stop", "XLK", 1.5, 90) in broker.calls
    row = sqlite3.connect(db).execute("SELECT qty, stop, tp1_done FROM positions WHERE ticker='XLK'").fetchone()
    assert row == (1.5, 90.0, 1)


def test_runner_reconcile_mismatch_stops(setup):
    db, broker = setup
    broker.pos["XLK"] = 4
    assert runner.main(["--execute", "--db", db], broker=broker) == 3
    assert not any(c[0] in ("buy_limit", "sell_market") for c in broker.calls)


def test_kill_file(setup, tmp_path):
    db, broker = setup
    (tmp_path / "KILL").write_text("")
    assert runner.main(["--execute", "--db", db], broker=broker) == 2
    assert broker.positions() == {}


def test_dry_run_does_not_persist(setup):
    db, _ = setup
    assert runner.main(["--db", db]) == 0
    assert dict(sqlite3.connect(db).execute("SELECT ticker, qty FROM positions")) == {"GLD": 5, "XLK": 3}


def test_refuse_execute_on_live_port(monkeypatch, setup):
    db, broker = setup
    monkeypatch.setenv("IB_PORT", "4001")
    assert runner.main(["--execute", "--db", db], broker=broker) == 4
    assert broker.calls == []
