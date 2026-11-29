import json
import sqlite3
from datetime import date

import pandas as pd
import pytest

from bot import passive
from bot.contracts import Position
from bot.live import guard, runner
from bot.live.broker import PaperBroker
from bot.live.state import State
from bot.passive import Order, plan_passive

W = {"SPY": 0.6, "IEF": 0.4}
PX = {"SPY": 100.0, "IEF": 100.0}
DATES = pd.bdate_range("2026-01-01", periods=5)


def test_parse_weights(monkeypatch):
    monkeypatch.delenv("PASSIVE_WEIGHTS", raising=False)
    assert passive.parse_weights() == W
    assert passive.parse_weights("spy:1.0") == {"SPY": 1.0}
    with pytest.raises(ValueError):
        passive.parse_weights("SPY:0.8,IEF:0.4")


def test_initial_whole_shares_with_buffer():
    o = plan_passive(PX, {}, 5000, 5000, W, None, date(2026, 3, 2))
    assert o == [Order("IEF", "BUY", 19), Order("SPY", "BUY", 29)]
    assert sum(x.qty * 100 for x in o) <= 5000 * 0.99


def test_no_trade_inside_band():
    pos = {"SPY": 31, "IEF": 18}   # 62% / 36% of 5000 -> drift 4% < 5%
    assert plan_passive(PX, pos, 100, 5000, W, date(2026, 1, 2), date(2026, 6, 1)) == []


def test_rebalance_on_drift_sells_first():
    px = {"SPY": 150.0, "IEF": 100.0}
    pos = {"SPY": 30, "IEF": 20}   # 4500 + 2000 + 100 = 6600; SPY 68% -> drift 8%
    o = plan_passive(px, pos, 100, 6600, W, date(2026, 1, 2), date(2026, 6, 1))
    assert o[0] == Order("SPY", "SELL", 4) and o[1] == Order("IEF", "BUY", 6)


def test_annual_rebalance_in_january():
    px = {"SPY": 10.0, "IEF": 10.0}
    pos = {"SPY": 320, "IEF": 178}   # 64% / 35.6%: inside band
    assert plan_passive(px, pos, 20, 5000, W, date(2025, 3, 1), date(2025, 12, 31)) == []
    o = plan_passive(px, pos, 20, 5000, W, date(2025, 3, 1), date(2026, 1, 2))
    assert o == [Order("SPY", "SELL", 23), Order("IEF", "BUY", 20)]
    assert plan_passive(px, pos, 20, 5000, W, date(2026, 1, 2), date(2026, 1, 5)) == []   # once a year


def test_min_order_skip():
    px = {"SPY": 50.0, "IEF": 50.0}
    pos = {"SPY": 66, "IEF": 32}   # SPY 66% (+6%): trims 7 sh = 350 $; IEF needs +7 sh = 350 $
    o = plan_passive(px, pos, 100, 5000, W, date(2026, 1, 2), date(2026, 6, 1), min_order_usd=400)
    assert o == []


def test_guard_passive_orders():
    eq = 5000
    ok, v = guard.check_passive_orders([Order("SPY", "BUY", 29)], {"SPY": 100.5}, eq, 5000, W, 0.05)
    assert ok and not v   # 58% of equity allowed in passive (25% cap in active)
    ok, v = guard.check_passive_orders([Order("SPY", "BUY", 29)], {"SPY": 100.5}, eq, 1000, W, 0.05)
    assert not ok and "no margin" in v[0]
    ok, v = guard.check_passive_orders([Order("SPY", "BUY", 40)], {"SPY": 100.0}, eq, 5000, W, 0.05)
    assert not ok and "equity" in v[0]


def frame(close=100.0):
    return pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": 1e6}, index=DATES)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BOT_STRATEGY", "passive")
    monkeypatch.delenv("PASSIVE_WEIGHTS", raising=False)
    monkeypatch.setattr(runner.data, "load_prices", lambda tickers, start, *a, **k: {t: frame() for t in tickers})
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp("2026-01-07 17:00", tz="America/New_York"))
    return str(tmp_path / "bot.db")


def test_runner_passive_end_to_end(env):
    broker = PaperBroker(cash=5000, prices=PX)
    assert runner.main(["--execute", "--db", env], broker=broker) == 0
    assert ("buy_limit", "IEF", 19, 100.5) in broker.calls and ("buy_limit", "SPY", 29, 100.5) in broker.calls
    assert not broker.stops and not any(c[0] == "set_stop" for c in broker.calls)
    st = State(env)
    assert st.get_meta("last_rebalance") == "2026-01-07"
    assert {p.ticker: (p.qty, p.stop) for p in st.load_positions()} == {"IEF": (19, 0), "SPY": (29, 0)}
    assert json.loads(st.get_meta("last_run"))["strategy"] == "passive"
    n = len(broker.calls)
    assert runner.main(["--execute", "--db", env], broker=broker) == 0   # same day: idempotent
    assert len(broker.calls) == n


def test_passive_no_drawdown_kill_but_kill_file(env, tmp_path):
    st = State(env)
    st.log_equity(DATES[0], 10_000, 0)   # -50% vs peak: would kill in active mode
    st.save_positions([Position("SPY", 30, 100, DATES[0], 0.0, 0.0), Position("IEF", 20, 100, DATES[0], 0.0, 0.0)])
    broker = PaperBroker(cash=0, positions={"SPY": 30, "IEF": 20}, prices=PX)
    assert runner.main(["--execute", "--db", env], broker=broker) == 0
    assert not any(c[0] == "sell_market" for c in broker.calls)
    (tmp_path / "KILL").write_text("manual")
    State(env).set_meta("last_processed", "")
    assert runner.main(["--execute", "--db", env], broker=broker) == 2
    assert ("sell_market", "SPY", 30) in broker.calls
