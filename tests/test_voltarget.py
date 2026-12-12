import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from bot import voltarget
from bot.live import runner
from bot.live.broker import PaperBroker, UCITS_MAP
from bot.live.state import State

DAY = "2026-02-20"   # a Friday
IDX = pd.bdate_range("2025-12-01", DAY)


def series(daily_ret):
    return 100 * np.cumprod(1 + np.array([daily_ret(i) for i in range(len(IDX))]))


def test_pure_functions():
    assert voltarget.target_leverage(series(lambda i: 0.001), cap=3.0) == 3.0
    assert voltarget.target_leverage(series(lambda i: 0.001), cap=1.5) == 1.5
    assert voltarget.target_leverage([100] * 5) is None
    for lev in (0, 0.5, 1, 1.4, 2, 3):
        w = voltarget.weights(lev)
        assert abs(w.get("QQQ", 0) + 3 * w.get("TQQQ", 0) - lev) < 1e-12 and sum(w.values()) <= 1 + 1e-12
    assert voltarget.is_rebalance_day(date(2026, 12, 11), date(2026, 12, 4))
    assert not voltarget.is_rebalance_day(date(2026, 12, 9), date(2026, 12, 4))
    assert voltarget.is_rebalance_day(date(2026, 12, 9), None)


def test_ucits_tqqq_mapped(monkeypatch):
    assert UCITS_MAP["TQQQ"]["symbol"] == "QQQ3" and UCITS_MAP["QQQ"]["symbol"] == "CNDX"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BOT_STRATEGY", "voltarget")
    monkeypatch.delenv("VOLTARGET_MAX_LEV", raising=False)
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp(f"{DAY} 17:30", tz="America/New_York"))
    return str(tmp_path / "bot.db")


def load(monkeypatch, qqq):
    def f(tickers, start, *a, **k):
        out = {}
        for t in tickers:
            c = qqq if t == "QQQ" else np.full(len(IDX), 100.0)
            out[t] = pd.DataFrame({k_: c for k_ in ["open", "high", "low", "close", "volume"]}, index=IDX)
        return out
    monkeypatch.setattr(runner.data, "load_prices", f)


def run(env, broker):
    return runner.main(["--dry-run", "--db", env], broker=broker)


def test_low_vol_buys_both(env, monkeypatch):
    monkeypatch.setenv("VOLTARGET_MAX_LEV", "2")   # ~3% vol -> L = cap 2 -> 50% QQQ + 50% TQQQ (at 3 it is 100% TQQQ)
    load(monkeypatch, series(lambda i: 0.0005 + 0.002 * (-1) ** i))
    b = PaperBroker(cash=10000, prices={"QQQ": 100.0, "TQQQ": 100.0})
    assert run(env, b) == 0
    buys = {c[1]: c[2] for c in b.calls if c[0] == "buy_limit"}
    assert buys["QQQ"] > 0 and buys["TQQQ"] > 0
    st = State(env)
    assert json.loads(st.get_meta("last_run"))["strategy"] == "voltarget"


def test_high_vol_only_qqq(env, monkeypatch):
    load(monkeypatch, series(lambda i: 0.03 * (-1) ** i))   # ~48% vol -> L < 1
    b = PaperBroker(cash=10000, prices={"QQQ": 100.0, "TQQQ": 100.0})
    assert run(env, b) == 0
    buys = {c[1]: c[2] for c in b.calls if c[0] == "buy_limit"}
    assert set(buys) == {"QQQ"} and buys["QQQ"] * 100 < 10000 * 0.6


def test_non_rebalance_day_no_orders(env, monkeypatch):
    load(monkeypatch, series(lambda i: 0.0005 + 0.002 * (-1) ** i))
    State(env).set_meta("voltarget_last", json.dumps({"date": "2026-02-13", "weights": {"QQQ": 1.0}}))
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp("2026-02-19 17:30", tz="America/New_York"))
    b = PaperBroker(cash=10000, prices={"QQQ": 100.0, "TQQQ": 100.0})
    assert run(env, b) == 0 and not b.calls


def test_invalid_max_lev_refused(env, monkeypatch):
    monkeypatch.setenv("VOLTARGET_MAX_LEV", "5")
    b = PaperBroker(cash=10000, prices={"QQQ": 100.0, "TQQQ": 100.0})
    assert run(env, b) == 4 and not b.calls


LOWVOL = lambda i: 0.0005 + 0.002 * (-1) ** i
PX = {"QQQ": 100.0, "TQQQ": 100.0}


def at(monkeypatch, ts, end=None):
    global IDX
    IDX = pd.bdate_range("2025-12-01", end or ts[:10])
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp(f"{ts} 17:30", tz="America/New_York"))


