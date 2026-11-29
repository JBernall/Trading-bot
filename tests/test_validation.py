import numpy as np
import pandas as pd

from bot import backtest, config, validation
from bot.config import Params
from bot.contracts import TRADE_COLS, Result


def _frames(years=7):
    idx = pd.bdate_range("2010-01-01", periods=252 * years)

    def mk(c):
        return pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": 1e6}, index=idx)

    return {"UP": mk(np.linspace(100, 200, len(idx))), "DOWN": mk(np.linspace(100, 50, len(idx)))}


def test_benchmarks():
    b = validation.benchmarks(_frames(), "2012-01-01", None, 1000)
    assert set(b) == {"buy_hold", "tsmom"}
    bh, ts = b["buy_hold"], b["tsmom"]
    assert 999 < bh.iloc[0] <= 1000 and 999 < ts.iloc[0] <= 1000   # day 0 pays the initial-buy cost
    assert ts.iloc[-1] > bh.iloc[-1] and ts.iloc[-1] > 1000   # momentum holds only UP


def test_monte_carlo_deterministic():
    tr = pd.DataFrame({"pnl": [10, -20, 5, 30, -15, 8.0]})
    a = validation.monte_carlo(tr, 100, n=200, seed=1)
    assert a == validation.monte_carlo(tr, 100, n=200, seed=1)
    assert a["final"][5] < a["final"][50] < a["final"][95]   # bootstrap + compounding spreads finals
    assert a["max_dd"][5] <= a["max_dd"][95] <= 0


def test_walk_forward_windows(monkeypatch):
    calls = []

    def fake(frames, p, start=None, end=None, initial_capital=None):
        calls.append((start, end))
        idx = pd.bdate_range(start, end)
        eq = pd.Series(100 * (1 + 0.001 * p.cmf_min) ** np.arange(len(idx)), index=idx)
        tr = pd.DataFrame([["UP", idx[0], 1, idx[-1], 2, 1, 1.0, "x"]], columns=TRADE_COLS)
        eq.attrs["gross_exposure"] = pd.Series([0.1] * len(eq))   # real engine attaches this; concat must cope
        return Result(eq, tr)

    monkeypatch.setattr(backtest, "run_backtest", fake)
    eq, tr, chosen = validation.walk_forward(_frames(7), Params(), {"cmf_min": [0.1, 0.2]}, 4, 1, "cagr")
    assert len(chosen) == 3                            # ~7y data, 4y train, 1y steps
    assert all(c[1] == {"cmf_min": 0.2} for c in chosen)
    assert len(tr) == 3 and len(calls) == 3 * 3
    assert eq.index.is_monotonic_increasing and not eq.index.duplicated().any()
    assert eq.index[0] >= pd.Timestamp("2014-01-01")


def test_stress_costs_restores(monkeypatch):
    seen = {}
    monkeypatch.setattr(backtest, "run_backtest", lambda f, p, s=None, e=None: seen.update(config.COST_PER_SIDE))
    before = dict(config.COST_PER_SIDE)
    validation.stress_costs({}, Params(), mult=2)
    assert seen["default"] == before["default"] * 2
    assert config.COST_PER_SIDE == before


def test_benchmarks_ffill_union_calendar(monkeypatch):
    monkeypatch.setitem(config.COST_PER_SIDE, "default", 0.0)
    idx = pd.bdate_range("2019-12-23", periods=20)
    c = pd.Series(100.0, index=idx)
    c.loc["2020-01-13":] = 110.0                                # +10% on a Monday
    cal = pd.date_range(idx[0], idx[-1])                        # crypto adds weekends
    fr = {"ETF": pd.DataFrame({"close": c}), "BTC": pd.DataFrame({"close": pd.Series(100.0, index=cal)})}
    bh = validation.benchmarks(fr, capital=1000)["buy_hold"]
    assert abs(bh.iloc[-1] - 1050) < 1e-6                       # Monday return kept, 50/50 weights
