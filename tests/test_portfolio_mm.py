import numpy as np
import pandas as pd
import pytest

from bot.portfolio_mm import half_kelly, cost_bps, criterion6, inv_vol_weights, market_costs, portfolio, stats


def test_cost_conversion_micro_and_fallback():
    # MNQ: (0.62 + 0.25*2) / (2*41*500) = 1.12/41000
    assert cost_bps("QQQ", 500) == pytest.approx(1.12 / 41_000 * 1e4)
    assert cost_bps("QQQ", 500, 2) == pytest.approx(2 * 1.12 / 41_000 * 1e4)
    # MES: (0.62 + 1.25) / (5*10*600)
    assert cost_bps("SPY", 600) == pytest.approx(1.87 / 30_000 * 1e4)
    c = market_costs("XLK")
    assert (c.commission_per_share, c.slip_bps, c.slip_abs) == (0.0, 1.0, 0.0)
    assert cost_bps("XLK", 200, 2) == pytest.approx(2.0)


def test_weights_use_only_past_data():
    rng = np.random.default_rng(0)
    idx = pd.bdate_range("2020-01-01", periods=200)
    r = pd.DataFrame({"a": rng.normal(0, .01, 200), "b": rng.normal(0, .02, 200)}, index=idx)
    w = inv_vol_weights(r, 60)
    assert (w.iloc[:60] == 0).all().all()
    r2 = r.copy(); r2.iloc[150:] *= 50          # shock on/after day 150 must not move weights up to day 150
    w2 = inv_vol_weights(r2, 60)
    pd.testing.assert_frame_equal(w.iloc[:151], w2.iloc[:151])
    assert not np.allclose(w.iloc[151], w2.iloc[151])
    assert np.allclose(w.iloc[60:].sum(axis=1), 1)
    assert w["a"].iloc[100] > w["b"].iloc[100]   # lower vol -> larger weight (~2:1)


def test_portfolio_return_math():
    idx = pd.bdate_range("2020-01-01", periods=5)
    r = pd.DataFrame({"a": [.01, -.01, .01, -.01, .02], "b": [.02, -.02, .02, -.02, np.nan]}, index=idx)
    w = inv_vol_weights(r, 2)
    p = portfolio(r, 2)
    assert p.iloc[4] == pytest.approx(w["a"].iloc[4] * .02)   # NaN return -> 0
    assert w["a"].iloc[3] == pytest.approx(2 / 3)              # vol a = half vol b
    assert p.iloc[3] == pytest.approx(2 / 3 * -.01 + 1 / 3 * -.02)


def test_stats_and_criterion():
    idx = pd.bdate_range("2020-01-01", periods=504)
    r = pd.Series(np.tile([.01, -.005], 252), index=idx)
    s = stats(r)
    assert s["kelly"] == pytest.approx(r.mean() / r.var())
    assert s["max_dd"] == pytest.approx(-.005)
    sh = {("2016-2026", "x1"): 1.1, ("2016-2026", "x2"): .9, ("2021-2026", "x1"): 1.0, ("2021-2026", "x2"): .8}
    assert criterion6(sh) == "PASS"
    sh[("2021-2026", "x2")] = .79
    assert criterion6(sh) == "FAIL"


def test_half_kelly_floor():
    assert half_kelly(4.0) == 2.0
    assert half_kelly(-20.0) == 0.0