def test_rebalance_day_recomputes_pending(env, monkeypatch):
    monkeypatch.setenv("VOLTARGET_MAX_LEV", "2")
    at(monkeypatch, DAY); load(monkeypatch, series(LOWVOL))
    st = State(env); st.set_meta("passive_pending", "buys")
    st.set_meta("voltarget_last", json.dumps({"date": "2026-02-13", "weights": {"QQQ": 0.1}}))
    b = PaperBroker(cash=10000, prices=PX)
    assert run(env, b) == 0
    assert {c[1] for c in b.calls if c[0] == "buy_limit"} == {"QQQ", "TQQQ"}   # new L=2, not stored 0.1 QQQ


def test_old_pending_not_reused(env, monkeypatch):
    monkeypatch.setenv("VOLTARGET_MAX_LEV", "2")
    at(monkeypatch, "2026-02-18"); load(monkeypatch, series(LOWVOL))
    st = State(env); st.set_meta("passive_pending", "buys")
    st.set_meta("voltarget_last", json.dumps({"date": "2026-02-06", "weights": {"QQQ": 0.1}}))
    b = PaperBroker(cash=10000, prices=PX)
    assert run(env, b) == 0
    assert "TQQQ" in {c[1] for c in b.calls if c[0] == "buy_limit"}   # >=7 days: re-decided, stale weights dropped


def test_cadence_anchored_on_decision(env, monkeypatch):
    monkeypatch.setenv("VOLTARGET_MAX_LEV", "2")
    st = State(env)
    st.set_meta("voltarget_last", json.dumps({"date": "2026-02-13", "weights": {"QQQ": 1.0}}))
    st.set_meta("last_rebalance", "2026-02-17")   # fills Tuesday
    at(monkeypatch, "2026-02-18"); load(monkeypatch, series(LOWVOL))
    b = PaperBroker(cash=10000, prices=PX)
    assert run(env, b) == 0 and not b.calls
    at(monkeypatch, "2026-02-20"); load(monkeypatch, series(LOWVOL))
    b = PaperBroker(cash=10000, prices=PX)
    assert run(env, b) == 0 and b.calls


def test_holiday_friday_week(env, monkeypatch):
    monkeypatch.setenv("VOLTARGET_MAX_LEV", "2")
    State(env).set_meta("voltarget_last", json.dumps({"date": "2026-12-18", "weights": {"QQQ": 1.0}}))
    at(monkeypatch, "2026-12-23"); load(monkeypatch, series(LOWVOL))
    b = PaperBroker(cash=10000, prices=PX)
    assert run(env, b) == 0 and not b.calls
    at(monkeypatch, "2026-12-24"); load(monkeypatch, series(LOWVOL))   # Fri 25th is a NYSE holiday
    b = PaperBroker(cash=10000, prices=PX)
    assert run(env, b) == 0 and b.calls


def test_drawdown_kill(env, monkeypatch):
    at(monkeypatch, DAY); load(monkeypatch, series(LOWVOL))
    State(env).log_equity("2026-02-19", 100000.0, 100000.0)
    assert run(env, PaperBroker(cash=10000, prices=PX)) == 2
    monkeypatch.setenv("VOLTARGET_KILL_DD", "0.95")
    assert run(env, PaperBroker(cash=10000, prices=PX)) == 0


def test_execute_requires_explicit_max_lev(env, monkeypatch):
    at(monkeypatch, DAY); load(monkeypatch, series(LOWVOL))
    b = PaperBroker(cash=10000, prices=PX)
    assert runner.main(["--execute", "--db", env], broker=b) == 4 and not b.calls


def test_stale_qqq_no_orders(env, monkeypatch):
    at(monkeypatch, DAY)
    def f(tickers, start, *a, **k):
        return {t: pd.DataFrame({c: np.full(len(IDX) - (t == "QQQ"), 100.0) for c in ["open", "high", "low", "close", "volume"]},
                                index=IDX[:len(IDX) - (t == "QQQ")]) for t in tickers}
    monkeypatch.setattr(runner.data, "load_prices", f)
    b = PaperBroker(cash=10000, prices=PX)
    assert run(env, b) == 5 and not b.calls


def test_tqqq_sold_when_l_below_one(env, monkeypatch):
    at(monkeypatch, DAY); load(monkeypatch, series(lambda i: 0.03 * (-1) ** i))
    b = PaperBroker(cash=10000, positions={"TQQQ": 10}, prices=PX)
    assert run(env, b) == 0
    assert any(c[0] == "sell_market" and c[1] == "TQQQ" for c in b.calls)
