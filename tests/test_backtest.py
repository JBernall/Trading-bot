import numpy as np
import pandas as pd
import pytest
import bot.backtest as bt
from bot.config import Params
from bot.contracts import DayPlan, Entry

P = Params(overnight_rule=False)


def bars(rows):
    """rows of (open, high, low, close); indicator columns are only read by plan_day (stubbed)."""
    idx = pd.bdate_range("2024-01-02", periods=len(rows))
    df = pd.DataFrame(rows, index=idx, columns=["open", "high", "low", "close"])
    df["volume"], df["atr_pct"] = 1e7, 0.01
    return df


def run(monkeypatch, rows, p=P):
    """Day 0 plan buys 10 GLD at limit 100, stop 95, tp 120; later plans are empty."""
    def fake(frames, d, positions, equity, cash, p):
        first = d == frames["GLD"].index[0]
        return DayPlan(d, "conservative", entries=[Entry("GLD", 10, 100, 95, 120)] if first else [])
    monkeypatch.setattr(bt, "plan_day", fake)
    return bt.run_backtest({"GLD": bars(rows)}, p, initial_capital=10_000)


def test_single_trade_stop(monkeypatch):
    r = run(monkeypatch, [(100, 100, 100, 100), (101, 102, 99, 100), (99, 100, 94, 96), (96, 96, 96, 96)])
    (t,) = r.trades.itertuples()
    assert (t.entry_price, t.exit_price, t.qty, t.reason) == (100, 95, 10, "stop")
    expected = -50 - 0.0005 * 1000 - 0.0005 * 950
    assert t.pnl == pytest.approx(expected)
    assert r.equity.iloc[-1] == pytest.approx(10_000 + expected)


def test_gap_through_stop_fills_at_open(monkeypatch):
    r = run(monkeypatch, [(100,) * 4, (101, 102, 99, 100), (90, 92, 89, 91)])
    assert r.trades.exit_price.iloc[0] == 90


def test_stop_beats_tp_same_bar(monkeypatch):
    r = run(monkeypatch, [(100,) * 4, (101, 102, 99, 100), (100, 130, 94, 110)])
    assert list(r.trades.reason) == ["stop"]


def test_tp1_partial_then_break_even(monkeypatch):
    r = run(monkeypatch, [(100,) * 4, (101, 102, 99, 100), (110, 121, 109, 115), (101, 102, 99.5, 100)])
    assert list(r.trades.reason) == ["tp1", "stop"]
    assert list(r.trades.qty) == [5, 5]
    assert list(r.trades.exit_price) == [120, 100]
    assert r.trades.pnl.iloc[0] == pytest.approx(100 - 0.0005 * 600 - 0.0005 * 500)


def test_no_fill_when_low_above_limit(monkeypatch):
    r = run(monkeypatch, [(100,) * 4, (105, 106, 101, 104)])
    assert r.trades.empty and r.equity.iloc[-1] == 10_000


def test_overnight_rule(monkeypatch):
    # big down body with low near stop but NO gap: no longer a stop-out
    rows = [(100,) * 4, (101, 102, 99, 100), (99, 100, 95.5, 96)]
    assert run(monkeypatch, rows, Params(overnight_rule=True)).trades.empty
    # gap down 4% (> 0.8 * 1%), open 95.8 within 1% of stop 95 -> filled at open
    rows = [(100,) * 4, (101, 102, 99, 100), (95.8, 97, 95.5, 96.5)]
    (t,) = run(monkeypatch, rows, Params(overnight_rule=True)).trades.itertuples()
    assert (t.reason, t.exit_price) == ("stop", 95.8)
    assert run(monkeypatch, rows, P).trades.empty


def test_stops_rescaled_from_fill(monkeypatch):
    r = run(monkeypatch, [(100,) * 4, (90, 91, 89, 90), (90, 90, 85, 86)])   # fill at open 90 < limit 100
    (t,) = r.trades.itertuples()
    assert t.entry_price == 90 and abs(t.exit_price - 95 * 0.9) < 1e-9


def test_friday_entry_fills_monday_with_weekend_dates(monkeypatch):
    etf = bars([(100,) * 4] * 5)                                  # Tue 2024-01-02 .. Mon 2024-01-08
    fri = pd.Timestamp("2024-01-05")
    btc = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0, "atr_pct": 0.01},
                       index=pd.date_range("2024-01-02", "2024-01-08"))
    monkeypatch.setattr(bt, "plan_day", lambda fr, d, *a: DayPlan(
        d, "conservative", entries=[Entry("GLD", 10, 100, 95, 120)] if d == fri else []))
    r = bt.run_backtest({"GLD": etf, "BTC-USD": btc}, P, initial_capital=10_000)
    assert r.equity.index.size == 7
    pos_day = r.equity.attrs["gross_exposure"]
    assert pos_day.loc["2024-01-08"] > 0 and pos_day.loc[:"2024-01-07"].eq(0).all()


def test_end_to_end_runs_with_real_plan_day():
    from test_signals import frame, P as SP
    frames = {"GLD": frame(n=30, seed=1), "XLK": frame(n=30, seed=2)}
    r = bt.run_backtest(frames, SP, initial_capital=10_000)
    assert len(r.equity) == 30 and len(r.plans) == 30 and np.isfinite(r.equity).all()
